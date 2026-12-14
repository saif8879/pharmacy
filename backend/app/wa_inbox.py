import secrets
from datetime import datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import Field
from sqlalchemy import func, or_, select

from app.audit import record_audit_log
from app.dependencies import Repository, TenantContext, require_roles
from app.masters import PageLimit, PageOffset, master_or_404
from app.models import AuditLog, Customer, User
from app.schemas import Input
from app.transactions import commit, lock_branch
from app.wa_core import (
    classify, connected, consent, digest, eligible, enqueue, ensure_link, find_link, in_app,
    now, phone, REDIRECT, restricted_question, unseal, window_open,
)
from app.wa_models import Account, Conversation, Endpoint, Link, Message, Person, PrivacyRequest, Template

Staff = Annotated[TenantContext, Depends(require_roles("pharmacist", "owner_admin"))]
router = APIRouter(prefix="/api/v1/whatsapp", tags=["Staff inbox"])


def protect(actor, response):
    response.headers["Cache-Control"] = "no-store"
    if actor.support_mode or not eligible(actor.tenant):
        raise HTTPException(403, "Inbox access is restricted")


async def sender(repo):
    account = await repo.session.get(Account, 1)
    if not connected(account):
        raise HTTPException(409, "Central sender is not connected")
    return account


async def audit(repo, actor, request, action, entity_id, **details):
    await record_audit_log(repo, request, user_id=actor.user_id, action="wa." + action, entity_type="communication",
                           entity_id=entity_id, new_values=details)
    await commit(repo)


class Choices(Input):
    consent: bool
    paused: bool = False
    receipt: bool = False
    payment: bool = False
    payment_due: bool = False
    service: bool = False
    daily_limit: int = Field(2, ge=1, le=10)
    delay_minutes: int = Field(0, ge=0, le=1440)


@router.get("/customers/{customer_id}")
async def profile(customer_id: UUID, actor: Staff, repo: Repository, response: Response):
    protect(actor, response)
    customer = await master_or_404(repo, Customer, customer_id)
    link = await find_link(repo, customer_id)
    return {"requested": customer.whatsapp_opt_in, "person_id": link.person_id if link else None, "verified": bool(link and link.verified_at),
            "consent": bool(link and link.consent and customer.whatsapp_opt_in),
            "paused": bool(link and link.paused), "preferences": link.preferences if link else {}}


@router.put("/customers/{customer_id}")
async def preferences(customer_id: UUID, data: Choices, request: Request, actor: Staff, repo: Repository, response: Response):
    protect(actor, response)
    await lock_branch(repo, actor)
    customer = await master_or_404(repo, Customer, customer_id)
    link = await ensure_link(repo, customer)
    customer.whatsapp_opt_in = data.consent
    link.paused = data.paused
    link.consent = bool(data.consent and link.verified_at)
    link.preferences = data.model_dump(exclude={"consent", "paused"}) if data.consent else {}
    if not data.consent:
        link.challenge = link.expires = None
    consent(repo, link, "counter.permission" if data.consent else "counter.withdraw", actor.user_id)
    await audit(repo, actor, request, "preferences", link.id, granted=data.consent, paused=data.paused)
    return {"person_id": link.person_id}


@router.post("/customers/{customer_id}/verify")
async def challenge(customer_id: UUID, request: Request, actor: Staff, repo: Repository, response: Response):
    protect(actor, response)
    await lock_branch(repo, actor)
    account = await sender(repo)
    customer = await master_or_404(repo, Customer, customer_id)
    link = await ensure_link(repo, customer)
    number = phone(customer.phone)
    if not customer.whatsapp_opt_in or not number or not number.startswith("91") or len(number) != 12:
        raise HTTPException(409, "Record consent and an Indian mobile number before verification")
    person = await repo.session.get(Person, link.person_id)
    personal_key = None
    if not person.proof or not link.verified_at:
        personal_key = secrets.token_urlsafe(12)
        person.proof = digest(request.app.state.config, personal_key)
    token = secrets.token_urlsafe(16)
    link.challenge = digest(request.app.state.config, token)
    link.expires = now() + timedelta(minutes=10)
    await audit(repo, actor, request, "verification_issued", link.id)
    return {"personal_key": personal_key, "command": "LINK " + token, "to": account.display_phone, "expires": link.expires}


class RequestType(Input):
    kind: Literal["correction", "deletion", "duplicate"]


@router.post("/customers/{customer_id}/privacy")
async def privacy(customer_id: UUID, data: RequestType, actor: Staff, repo: Repository, request: Request, response: Response):
    protect(actor, response)
    await lock_branch(repo, actor)
    link = await ensure_link(repo, await master_or_404(repo, Customer, customer_id))
    row = PrivacyRequest(link_id=link.id, kind=data.kind)
    repo.add(row)
    await repo.session.flush()
    if data.kind == "deletion":
        link.paused = True
        consent(repo, link, "erasure.requested", actor.user_id)
    await audit(repo, actor, request, "privacy_request", row.id, kind=data.kind)
    return {"id": row.id}


