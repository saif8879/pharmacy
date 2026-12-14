"""Durable PostgreSQL work queue. Multiple workers claim disjoint rows."""
import asyncio
import json
import logging
import random
import signal
from contextlib import AsyncExitStack
from datetime import timedelta

import httpx
from redis.asyncio import Redis
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import Customer, Sale, Tenant, User
from app.operations import configure_logging
from app.repository import TenantRepository
from app.settings import Settings
from app.wa_core import REDIRECT, classify, connected, digest, eligible, now, phone, restricted_question, safe_template, unseal, window_open
from app.wa_models import Account, Conversation, Endpoint, Event, Link, Message, Person, Template
from app.wa_pricing import apply_status
from app.wa_routing import inbound
from app.whatsapp_client import GRAPH_URL, WhatsAppClient, WhatsAppDeliveryError, WhatsAppUnavailable

logger = logging.getLogger(__name__)


def retry(row):
    if row.attempts >= 5:
        row.status = "dead"
    else:
        row.status = "queued"
        row.due_at = now() + timedelta(seconds=2 ** row.attempts + random.random())


async def process_event(sessions, settings):
    async with sessions.begin() as session:
        account = await session.get(Account, 1)
        if not account:
            return False
        event = await session.scalar(select(Event).where(
            Event.status == "queued", Event.due_at <= func.now(),
        ).order_by(Event.due_at, Event.created_at, Event.id).limit(1).with_for_update(skip_locked=True))
        if not event:
            return False
        event.attempts += 1
        try:
            async with session.begin_nested():
                data = json.loads(unseal(settings, event.payload))
                if event.event == "incoming":
                    await inbound(session, settings, account, event, data)
                else:
                    await apply_status(session, account, event, data)
                event.status, event.payload = "done", None
        except Exception as error:
            logger.warning("wa_event_error", extra={"fields": {"error_type": type(error).__name__}})
            retry(event)
        return True


async def decision(session, account, row, endpoint, template, settings):
    if not connected(account) or row.phone_number_id != account.phone_number_id:
        return "sender_disabled"
    if not endpoint or endpoint.stopped:
        return "opted_out"
    number = unseal(settings, endpoint.encrypted_phone)
    if not number.startswith("91") or len(number) != 12 or row.market not in account.policy["markets"]:
        return "country_restricted"
    if row.purpose not in account.policy["purposes"]:
        return "purpose_disabled"
    if row.purpose == "routing" and not row.tenant_id:
        return "allow" if window_open(endpoint.last_in) else "window_closed"
    if not row.tenant_id:
        return "unassigned"
    repo = TenantRepository(session, row.tenant_id)
    if not eligible(await repo.get(Tenant, row.tenant_id)):
        return "pharmacy_disabled"
    conversation = await repo.get(Conversation, row.conversation_id)
    link = await repo.get(Link, conversation.link_id)
    person = await session.get(Person, link.person_id)
    customer = await repo.get(Customer, row.customer_id)
    if (not link.consent or link.paused or not link.verified_at or person.endpoint != endpoint.id
            or not customer or not customer.whatsapp_opt_in or link.customer_id != customer.id
            or phone(customer.phone) != number or digest(settings, number) != endpoint.id):
        return "consent_or_identity_changed"
    if row.purpose == "service" and not row.actor:
        return "unauthorized"
    if row.actor:
        user = await repo.get(User, row.actor)
        if not user or not user.is_active or user.role not in ("owner_admin", "pharmacist"):
            return "unauthorized"
        if conversation.status != "open" or conversation.assigned_to != row.actor or endpoint.active_link != link.id:
            return "assignment_changed"
        if await restricted_question(repo, conversation) and (row.template_id or unseal(settings, row.content) != REDIRECT):
            return "private_question"
    if row.template_id:
        if (not template or not template.reviewed or not template.usable or template.waba != account.waba_id
                or template.status != "APPROVED" or template.purpose != row.purpose or template.category != "utility"
                or not safe_template(template.body, row.purpose)
                or not row.content or unseal(settings, row.content) != template.body
                or not account.synced_at or now() - account.synced_at > timedelta(days=1)):
            return "template_unavailable"
        if not link.preferences.get(row.purpose):
            return "purpose_not_authorized"
        if row.sale_id:
            sale = await repo.get(Sale, row.sale_id)
            if not sale or sale.customer_id != customer.id or sale.status not in ("completed", "partially_returned"):
                return "transaction_changed"
            if row.purpose == "payment_due" and not sale.due_amount:
                return "paid"
        count = await session.scalar(repo.select(Message).where(
            Message.customer_id == customer.id, Message.template_id.is_not(None),
            Message.sent_at > now() - timedelta(hours=24), Message.id != row.id,
            Message.status.not_in(["failed", "blocked", "dead"]),
        ).with_only_columns(func.count()))
        if count >= min(account.policy["daily_limit"], link.preferences.get("daily_limit", 2)):
            return "frequency_limit"
    elif not row.actor or not window_open(conversation.last_in):
        return "window_closed"
    elif classify(unseal(settings, row.content)) != "service":
        return "restricted_content"
    return "allow"


