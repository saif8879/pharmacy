import hmac
import json
import logging
import re
from typing import Annotated
from uuid import NAMESPACE_URL, uuid4, uuid5

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from redis.exceptions import RedisError
from sqlalchemy import func, select

from app.audit import record_audit_log
from app.custom_fields import validate_custom_fields
from app.dependencies import default_branch
from app.features import tenant_features
from app.models import AuditLog, Customer, CustomerFamilyMember, ItemBatch, Sale, SaleItem, Tenant, TenantWhatsAppConfig
from app.repository import TenantRepository
from app.sales import stage_sale
from app.search_routes import medicine_results
from app.subscriptions import effective_subscription_status
from app.transaction_schemas import SaleCreate, SaleLineInput
from app.transactions import commit
from app.whatsapp_client import WhatsAppClient, WhatsAppDeliveryError, WhatsAppUnavailable, token_digest
from app.whatsapp_delivery import normal_number, patient_by_number

router = APIRouter(prefix="/api/v1/webhooks/whatsapp", tags=["WhatsApp webhook"])
logger = logging.getLogger(__name__)
HELP = ("Send 'Availability <medicine>', 'Order <medicine> x <quantity>', or 'Refill'. "
        "To link a family member send 'Family <name> | <relationship> | <optional international phone>'. "
        "Reply STOP to opt out or START to opt in.")
UNLOCK = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    redis.call('DEL', KEYS[1])
end
"""
COMPLETE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    redis.call('SET', KEYS[1], 'done', 'EX', 86400)
end
"""


@router.get("", response_class=PlainTextResponse)
async def verify_webhook(
    request: Request,
    mode: Annotated[str, Query(alias="hub.mode", max_length=30)] = "",
    token: Annotated[str, Query(alias="hub.verify_token", max_length=200)] = "",
    challenge: Annotated[str, Query(alias="hub.challenge", max_length=256)] = "",
):
    if mode != "subscribe" or not token or not challenge:
        raise HTTPException(403, "Webhook verification failed")
    async with request.app.state.sessions() as session:
        # Meta verifies this callback before routing any event to a tenant.
        config = await session.scalar(select(TenantWhatsAppConfig).join(
            Tenant, Tenant.id == TenantWhatsAppConfig.tenant_id,
        ).where(Tenant.is_active, TenantWhatsAppConfig.is_enabled,
                Tenant.feature_flags["whatsapp_enabled"].as_boolean().is_(True),
                TenantWhatsAppConfig.verify_token == token_digest(token)))
    if config is None:
        raise HTTPException(403, "Webhook verification failed")
    return PlainTextResponse(challenge)


def events(payload):
    if not isinstance(payload, dict) or payload.get("object") != "whatsapp_business_account":
        return
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            if change.get("field") != "messages":
                continue
            value = change["value"]
            phone_id = value.get("metadata", {}).get("phone_number_id")
            contacts = {contact.get("wa_id"): contact.get("profile", {}).get("name") for contact in value.get("contacts", [])}
            for message in value.get("messages", []):
                sender = message.get("from")
                if not isinstance(sender, str) or not (digits := normal_number(sender)):
                    continue
                identifier = message.get("id")
                if not isinstance(identifier, str) or not 1 <= len(identifier) <= 255:
                    continue
                text = message.get("text", {}).get("body", "") if message.get("type") == "text" else ""
                yield entry.get("id"), phone_id, identifier, digits, contacts.get(sender), text.strip()[:4096] if isinstance(text, str) else ""


async def mark_patient(repo, request, digits, name, body):
    patient = await patient_by_number(repo, digits)
    if patient is None and body.upper() == "STOP":
        return None, "WhatsApp messages are turned off for this number."
    if patient is None:
        fields = await validate_custom_fields(repo, "customer", {})
        patient = Customer(
            id=uuid4(), name=(name.strip()[:255] if isinstance(name, str) else "") or "WhatsApp patient",
            phone=f"+{digits}", whatsapp_opt_in=True, custom_fields=fields,
        )
        repo.add(patient)
        action = "whatsapp.patient_create"
    elif body.upper() in {"STOP", "START"}:
        patient.whatsapp_opt_in = body.upper() == "START"
        action = "whatsapp.opt_in" if patient.whatsapp_opt_in else "whatsapp.opt_out"
    else:
        return patient, None
    await record_audit_log(repo, request, user_id=None, actor_type="whatsapp_agent", action=action,
                           entity_type="customer", entity_id=patient.id, new_values={"whatsapp_opt_in": patient.whatsapp_opt_in})
    if body.upper() in {"STOP", "START"}:
        reply = "WhatsApp messages are turned off." if body.upper() == "STOP" else "WhatsApp messages are turned on."
        return patient, reply
    return patient, None


