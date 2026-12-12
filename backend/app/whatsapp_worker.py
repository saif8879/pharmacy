import asyncio
import json
import logging
import signal
from contextlib import AsyncExitStack
from hashlib import sha256
from time import time
from uuid import UUID

import httpx
from fastapi import HTTPException
from redis.asyncio import Redis
from sqlalchemy import func
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.audit import record_audit_log
from app.models import Customer, Sale, Tenant
from app.operations import configure_logging
from app.repository import TenantRepository
from app.settings import Settings
from app.transactions import commit
from app.whatsapp_client import GRAPH_URL, WhatsAppClient, WhatsAppDeliveryError, WhatsAppUnavailable
from app.whatsapp_delivery import deliver_invoice, recipient_number
from app.whatsapp_queue import CLAIM, QUEUE
from app.whatsapp_settings import enabled_config

logger = logging.getLogger(__name__)


async def send_job(repo, job, settings, http):
    tenant = await repo.get(Tenant, repo.tenant_id)
    if tenant is None or not tenant.is_active:
        return
    config = await enabled_config(repo)
    target = UUID(job["target_id"])
    kind = job["kind"]
    if kind == "invoice":
        sale = await repo.get(Sale, target)
        if sale is None or not config.auto_send_invoice:
            return
        await deliver_invoice(repo, sale, config, settings, http)
    else:
        patient = await repo.get(Customer, target)
        if patient is None or not patient.whatsapp_opt_in or not (phone := recipient_number(patient.phone)):
            return
        if kind == "refill":
            template = config.refill_template
        elif kind == "payment_due":
            pending = await repo.session.scalar(repo.select(Sale).where(
                Sale.customer_id == target, Sale.status.in_(("completed", "partially_returned")), Sale.due_amount > 0,
            ).with_only_columns(func.count()))
            template = config.payment_due_template if pending else None
        else:
            return
        if not template:
            return
        await WhatsAppClient(http, settings, config).template(phone, template, config.template_language)
    await record_audit_log(repo, None, user_id=None, actor_type="whatsapp_agent",
                           action=f"whatsapp.{kind}_sent", entity_type="sale" if kind == "invoice" else "customer",
                           entity_id=target)
    await commit(repo)


async def handle_job(redis, sessions, settings, http, raw):
    job = json.loads(raw)
    attempt_key = "wa:attempt:" + sha256(raw.encode()).hexdigest()
    try:
        async with sessions() as session:
            await send_job(TenantRepository(session, UUID(job["tenant_id"])), job, settings, http)
    except (HTTPException, WhatsAppUnavailable, WhatsAppDeliveryError) as error:
        if isinstance(error, WhatsAppDeliveryError) and error.retryable:
            attempt = await redis.incr(attempt_key)
            await redis.expire(attempt_key, 3600)
            if attempt < 3:
                await redis.zadd(QUEUE, {raw: int(time()) + 60 * attempt})
                return
        logger.warning("whatsapp_job_skipped_or_rejected", extra={"fields": {
            "tenant_id": job["tenant_id"], "kind": job["kind"], "error_type": type(error).__name__,
        }})
    await redis.zrem(QUEUE, raw)
    await redis.delete(attempt_key)


async def run():
    configure_logging()
    settings = Settings()
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    for value in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(value, stopping.set)
    async with AsyncExitStack() as stack:
        engine = create_async_engine(settings.database_url, pool_pre_ping=True)
        stack.push_async_callback(engine.dispose)
        redis = Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=2)
        stack.push_async_callback(redis.aclose)
        http = await stack.enter_async_context(httpx.AsyncClient(base_url=GRAPH_URL, timeout=10))
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        while not stopping.is_set():
            now = int(time())
            raw = await redis.eval(CLAIM, 1, QUEUE, now, now + 120)
            if raw:
                await handle_job(redis, sessions, settings, http, raw)
            else:
                try:
                    await asyncio.wait_for(stopping.wait(), timeout=1)
                except TimeoutError:
                    pass


if __name__ == "__main__":
    asyncio.run(run())
