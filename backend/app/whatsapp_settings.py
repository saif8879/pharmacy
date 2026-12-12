from datetime import datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field, SecretStr, StringConstraints
from redis.exceptions import RedisError
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from app.audit import record_platform_audit
from app.dependencies import Session
from app.features import require_whatsapp_feature
from app.models import Customer, Sale, Tenant, TenantWhatsAppConfig
from app.report_data import ReportScope, tenant_zone
from app.platform_security import SuperAdmin
from app.repository import TenantRepository
from app.schemas import Input
from app.transactions import commit
from app.whatsapp_client import WhatsAppClient, WhatsAppDeliveryError, WhatsAppUnavailable, cipher, token_digest
from app.whatsapp_queue import enqueue

router = APIRouter(prefix="/api/v1/super-admin/tenants/{tenant_id}/whatsapp", tags=["WhatsApp settings"])
legacy_router = APIRouter(prefix="/api/v1/settings/whatsapp", include_in_schema=False)
GraphID = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,32}$")]
Template = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,100}$")]
Language = Annotated[str, StringConstraints(pattern=r"^[a-z]{2,3}(?:_[A-Z]{2})?$")]
ContactNumber = Annotated[str, StringConstraints(pattern=r"^\+?[1-9][0-9]{7,14}$")]


class WhatsAppSettingsInput(Input):
    phone_number_id: GraphID
    waba_id: GraphID
    access_token: Annotated[SecretStr, Field(min_length=1, max_length=4096)] | None = None
    verify_token: Annotated[SecretStr, Field(min_length=16, max_length=200)] | None = None
    is_enabled: bool = False
    auto_send_invoice: bool = False
    refill_reminder_days: int = Field(default=30, ge=1, le=365)
    invoice_template: Template | None = None
    refill_template: Template | None = None
    payment_due_template: Template | None = None
    template_language: Language = "en_US"


class TestMessage(Input):
    to: ContactNumber
    template: Template = "hello_world"
    language: Language = "en_US"


def public_config(row):
    return {
        "phone_number_id": row.phone_number_id if row else "",
        "waba_id": row.waba_id if row else "",
        "has_access_token": row is not None,
        "has_verify_token": row is not None,
        "is_enabled": row.is_enabled if row else False,
        "auto_send_invoice": row.auto_send_invoice if row else False,
        "refill_reminder_days": row.refill_reminder_days if row else 30,
        "template_language": row.template_language if row else "en_US",
        "invoice_template": row.invoice_template if row else None,
        "refill_template": row.refill_template if row else None,
        "payment_due_template": row.payment_due_template if row else None,
        "webhook_path": "/api/v1/webhooks/whatsapp",
    }


async def enabled_config(repo):
    await require_whatsapp_feature(repo)
    config = await repo.session.scalar(repo.select(TenantWhatsAppConfig).where(TenantWhatsAppConfig.is_enabled))
    if config is None:
        raise HTTPException(403, "WhatsApp is disabled for this pharmacy")
    return config


def delivery_error(error):
    if isinstance(error, WhatsAppUnavailable):
        return HTTPException(503, "WhatsApp credentials are unavailable")
    if error.window_closed:
        return HTTPException(409, "The WhatsApp service window has closed. Set an approved invoice template.")
    return HTTPException(502, "WhatsApp could not confirm the delivery request")


async def whatsapp_repository(tenant_id: UUID, session: Session) -> TenantRepository:
    repo = TenantRepository(session, tenant_id)
    if await repo.get(Tenant, tenant_id) is None:
        raise HTTPException(404, "Pharmacy not found")
    return repo


WhatsAppRepository = Annotated[TenantRepository, Depends(whatsapp_repository)]


@legacy_router.api_route("", methods=["GET", "PUT"])
@legacy_router.post("/test")
@legacy_router.post("/reminders")
async def retired_settings(actor: SuperAdmin):
    raise HTTPException(410, "Use the tenant WhatsApp settings in Super Admin")


@router.get("")
async def read_settings(request: Request, actor: SuperAdmin, repo: WhatsAppRepository):
    row = await repo.session.scalar(repo.select(TenantWhatsAppConfig))
    await record_platform_audit(repo.session, request, actor, "whatsapp.settings_view", tenant_id=repo.tenant_id)
    await commit(repo)
    return public_config(row)


