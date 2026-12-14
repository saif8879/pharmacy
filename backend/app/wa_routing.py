"""Global lookup resolves only verified links. All pharmacy reads use the selected repository."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.audit import record_audit_log
from app.models import Customer, CustomerCare, Tenant
from app.repository import TenantRepository
from app.wa_core import classify, consent, digest, eligible, enqueue, now, phone, seal, thread
from app.wa_models import Endpoint, Link, Message, Person


async def verified(session, endpoint):
    # Only the routing service can resolve this cross-pharmacy directory.
    result = await session.execute(select(Link, Person, Tenant).join(Person, Link.person_id == Person.id).join(
        Tenant, Link.tenant_id == Tenant.id).where(Person.endpoint == endpoint.id, Link.verified_at.is_not(None)))
    return list(result)


async def inbound(session, settings, account, event, data):
    sender = phone("+" + str(data.get("from", "")))
    if not sender:
        return
    key = digest(settings, sender)
    await session.execute(insert(Endpoint).values(id=key, encrypted_phone=seal(settings, sender)).on_conflict_do_nothing())
    endpoint = await session.get(Endpoint, key, with_for_update=True)
    if not endpoint.encrypted_phone:
        endpoint.encrypted_phone = seal(settings, sender)
    when = min(datetime.fromtimestamp(int(data["timestamp"]), UTC), now())
    stale = bool(endpoint.last_in and when < endpoint.last_in)
    if not stale:
        endpoint.last_in = when
    text = str(data.get("text", {}).get("body", "")).strip()[:4096] if data.get("type") == "text" else ""
    parts = text.split()
    command = parts[0].upper() if parts else ""
    msg = Message(id=uuid4(), endpoint=key, wamid=event.wamid, dedupe=event.key, direction="in",
                  purpose="routing", category="inbound", status="received", created_at=when,
                  phone_number_id=account.phone_number_id, billable=False, estimate=0, estimated_tax=0)
    session.add(msg)
    links = await verified(session, endpoint)

    async def prompt(body, *, force=False):
        if not account.is_enabled or endpoint.stopped or not sender.startswith("91"):
            return
        if not force and endpoint.last_prompt and (now() - endpoint.last_prompt).total_seconds() < 60:
            return
        endpoint.last_prompt = now()
        await enqueue(session, account, endpoint, key="route:" + event.key, purpose="routing", settings=settings,
                      text=body, priority=1)

    if text.upper() in {"STOP", "UNSUBSCRIBE", "CANCEL"}:
        endpoint.stopped = True
        endpoint.active_link = endpoint.proposed_link = None
        for link, _, _ in links:
            repo = TenantRepository(session, link.tenant_id)
            link.consent, link.paused = False, True
            link.preferences = {}
            customer = await repo.get(Customer, link.customer_id)
            customer.whatsapp_opt_in = False
            care = await repo.get(CustomerCare, customer.id)
            if care:
                care.medical_consent = care.credit_consent = False
                care.version += 1
            consent(repo, link, "whatsapp.stop")
        msg.decision = "global_opt_out"
        return
    if stale or when < now() - timedelta(hours=24) or not account.is_enabled:
        msg.decision = "stale_or_disabled"
        return
    if text.upper() == "START":
        endpoint.stopped = False
        await prompt("Contact restored. Confirm your pharmacy at the counter to enable updates.", force=True)
        return
    if endpoint.stopped:
        msg.decision = "opted_out"
        return

    selected = None
    control = command in ("LINK", "USE", "PREFER", "CONFIRM", "SWITCH")
    if command == "LINK" and len(parts) in (2, 3):
        # Single-use counter challenge proves intent. Joining an existing identity
        # additionally requires that person's private proof, never just a phone.
        link = await session.scalar(select(Link).where(Link.challenge == digest(settings, parts[1]),
                                                       Link.expires > now()).with_for_update())
        if link:
            repo = TenantRepository(session, link.tenant_id)
            customer = await repo.get(Customer, link.customer_id)
            tenant = await repo.get(Tenant, link.tenant_id)
            if eligible(tenant) and phone(customer.phone) == sender and customer.whatsapp_opt_in:
                person = await session.get(Person, link.person_id)
                old = person
                if not link.verified_at and links:
                    matched = [p for _, p, _ in links if len(parts) == 3 and p.proof == digest(settings, parts[2])]
                    if matched and not any(candidate.tenant_id == tenant.id and p.id == matched[0].id for candidate, p, _ in links):
                        person = matched[0]
                        link.person_id = person.id
                    elif len(parts) != 3 or parts[2].upper() != "NEW":
                        await prompt("Shared number? Send LINK followed by the counter code and your personal key. "
                                     "For a different family member, use NEW instead of the personal key.", force=True)
                        return
                person.endpoint = key
                link.verified_at, link.challenge, link.expires = now(), None, None
                link.consent, link.paused = True, False
                consent(repo, link, "whatsapp.link_confirmed")
                if old.id != person.id:
                    await session.flush()
                    await session.delete(old)
                selected = (link, person, tenant)
                await prompt("Pharmacy link confirmed. Send SWITCH to change stores or STOP to opt out.", force=True)
    valid = [(candidate, p, t) for candidate, p, t in links if eligible(t) and candidate.consent and not candidate.paused]
    shared = len({p.id for _, p, _ in links}) > 1
    if shared and command == "USE" and len(parts) > 3:
        choices = [row for row in valid if row[2].pharmcode == parts[1].lower()
                   and row[1].proof == digest(settings, parts[2])]
        if len(choices) == 1:
            selected = choices[0]
            text = " ".join(parts[3:])
            control = False
    elif command == "SWITCH":
        endpoint.active_link = endpoint.proposed_link = None
    elif command in ("USE", "PREFER") and len(parts) in (2, 3):
        choices = [(candidate, p, t) for candidate, p, t in valid if t.pharmcode == parts[1].lower()
                   and (not shared or len(parts) == 3 and p.proof == digest(settings, parts[2]))]
        if len(choices) == 1:
            selected = choices[0]
            if command == "PREFER":
                endpoint.proposed_link, endpoint.proposed_until = selected[0].id, now() + timedelta(minutes=5)
                await prompt("Reply CONFIRM to set this pharmacy as your preferred store.", force=True)
                return
    elif command == "CONFIRM" and endpoint.proposed_until and endpoint.proposed_until >= now():
        selected = next((row for row in valid if row[0].id == endpoint.proposed_link), None)
        if selected:
            link, person, tenant = selected
            person.preferred = tenant.id
            consent(TenantRepository(session, tenant.id), link, "preference.confirmed")
            endpoint.proposed_link = None
    elif not control and not shared:
        if endpoint.active_link and endpoint.active_until and endpoint.active_until > now():
            selected = next((row for row in valid if row[0].id == endpoint.active_link), None)
        elif not shared and not endpoint.proposed_link:
            preferred = [row for row in valid if row[1].preferred == row[2].id]
            if len(preferred) == 1:
                selected = preferred[0]
    if not selected:
        msg.decision = "selection_required"
        endpoint.active_link = None
        if shared:
            await prompt("Send USE followed by your pharmacy code and personal key before each question, or verify at the counter.")
        elif valid:
            await prompt("Choose a pharmacy with USE <code>. To set a default use PREFER <code>. Codes: "
                         + ", ".join(t.pharmcode for _, _, t in valid[:12]), force=command == "SWITCH")
            # Suppress default routing until a deliberate selection is made.
            endpoint.proposed_link = uuid4()
            endpoint.proposed_until = now()
        else:
            await prompt("Please ask your pharmacy for a private verification code and send LINK followed by the code.")
        return

    link, person, tenant = selected
    repo = TenantRepository(session, tenant.id)
    customer = await repo.get(Customer, link.customer_id)
    if phone(customer.phone) != sender or not customer.whatsapp_opt_in:
        msg.decision = "contact_changed"
        return
    endpoint.active_link, endpoint.active_until = link.id, when + timedelta(hours=24)
    endpoint.proposed_link = None
    conversation = await thread(repo, link)
    conversation.status, conversation.last_in, conversation.updated_at = "open", when, now()
    msg.tenant_id, msg.conversation_id, msg.customer_id = tenant.id, conversation.id, customer.id
    msg.purpose = "routing" if control else classify(text)
    msg.content = seal(settings, "Customer confirmed pharmacy" if control else text or "[Unsupported attachment]")
    msg.decision = "internal_only" if msg.purpose not in {"routing", "service"} else "routed"
    await record_audit_log(repo, None, user_id=None, actor_type="whatsapp_agent", action="whatsapp.inbound",
                           entity_type="message", entity_id=msg.id)
    if control and command != "LINK":
        await prompt("Pharmacy selection confirmed. Please send your service question.", force=True)