async def process_send(sessions, settings, http, redis):
    async with sessions.begin() as session:
        row = await session.scalar(select(Message).where(
            Message.status == "queued", Message.direction == "out", Message.due_at <= func.now(),
        ).order_by(Message.priority, Message.due_at, Message.id).limit(1).with_for_update(skip_locked=True))
        if not row:
            return False
        account = await session.get(Account, 1)
        endpoint = await session.get(Endpoint, row.endpoint, with_for_update=True)
        template = await session.get(Template, row.template_id) if row.template_id else None
        try:
            async with session.begin_nested():
                row.decision = await decision(session, account, row, endpoint, template, settings)
        except Exception as error:
            logger.warning("wa_validation_error", extra={"fields": {"error_type": type(error).__name__}})
            row.attempts += 1
            row.decision = "validation_error"
            retry(row)
            return True
        if row.decision != "allow":
            row.status = "blocked"
            return True
        # Rate limit the shared sender, independent of worker or pharmacy count.
        bucket = f"wa:rate:{row.phone_number_id}:{int(now().timestamp())}"
        count, _ = await redis.pipeline().incr(bucket).expire(bucket, 3).execute()
        if count > account.policy["per_second"]:
            row.due_at = now() + timedelta(seconds=1)
            return True
        row.attempts += 1
        row.status, row.sent_at = "sending", now()
        target = row.id
        number = unseal(settings, endpoint.encrypted_phone)
        body = unseal(settings, row.content) if row.content else None
    # Do not hold pharmacy locks across Graph requests. A lost response is
    # uncertain, never an automatic replay. Status callbacks carry target.
    try:
        wamid = await WhatsAppClient(http, settings, account).send(target, number, template, body)
    except (WhatsAppDeliveryError, WhatsAppUnavailable) as error:
        async with sessions.begin() as session:
            row = await session.get(Message, target, with_for_update=True)
            if row and row.status == "sending":
                if isinstance(error, WhatsAppDeliveryError) and error.retryable:
                    retry(row)
                else:
                    row.status = "dead"
                row.decision = "provider_unconfirmed"
    else:
        async with sessions.begin() as session:
            row = await session.get(Message, target, with_for_update=True)
            if row and row.status == "sending":
                row.wamid, row.status = wamid, "accepted"
    return True


async def housekeeping(sessions):
    async with sessions.begin() as session:
        account = await session.get(Account, 1)
        if not account:
            return
        cutoff = now() - timedelta(days=account.policy["retention_days"])
        await session.execute(update(Message).where(Message.content.is_not(None), Message.created_at < cutoff,
                                                     Message.status != "queued").values(content=None))
        await session.execute(update(Event).where(Event.created_at < cutoff, Event.payload.is_not(None)).values(payload=None, status="expired"))
        await session.execute(update(Message).where(Message.status == "sending", Message.sent_at < now() - timedelta(minutes=5)
                                                     ).values(status="dead", decision="uncertain_delivery"))


async def sync_if_due(sessions, settings, http):
    from app.whatsapp_settings import refresh_inventory
    async with sessions.begin() as session:
        account = await session.get(Account, 1)
        if account and account.is_enabled and account.verified_at and (
                not account.synced_at or now() - account.synced_at > timedelta(hours=12)):
            count = await refresh_inventory(session, account, settings, http)
            logger.info("wa_inventory_refresh", extra={"fields": {"templates": count}})


async def run():
    configure_logging()
    settings = Settings()
    stopping = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stopping.set)
    async with AsyncExitStack() as stack:
        engine = create_async_engine(settings.database_url, pool_pre_ping=True)
        stack.push_async_callback(engine.dispose)
        redis = Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=2)
        stack.push_async_callback(redis.aclose)
        http = await stack.enter_async_context(httpx.AsyncClient(base_url=GRAPH_URL, timeout=10))
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        while not stopping.is_set():
            try:
                if await redis.set("wa:maintenance", "1", ex=3600, nx=True):
                    await housekeeping(sessions)
                if await redis.set("wa:template_refresh", "1", ex=900, nx=True):
                    await sync_if_due(sessions, settings, http)
                work = await process_event(sessions, settings)
                sent = await process_send(sessions, settings, http, redis)
                if not work and not sent:
                    await asyncio.sleep(0.75)
            except Exception as error:
                logger.error("wa_worker_error", extra={"fields": {"error_type": type(error).__name__}})
                await asyncio.sleep(2)


if __name__ == "__main__":
    asyncio.run(run())