@router.put("")
async def save_settings(payload: WhatsAppSettingsInput, request: Request, actor: SuperAdmin, repo: WhatsAppRepository):
    await repo.get(Tenant, repo.tenant_id, lock=True)
    existing = await repo.session.scalar(repo.select(TenantWhatsAppConfig))
    if existing is None and (payload.access_token is None or payload.verify_token is None):
        raise HTTPException(422, "Enter both WhatsApp tokens when configuring the integration")
    row = existing if existing is not None else TenantWhatsAppConfig()
    before = {"is_enabled": existing.is_enabled, "auto_send_invoice": existing.auto_send_invoice} if existing else None
    values = payload.model_dump(exclude={"access_token", "verify_token"})
    if payload.is_enabled and not request.app.state.config.whatsapp_app_secret.get_secret_value():
        raise HTTPException(503, "Set the server's WhatsApp App Secret before enabling")
    if payload.access_token is not None or payload.is_enabled:
        try:
            fernet = cipher(request.app.state.config)
        except WhatsAppUnavailable as error:
            raise HTTPException(503, "Configure the server's WhatsApp encryption key") from error
        if payload.access_token is not None:
            values["encrypted_access_token"] = fernet.encrypt(payload.access_token.get_secret_value().encode()).decode()
    if payload.verify_token is not None:
        values["verify_token"] = token_digest(payload.verify_token.get_secret_value())
    for key, value in values.items():
        setattr(row, key, value)
    if existing is None:
        repo.add(row)
    try:
        await record_platform_audit(
            repo.session, request, actor, "whatsapp.settings_update", tenant_id=repo.tenant_id,
            before=before, after={"is_enabled": row.is_enabled, "auto_send_invoice": row.auto_send_invoice},
        )
        await commit(repo)
    except IntegrityError as error:
        await repo.session.rollback()
        raise HTTPException(409, "This phone number ID or verification token is already assigned") from error
    return public_config(row)


@router.post("/test")
async def test_connection(payload: TestMessage, request: Request, actor: SuperAdmin, repo: WhatsAppRepository):
    config = await repo.session.scalar(repo.select(TenantWhatsAppConfig))
    if config is None:
        raise HTTPException(409, "Save WhatsApp credentials first")
    state = request.app.state
    try:
        message_id = await WhatsAppClient(state.whatsapp_http, state.config, config).template(
            payload.to.lstrip("+"), payload.template, payload.language,
        )
    except (WhatsAppUnavailable, WhatsAppDeliveryError) as error:
        raise delivery_error(error) from error
    await record_platform_audit(repo.session, request, actor, "whatsapp.connection_test", tenant_id=repo.tenant_id)
    await commit(repo)
    return {"status": "accepted", "message_id": message_id}


@router.post("/reminders", status_code=202)
async def request_reminders(request: Request, actor: SuperAdmin, repo: WhatsAppRepository):
    config = await enabled_config(repo)
    if not (config.refill_template or config.payment_due_template):
        raise HTTPException(409, "Configure an approved reminder template first")
    tenant = await repo.get(Tenant, repo.tenant_id)
    zone = tenant_zone(tenant)
    today = datetime.now(zone).date()
    scope = ReportScope(repo, None, zone, today)
    posted_sales, posted = scope.sales()
    opted_in = repo.select(Customer).where(Customer.whatsapp_opt_in.is_(True)).with_only_columns(Customer.id).subquery()
    posted_sales = posted_sales.where(Sale.customer_id.in_(opted_in.select().with_only_columns(opted_in.c.id)))
    latest = posted_sales.where(Sale.status.in_(("completed", "partially_returned"))).with_only_columns(
        Sale.customer_id, func.max(posted).label("latest"),
    ).group_by(Sale.customer_id).subquery()
    jobs: list[tuple[str, UUID, str]] = []
    if config.refill_template:
        latest_day = scope.day(latest.c.latest)
        before = today - timedelta(days=config.refill_reminder_days)
        records = await repo.session.execute(latest.select().where(
            latest_day.between(before - timedelta(days=6), before),
        ).order_by(latest.c.customer_id))
        jobs.extend(("refill", patient, timestamp.isoformat()) for patient, timestamp in records)
    if config.payment_due_template:
        due = await repo.session.scalars(posted_sales.where(
            Sale.status.in_(("completed", "partially_returned")), Sale.due_amount > 0,
        ).with_only_columns(Sale.customer_id).distinct().order_by(Sale.customer_id))
        week = today.isocalendar()
        jobs.extend(("payment_due", patient, f"{week.year}-{week.week}") for patient in due)
    try:
        count = 0
        for kind, patient, slot in jobs:
            count += await enqueue(request.app.state.redis, repo.tenant_id, kind, patient, slot=slot)
    except RedisError as error:
        raise HTTPException(503, "WhatsApp job queue unavailable") from error
    await record_platform_audit(repo.session, request, actor, "whatsapp.reminders_queued",
                                tenant_id=repo.tenant_id, after={"queued": count})
    await commit(repo)
    return {"queued": count}
