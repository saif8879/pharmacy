"""Single platform sender. Legacy rows are retained for migration, never used."""
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, SecretStr, StringConstraints
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.audit import record_platform_audit
from app.dependencies import Session
from app.models import Customer, Tenant
from app.platform_security import SuperAdmin
from app.repository import TenantRepository
from app.schemas import Input
from app.wa_core import detach, now, phone, seal
from app.wa_models import Account, Conversation, Event, Link, Message, Person, PrivacyRequest, Rate, Template
from app.wa_pricing import month_start
from app.whatsapp_client import WhatsAppUnavailable, open_access_token, token_digest

router = APIRouter(prefix="/api/v1/super-admin/whatsapp", tags=["Central WhatsApp administration"])
legacy_router = APIRouter(prefix="/api/v1", include_in_schema=False)
GraphID = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,32}$")]
Purpose = Literal["routing", "service", "receipt", "payment", "payment_due"]
Category = Literal["utility", "authentication", "marketing", "service", "authentication-international"]
Amount = Annotated[Decimal, Field(ge=0, max_digits=16, decimal_places=6)]


@legacy_router.api_route("/settings/whatsapp", methods=["GET", "PUT"])
@legacy_router.api_route("/super-admin/tenants/{tenant_id}/whatsapp", methods=["GET", "PUT"])
@legacy_router.post("/super-admin/tenants/{tenant_id}/whatsapp/test")
@legacy_router.post("/super-admin/tenants/{tenant_id}/whatsapp/reminders")
async def retired(actor: SuperAdmin):
    raise HTTPException(410, "Use the central WhatsApp console. Individual senders are retired.")


class Policy(Input):
    markets: list[Literal["IN"]] = ["IN"]
    purposes: list[Purpose] = ["routing", "service"]
    daily_limit: int = Field(2, ge=1, le=10)
    per_second: int = Field(5, ge=1, le=100)
    retention_days: int = Field(30, ge=1, le=365)
    monthly_budget: Amount | None = None


class Config(Input):
    phone_number_id: GraphID
    waba_id: GraphID
    display_phone: str = Field(pattern=r"^\+[1-9][0-9]{7,14}$")
    access_token: SecretStr | None = Field(None, min_length=10, max_length=4096)
    verify_token: SecretStr | None = Field(None, min_length=16, max_length=200)
    is_enabled: bool = False
    zone: str = "Asia/Kolkata"
    policy: Policy = Field(default_factory=Policy)


async def log(session, request, actor, action, id=None, after=None):
    await record_platform_audit(session, request, actor, "central." + action, entity_type="whatsapp",
                                entity_id=id, after=after)
    await session.commit()


def public(row):
    return {key: getattr(row, key) for key in (
        "phone_number_id", "waba_id", "display_phone", "is_enabled", "zone", "policy",
        "verified_at", "last_event", "synced_at",
    )} if row else {"policy": Policy().model_dump(), "zone": "Asia/Kolkata", "is_enabled": False}


@router.get("")
async def read(session: Session, actor: SuperAdmin):
    row = await session.get(Account, 1)
    templates = await session.scalars(select(Template).where(Template.waba == row.waba_id).order_by(
        Template.name).limit(500)) if row else []
    rates = await session.scalars(select(Rate).order_by(Rate.effective.desc(), Rate.category, Rate.tier).limit(500))
    pending = await session.scalars(select(PrivacyRequest).where(PrivacyRequest.status == "pending").limit(100))
    return {"account": public(row), "templates": list(templates), "rates": list(rates), "privacy": list(pending)}