@router.get("/inbox")
async def inbox(request: Request, response: Response, actor: Staff, repo: Repository, q: str = "",
                status: Literal["open", "closed", "mine", "all"] = "open",
                limit: PageLimit = 30, offset: PageOffset = 0):
    protect(actor, response)
    query = repo.select(Conversation).join(Link, (Link.id == Conversation.link_id) & (
        Link.tenant_id == Conversation.tenant_id)).join(Customer, (Customer.id == Link.customer_id) & (
            Customer.tenant_id == Link.tenant_id)).add_columns(Customer.name, Customer.phone, Link.person_id, Link.customer_id)
    if status in ("closed", "open"):
        query = query.where(Conversation.status == status)
    if status == "mine":
        query = query.where(Conversation.assigned_to == actor.user_id, Conversation.status == "open")
    if q.strip():
        query = query.where(or_(Customer.name.icontains(q.strip(), autoescape=True),
                                Customer.phone.icontains(q.strip(), autoescape=True)))
    total = await repo.session.scalar(query.with_only_columns(func.count(Conversation.id)))
    last = repo.select(Message).where(Message.conversation_id == Conversation.id, Message.direction == "in")
    preview = last.with_only_columns(Message.id).order_by(Message.created_at.desc(), Message.id.desc()).limit(1).correlate(Conversation).scalar_subquery()
    query = query.add_columns(Message.purpose, Message.content).outerjoin(Message, (
        Message.id == preview) & (Message.tenant_id == Conversation.tenant_id))
    rows = await repo.session.execute(query.order_by(Conversation.updated_at.desc(), Conversation.id).limit(limit).offset(offset))
    items = [{"id": c.id, "name": name, "phone": number, "person_id": person, "customer_id": customer,
              "status": c.status, "assigned_to": c.assigned_to, "last_in": c.last_in,
              "preview": (unseal(request.app.state.config, content)[:85] if purpose == "service"
                          else "Customer confirmed pharmacy" if purpose == "routing" else "Private message") if content else "",
              "window_open": window_open(c.last_in), "pharmacy": actor.tenant.name}
             for c, name, number, person, customer, purpose, content in rows]
    staff = await repo.session.scalars(repo.select(User).where(User.is_active, User.role.in_(("owner_admin", "pharmacist"))))
    return {"items": items, "total": total, "offset": offset, "limit": limit,
            "staff": [{"id": u.id, "name": u.full_name} for u in staff]}


@router.get("/inbox/{id}")
async def messages(id: UUID, actor: Staff, repo: Repository, request: Request, response: Response,
                   offset: PageOffset = 0, limit: PageLimit = 50):
    protect(actor, response)
    conversation = await master_or_404(repo, Conversation, id)
    # Polling the same thread should not create an audit record every few seconds.
    recent = await repo.session.scalar(repo.select(AuditLog).where(
        AuditLog.entity_id == id, AuditLog.action == "wa.view", AuditLog.user_id == actor.user_id,
        AuditLog.created_at >= now() - timedelta(minutes=5)).with_only_columns(AuditLog.id).limit(1))
    if not recent:
        await audit(repo, actor, request, "view", id)
    query = repo.select(Message).where(Message.conversation_id == id)
    rows = await repo.session.scalars(query.order_by(Message.created_at.desc(), Message.id.desc()).limit(limit).offset(offset))
    account = await repo.session.get(Account, 1)
    templates = await repo.session.scalars(select(Template).where(
        Template.reviewed, Template.usable, Template.status == "APPROVED", Template.waba == account.waba_id,
    )) if account else []
    history = await repo.session.scalars(repo.select(AuditLog).where(
        AuditLog.entity_id == id, AuditLog.action.like("wa.%")).order_by(AuditLog.created_at.desc()).limit(30))
    data = [{"id": m.id, "direction": m.direction, "status": m.status, "at": m.created_at,
             "body": unseal(request.app.state.config, m.content) if m.content else "[Content expired]",
             "category": m.category, "purpose": m.purpose, "decision": m.decision, "estimate": m.estimate,
             "actual": m.actual, "due_at": m.due_at} for m in rows]
    return {"items": data, "offset": offset, "limit": limit, "total": await repo.session.scalar(query.with_only_columns(func.count())),
            "window_open": window_open(conversation.last_in),
            "redirect": REDIRECT if await restricted_question(repo, conversation) else None,
            "templates": [{"id": t.id, "name": t.name, "body": t.body, "purpose": t.purpose} for t in templates],
            "activity": [{"action": a.action, "actor": a.user_id, "at": a.created_at} for a in history]}


class Action(Input):
    action: Literal["assign", "close", "reopen"]
    staff_id: UUID | None = None