async def allocate(repo, branch, quantities):
    batches = await repo.session.scalars(repo.select(ItemBatch).where(
        ItemBatch.branch_id == branch, ItemBatch.item_id.in_(quantities), ItemBatch.qty_on_hand > 0,
        ItemBatch.expiry_date >= func.current_date(),
    ).order_by(ItemBatch.expiry_date, ItemBatch.id))
    remaining = quantities.copy()
    lines = []
    for batch in batches:
        qty = min(remaining[batch.item_id], batch.qty_on_hand)
        if qty:
            remaining[batch.item_id] -= qty
            lines.append(SaleLineInput(batch_id=batch.id, qty=qty))
    return lines if not any(remaining.values()) and len(lines) <= 200 else []


async def order_draft(repo, request, branch, patient, term, prior=False):
    member_id = None
    if prior:
        previous = await repo.session.scalar(repo.select(Sale).where(
            Sale.customer_id == patient.id, Sale.branch_id == branch.id,
            Sale.status.in_(("completed", "partially_returned")),
        ).order_by(Sale.created_at.desc(), Sale.id.desc()).limit(1))
        if previous is None:
            return "I couldn't find an earlier order. Send 'Refill <medicine>'."
        member_id = previous.family_member_id
        previous_lines = await repo.session.scalars(repo.select(SaleItem).where(SaleItem.sale_id == previous.id))
        quantities = {}
        for line in previous_lines:
            if line.qty > line.returned_qty:
                quantities[line.item_id] = quantities.get(line.item_id, 0) + line.qty - line.returned_qty
        if not quantities:
            return "I couldn't find items to refill. Send 'Refill <medicine>'."
    else:
        match = re.fullmatch(r"(.+?)(?:\s+[x×]\s*(\d{1,4}))?", term, re.IGNORECASE)
        if match is None or len(match[1]) > 150:
            return HELP
        quantity = int(match[2] or "1")
        if not 1 <= quantity <= 999:
            return "Enter a quantity from 1 to 999."
        found = await medicine_results(request, repo, match[1], branch.id, 5)
        exact = [row for row in found if match[1].casefold() in {
            str(row.get(field) or "").casefold() for field in ("brand_name", "item_code", "barcode")
        }]
        results = exact or found
        if not results:
            return "I couldn't find that medicine at this pharmacy."
        if len(results) > 1:
            return "Several medicines match. Send the full brand name, item code, or barcode."
        quantities = {results[0]["id"]: quantity}

    lines = await allocate(repo, branch.id, quantities)
    if not lines:
        return "The requested quantity isn't available. Please contact the pharmacy for help."
    payload = SaleCreate(status="held", customer_id=patient.id, family_member_id=member_id, lines=lines)
    sale, _, _ = await stage_sale(payload, repo, branch.id, None, source="whatsapp")
    await record_audit_log(repo, request, user_id=None, actor_type="whatsapp_agent", action="sale.held",
                           entity_type="sale", entity_id=sale.id, new_values={"branch_id": branch.id})
    return f"Request received. Pharmacy staff will review your draft {sale.invoice_no}."


async def route_message(repo, request, tenant, patient, body):
    command, _, term = body.partition(" ")
    command, term = command.lower(), term.strip()
    if command == "family" and term:
        values = [part.strip() for part in term.split("|")]
        if len(values) not in (2, 3) or not values[0] or not values[1] or len(values[0]) > 255 or len(values[1]) > 50:
            return HELP
        phone = normal_number(values[2]) if len(values) == 3 and values[2].startswith("+") else None
        if len(values) == 3 and values[2] and not phone:
            return "Use an international family phone number with a leading +."
        fields = await validate_custom_fields(repo, "family_member", {})
        entry = CustomerFamilyMember(id=uuid4(), customer_id=patient.id, name=values[0], relation=values[1],
                                     phone=f"+{phone}" if phone else None, custom_fields=fields)
        repo.add(entry)
        await record_audit_log(repo, request, user_id=None, actor_type="whatsapp_agent", action="whatsapp.family_linked",
                               entity_type="customer_family_member", entity_id=entry.id)
        return "Family member linked."
    branch = await default_branch(repo, tenant)
    if command in {"availability", "order", "refill"} and branch is None:
        return "The pharmacy has no active branch for WhatsApp requests. Please contact the pharmacy."
    if command == "availability" and 0 < len(term) <= 150:
        found = await medicine_results(request, repo, term, branch.id, 5)
        lines = []
        for row in found:
            stock = row["total_stock"]
            rate = row["min_sale_rate"]
            state = f"{stock} in stock · INR {rate:.2f}" if stock and rate is not None else "Out of stock"
            lines.append(f"{row['brand_name']}: {state}")
        return "\n".join(lines) if lines else "I couldn't find that medicine at this pharmacy."
    if (command == "order" and term) or command == "refill":
        if effective_subscription_status(tenant) == "expired":
            return "This pharmacy cannot receive new orders right now. Please contact the pharmacy."
        return await order_draft(repo, request, branch, patient, term, prior=not term)
    return HELP