@router.put("")
async def configure(data: Config, request: Request, session: Session, actor: SuperAdmin):
    settings = request.app.state.config
    try:
        ZoneInfo(data.zone)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(422, "Invalid Meta account timezone")
    row = await session.get(Account, 1, with_for_update=True)
    if not row:
        if not data.verify_token or not data.access_token:
            raise HTTPException(422, "Provide both credentials on first setup")
        row = Account(id=1)
        session.add(row)
    elif (row.waba_id, row.phone_number_id) != (data.waba_id, data.phone_number_id):
        raise HTTPException(409, "Sender migration requires a reviewed cutover. Cannot replace an existing sender.")
    if data.is_enabled and not settings.whatsapp_app_secret.get_secret_value():
        raise HTTPException(503, "Set WHATSAPP_APP_SECRET first")
    if data.access_token or row.display_phone != data.display_phone:
        row.synced_at = None
    if data.access_token:
        try:
            row.encrypted_access_token = seal(settings, data.access_token.get_secret_value())
        except WhatsAppUnavailable:
            raise HTTPException(503, "Configure ENCRYPTION_KEY for the API and worker")
    if data.verify_token:
        row.verify_token = token_digest(data.verify_token.get_secret_value())
        row.verified_at = None
    row.phone_number_id, row.waba_id = data.phone_number_id, data.waba_id
    row.display_phone, row.zone = data.display_phone, data.zone
    row.is_enabled, row.policy = data.is_enabled, data.policy.model_dump(mode="json")
    await log(session, request, actor, "configuration", after={"enabled": row.is_enabled, "policy": row.policy})
    return public(row)


@router.post("/sync")
async def sync(request: Request, session: Session, actor: SuperAdmin):
    account = await session.get(Account, 1)
    if not account:
        raise HTTPException(409, "Save the account first")
    count = await refresh_inventory(session, account, request.app.state.config, request.app.state.whatsapp_http)
    await log(session, request, actor, "template_sync", after={"count": count})
    return {"count": count}


async def refresh_inventory(session, account, settings, http):
    try:
        headers = {"Authorization": "Bearer " + open_access_token(settings, account)}
        base = f"{settings.whatsapp_graph_version}/{account.waba_id}"
        numbers = await http.get(base + "/phone_numbers", headers=headers,
                                 params={"fields": "id,display_phone_number", "limit": 100})
        numbers.raise_for_status()
        if not any(entry["id"] == account.phone_number_id
                   and phone(entry["display_phone_number"]) == account.display_phone[1:]
                   for entry in numbers.json()["data"]):
            raise HTTPException(409, "Verify the WABA, phone number ID and international display number with Meta")
        cursor = None
        records = []
        for _ in range(100):
            params = {"fields": "name,language,status,category,components", "limit": 100}
            if cursor:
                params["after"] = cursor
            result = await http.get(
                f"{settings.whatsapp_graph_version}/{account.waba_id}/message_templates", headers=headers, params=params)
            result.raise_for_status()
            page = result.json()
            records.extend(page["data"])
            if not page.get("paging", {}).get("next"):
                break
            cursor = page["paging"]["cursors"]["after"]
        else:
            raise HTTPException(409, "Template inventory exceeds sync limit")
    except (httpx.HTTPError, WhatsAppUnavailable, KeyError, ValueError, TypeError):
        raise HTTPException(502, "Unable to verify templates with Meta")
    # No row locks across remote calls. Discard a stale sync after credential rotation.
    snapshot = (account.encrypted_access_token, account.display_phone)
    await session.refresh(account, with_for_update=True)
    if snapshot != (account.encrypted_access_token, account.display_phone):
        raise HTTPException(409, "Sender changed during sync. Retry.")
    existing = {(t.name, t.language): t for t in await session.scalars(select(Template).where(
        Template.waba == account.waba_id).with_for_update())}
    for entry in records:
        name, language = entry["name"], entry["language"]
        row = existing.pop((name, language), None)
        if not row:
            row = Template(name=name, language=language, waba=account.waba_id)
            session.add(row)
        components = entry.get("components", [])
        body = next((c.get("text", "") for c in components if c["type"] == "BODY"), "")
        usable = bool(body and len(components) == 1 and "{" not in body and entry["category"] == "UTILITY")
        if row.body != body or row.status != entry["status"] or not usable:
            row.reviewed, row.purpose = False, None
        row.body, row.usable = body, usable
        row.status, row.category = entry["status"], entry["category"].lower()
    for row in existing.values():
        row.status, row.reviewed = "REMOVED", False
    account.synced_at = now()
    return len(records)


class Review(Input):
    purpose: Literal["service", "receipt", "payment", "payment_due"] | None


@router.put("/templates/{id}")
async def review(id: UUID, data: Review, request: Request, session: Session, actor: SuperAdmin):
    from app.wa_core import safe_template
    template = await session.get(Template, id, with_for_update=True)
    if not template:
        raise HTTPException(404, "Unknown template")
    if data.purpose and (not template.usable or template.status != "APPROVED"
                         or not safe_template(template.body, data.purpose)):
        raise HTTPException(409, "Only approved, non-clinical, static utility templates are eligible")
    template.reviewed, template.purpose = bool(data.purpose), data.purpose
    await log(session, request, actor, "template_review", id, {"purpose": data.purpose})
    return {"reviewed": template.reviewed}