@router.patch("/inbox/{id}")
async def assign(id: UUID, data: Action, request: Request, response: Response, actor: Staff, repo: Repository):
    protect(actor, response)
    await lock_branch(repo, actor)
    c = await master_or_404(repo, Conversation, id)
    if c.assigned_to not in (None, actor.user_id) and actor.role != "owner_admin":
        raise HTTPException(403, "Only the assigned staff member or owner may hand off this conversation")
    if data.action == "assign":
        target = await master_or_404(repo, User, data.staff_id or actor.user_id)
        if not target.is_active or target.role not in ("pharmacist", "owner_admin"):
            raise HTTPException(403, "Select authorized pharmacy staff")
        c.assigned_to, c.status = target.id, "open"
    else:
        c.status = "closed" if data.action == "close" else "open"
        if c.status == "closed":
            c.assigned_to = None
            link = await repo.get(Link, c.link_id)
            person = await repo.session.get(Person, link.person_id)
            if person.endpoint:
                endpoint = await repo.session.get(Endpoint, person.endpoint)
                if endpoint.active_link == link.id:
                    endpoint.active_link = None
    c.updated_at = now()
    await audit(repo, actor, request, data.action, id, assigned_to=c.assigned_to)
    return {"status": c.status}


class Reply(Input):
    request_id: UUID
    text: str = Field("", max_length=500)
    template_id: UUID | None = None
    scheduled: datetime | None = None
    priority: int = Field(5, ge=2, le=9)


@router.post("/inbox/{id}", status_code=202)
async def reply(id: UUID, data: Reply, request: Request, response: Response, actor: Staff, repo: Repository):
    protect(actor, response)
    await lock_branch(repo, actor)
    account = await sender(repo)
    c = await master_or_404(repo, Conversation, id)
    if c.assigned_to != actor.user_id or c.status != "open":
        raise HTTPException(403, "Assign this open conversation to yourself before replying")
    link = await repo.get(Link, c.link_id)
    person = await repo.session.get(Person, link.person_id)
    endpoint = await repo.session.get(Endpoint, person.endpoint) if person.endpoint else None
    if not link.verified_at or not link.consent or link.paused or not endpoint or endpoint.stopped or endpoint.active_link != link.id:
        raise HTTPException(409, "No active verified customer assignment or permission")
    if (data.template_id or data.text != REDIRECT) and await restricted_question(repo, c):
        await audit(repo, actor, request, "blocked", id, reason="private_question")
        raise HTTPException(422, "Handle this request in person. Only the counter referral is permitted.")
    template = None
    purpose = "service"
    if data.template_id:
        template = await repo.session.get(Template, data.template_id)
        if (data.text or not template or template.waba != account.waba_id or template.status != "APPROVED"
                or not template.reviewed or not template.usable or template.purpose != "service"
                or not link.preferences.get("service")):
            raise HTTPException(409, "Approved service template and customer permission required")
    elif not window_open(c.last_in) or data.scheduled:
        raise HTTPException(409, "Scheduled messages and closed windows require an approved template")
    elif classify(data.text) != "service":
        await audit(repo, actor, request, "blocked", id, reason=classify(data.text))
        raise HTTPException(422, "Use non-clinical service language or an approved response. Handle medical queries in the secure app.")
    if data.scheduled and (not data.scheduled.tzinfo or not now() < data.scheduled <= now() + timedelta(days=90)):
        raise HTTPException(422, "Schedule within the next 90 days using an explicit time zone")
    result = await enqueue(repo.session, account, endpoint, key=f"reply:{id}:{data.request_id}",
                           purpose=purpose, settings=request.app.state.config, text=template.body if template else data.text,
                           template=template, repo=repo, link=link, conversation=c, actor=actor.user_id,
                           due=data.scheduled, priority=data.priority)
    if result:
        c.updated_at = now()
        await audit(repo, actor, request, "queued", id, message_id=result)
    return {"status": "queued" if result else "duplicate", "id": result}


class Reminder(Input):
    when: datetime
    purpose: Literal["refill_review", "payment_due"]
    verified_schedule: bool


@router.post("/customers/{customer_id}/reminders", status_code=202)
async def reminder(customer_id: UUID, data: Reminder, request: Request, response: Response, actor: Staff, repo: Repository):
    protect(actor, response)
    branch = await lock_branch(repo, actor)
    if not data.verified_schedule or not data.when.tzinfo or not now() < data.when < now() + timedelta(days=366):
        raise HTTPException(422, "Confirm the schedule and a date within the next year")
    await master_or_404(repo, Customer, customer_id)
    if data.purpose == "refill_review":
        await in_app(repo, branch, customer_id, "Scheduled pharmacist review", "wa_refill")
        from app.models import Notification
        note = await repo.session.scalar(repo.select(Notification).where(
            Notification.target_id == customer_id, Notification.kind == "wa_refill", Notification.branch_id == branch))
        note.updated_at = data.when
    else:
        from app.models import Sale
        from app.wa_core import sale_event
        sale = await repo.session.scalar(repo.select(Sale).where(
            Sale.customer_id == customer_id, Sale.due_amount > 0,
            Sale.status.in_(("completed", "partially_returned"))).order_by(Sale.completed_at, Sale.id))
        if not sale:
            raise HTTPException(409, "No open balance")
        result = await sale_event(repo, sale, request.app.state.config, "payment_due",
                                  f"{sale.id}:{data.when.date()}", scheduled=data.when)
        if not result:
            raise HTTPException(409, "Reminder already queued or missing verified consent, sender or template")
    await audit(repo, actor, request, "reminder", customer_id, purpose=data.purpose, scheduled=data.when)
    return {"status": "scheduled"}