async def process_event(request, waba, phone, identifier, digits, name, body):
    state = request.app.state
    async with state.sessions() as session:
        config = await session.scalar(select(TenantWhatsAppConfig).where(
            TenantWhatsAppConfig.phone_number_id == phone, TenantWhatsAppConfig.waba_id == waba,
            TenantWhatsAppConfig.is_enabled,
        ))
        if config is None:
            return
        repo = TenantRepository(session, config.tenant_id)
        key, lock = f"wa:msg:{identifier}", uuid4().hex
        if not await state.redis.set(key, lock, nx=True, ex=120):
            if await state.redis.get(key) in (b"done", "done"):
                return
            raise HTTPException(503, "WhatsApp message is still being processed")
        try:
            tenant = await repo.get(Tenant, config.tenant_id, lock=True)
            await session.refresh(config)
            if (tenant is None or not tenant.is_active or not tenant_features(tenant)["whatsapp_enabled"]
                    or not config.is_enabled or config.phone_number_id != phone or config.waba_id != waba):
                await state.redis.eval(UNLOCK, 1, key, lock)
                return
            receipt = uuid5(NAMESPACE_URL, f"whatsapp:{identifier}")
            if await session.scalar(repo.select(AuditLog).where(
                AuditLog.action == "whatsapp.inbound", AuditLog.entity_id == receipt,
            )):
                await state.redis.eval(COMPLETE, 1, key, lock)
                return
            request.state.tenant_id = str(tenant.id)
            try:
                async with session.begin_nested():
                    patient, reply = await mark_patient(repo, request, digits, name, body)
                if reply is None and patient is not None:
                    if patient.whatsapp_opt_in:
                        async with session.begin_nested():
                            reply = await route_message(repo, request, tenant, patient, body)
                    else:
                        reply = "WhatsApp messages are turned off. Reply START to opt in."
            except HTTPException as error:
                if error.status_code >= 500:
                    raise
                reply = "The pharmacy needs more details to process this request. Please contact the pharmacy."
            await record_audit_log(repo, request, user_id=None, actor_type="whatsapp_agent", action="whatsapp.inbound",
                                   entity_type="whatsapp_message", entity_id=receipt)
            await commit(repo)
        except Exception:
            await state.redis.eval(UNLOCK, 1, key, lock)
            raise
        await state.redis.eval(COMPLETE, 1, key, lock)
        try:
            graph = WhatsAppClient(state.whatsapp_http, state.config, config)
            await graph.message(digits, "text", {"body": reply})
        except (WhatsAppUnavailable, WhatsAppDeliveryError):
            logger.warning("whatsapp_webhook_reply_unavailable", extra={"fields": {"tenant_id": str(repo.tenant_id)}})


@router.post("")
async def receive_webhook(
    request: Request, signature: Annotated[str | None, Header(alias="X-Hub-Signature-256")] = None,
):
    secret = request.app.state.config.whatsapp_app_secret.get_secret_value()
    if not secret:
        raise HTTPException(503, "WhatsApp webhooks are unavailable")
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > 1024 * 1024:
            raise HTTPException(413, "Webhook payload too large")
    expected = "sha256=" + hmac.digest(secret.encode(), raw, "sha256").hex()
    if signature is None or not signature.isascii() or not hmac.compare_digest(signature, expected):
        raise HTTPException(403, "Invalid webhook signature")
    try:
        pending = list(events(json.loads(raw)))
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise HTTPException(400, "Invalid webhook payload") from error
    try:
        for event in pending:
            await process_event(request, *event)
    except RedisError as error:
        raise HTTPException(503, "WhatsApp webhook processing unavailable") from error
    return {"status": "received"}