class RateInput(Input):
    market: str = Field(pattern="^[A-Z]{2,8}$")
    currency: str = Field(pattern="^[A-Z]{3}$")
    category: Category
    effective: date
    tier: int = Field(1, ge=1)
    price: Amount
    tax: Decimal = Field(ge=0, le=100, decimal_places=3)
    source: str = Field(pattern=r"^https://(developers\.facebook\.com|business\.whatsapp\.com|whatsappbusiness\.com|www\.facebook\.com)/", max_length=1024)


@router.post("/rates")
async def rates(data: list[RateInput], request: Request, session: Session, actor: SuperAdmin):
    if not 1 <= len(data) <= 5000:
        raise HTTPException(422, "Provide 1 to 5000 rate rows")
    for rate in data:
        result = await session.scalar(insert(Rate).values(**rate.model_dump()).on_conflict_do_nothing().returning(Rate.id))
        if not result:
            raise HTTPException(409, "Existing rate for this date and tier. Import rolled back.")
    await log(session, request, actor, "rate_import", after={"rows": len(data)})
    return {"imported": len(data)}


class Reconcile(Input):
    wamid: str = Field(min_length=1, max_length=255)
    invoice: str = Field(min_length=1, max_length=128)
    actual: Amount
    tax: Amount


@router.post("/reconcile")
async def reconcile(data: list[Reconcile], actor: SuperAdmin, session: Session, request: Request):
    if not 1 <= len(data) <= 5000:
        raise HTTPException(422, "Provide 1 to 5000 allocations")
    for item in sorted(data, key=lambda v: v.wamid):
        row = await session.scalar(select(Message).where(Message.wamid == item.wamid, Message.direction == "out",
                                                        Message.delivered_at.is_not(None)).with_for_update())
        if not row or (row.billable is False and (item.actual or item.tax)):
            raise HTTPException(409, "Invalid allocation for an unknown, free or undelivered message")
        if row.invoice and (row.invoice, row.actual, row.actual_tax) != (item.invoice, item.actual, item.tax):
            raise HTTPException(409, "Message already reconciled")
        row.invoice, row.actual, row.actual_tax = item.invoice, item.actual, item.tax
    await log(session, request, actor, "invoice_reconciliation", after={"rows": len(data)})
    return {"reconciled": len(data)}


class Resolution(Input):
    decision: Literal["approve", "reject"]


@router.post("/privacy/{id}")
async def resolve(id: UUID, data: Resolution, actor: SuperAdmin, session: Session, request: Request):
    case = await session.get(PrivacyRequest, id, with_for_update=True)
    if not case or case.status != "pending":
        raise HTTPException(404, "No pending request")
    repo = TenantRepository(session, case.tenant_id)
    await repo.get(Tenant, repo.tenant_id, lock=True)
    link = await repo.get(Link, case.link_id, lock=True)
    if data.decision == "approve":
        await detach(repo, link, None, "privacy." + case.kind)
        customer = await repo.get(Customer, link.customer_id)
        customer.whatsapp_opt_in = False
    case.status, case.resolved_at = data.decision, now()
    await log(session, request, actor, "privacy_resolution", id, {"decision": case.status})
    return {"status": case.status}

@router.get("/usage")
async def usage(actor: SuperAdmin, session: Session, request: Request, tenant_id: UUID | None = None,
                customer_id: UUID | None = None, category: str = "", status: str = "",
                start: date | None = None, end: date | None = None, offset: int = 0, monthly: bool = False):
    account = await session.get(Account, 1)
    zone = account.zone if account else "Asia/Kolkata"
    current = month_start(now(), zone)
    start = start or current.date()
    end = end or now().astimezone(ZoneInfo(zone)).date()
    if start > end or (end - start).days > 366 or offset < 0:
        raise HTTPException(422, "Select an ordered range of up to 367 days")
    m = Message
    date_column = func.coalesce(m.delivered_at, m.created_at)
    filters = [date_column >= datetime.combine(start, datetime.min.time(), ZoneInfo(zone)),
               date_column < datetime.combine(end + timedelta(days=1), datetime.min.time(), ZoneInfo(zone))]
    for field, value in ((m.tenant_id, tenant_id), (m.customer_id, customer_id), (m.category, category), (m.status, status)):
        if value:
            filters.append(field == value)
    delivered = (m.direction == "out") & m.delivered_at.is_not(None)
    totals = [
        func.count().label("messages"), func.count().filter(m.direction == "in").label("incoming"),
        func.count().filter(m.direction == "out").label("outgoing"),
        func.count().filter(delivered).label("delivered"),
        func.count().filter(m.status.in_(["dead", "failed"])).label("failed"),
        func.count().filter(m.status == "blocked").label("blocked"),
        func.count().filter(delivered & m.billable.is_(True)).label("billable"),
        func.count().filter(delivered & m.estimate.is_(None)).label("unpriced"),
        func.count().filter(delivered & m.invoice.is_(None)).label("unreconciled"),
        func.sum(m.estimate).filter(delivered).label("estimate"),
        func.sum(m.estimated_tax).filter(delivered).label("estimated_tax"),
        func.sum(m.actual).filter(delivered).label("actual"),
        func.sum(m.actual_tax).filter(delivered).label("actual_tax"),
        func.sum(m.actual - m.estimate).filter(delivered).label("variance"),
    ]
    total = (await session.execute(select(*totals).select_from(m).where(*filters))).mappings().one()
    period = func.date_trunc("month" if monthly else "day", func.timezone(zone, date_column))
    groups = await session.execute(select(period.label("period"), m.tenant_id, Tenant.name, m.category, *totals)
                                   .select_from(m).outerjoin(Tenant, Tenant.id == m.tenant_id).where(*filters)
                                   .group_by(period, m.tenant_id, Tenant.name, m.category)
                                   .order_by(period.desc(), Tenant.name, m.category, m.tenant_id).limit(100).offset(offset))
    fields = [m.id, m.wamid, m.customer_id, m.tenant_id, m.phone_number_id, m.direction, m.category, m.status,
              m.pricing_type, m.billable, m.free_tier, m.rate, m.estimate, m.estimated_tax, m.actual, m.actual_tax,
              m.invoice, m.created_at, m.delivered_at, m.decision, m.purpose, m.attempts]
    rows = await session.execute(select(*fields).where(*filters).order_by(date_column.desc(), m.id).limit(100).offset(offset))
    free, spend = (await session.execute(select(
        func.count().filter(m.free_tier), func.sum(func.coalesce(m.actual, m.estimate)),
    ).where(delivered, m.delivered_at >= current))).one()
    budget = Decimal(account.policy.get("monthly_budget") or 0) if account else 0
    active = select(Conversation.tenant_id, func.count().label("open"),
                    func.count(func.distinct(Conversation.assigned_to)).label("assigned")).where(
        Conversation.status == "open").group_by(Conversation.tenant_id).subquery()
    counts = select(Customer.tenant_id, func.count().label("patients")).group_by(Customer.tenant_id).subquery()
    pharmacies = await session.execute(select(Tenant.id, Tenant.name, counts.c.patients, active.c.open, active.c.assigned)
        .outerjoin(counts, counts.c.tenant_id == Tenant.id).outerjoin(active, active.c.tenant_id == Tenant.id)
        .order_by(Tenant.name, Tenant.id).limit(100).offset(offset))
    response = {"total": dict(total), "groups": [dict(r) for r in groups.mappings()],
                "items": [dict(r) for r in rows.mappings()], "pharmacies": [dict(r) for r in pharmacies.mappings()],
                "free_used": free, "budget_alert": bool(budget and (spend or 0) >= budget),
                "customers": await session.scalar(select(func.count()).select_from(Customer)),
                "identities": await session.scalar(select(func.count()).select_from(Person)),
                "registered": await session.scalar(select(func.count()).select_from(Tenant)),
                "active": await session.scalar(select(func.count()).select_from(Conversation).where(Conversation.status == "open")),
                "dead_events": await session.scalar(select(func.count()).select_from(Event).where(Event.status == "dead"))}
    await log(session, request, actor, "usage_view", after={"tenant_id": tenant_id, "customer_id": customer_id})
    return response
