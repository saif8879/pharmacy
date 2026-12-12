from ipaddress import ip_address
from uuid import UUID

from fastapi import Request
from fastapi.encoders import jsonable_encoder

from app.models import AuditLog
from app.repository import TenantRepository


async def record_audit_log(
    repo: TenantRepository,
    request: Request | None,
    *,
    user_id: UUID | None,
    action: str,
    entity_type: str,
    entity_id: UUID | None = None,
    old_values: dict | None = None,
    new_values: dict | None = None,
    actor_type: str = "user",
) -> None:
    address = None
    if request is not None and request.client:
        try:
            address = ip_address(request.client.host)
        except ValueError:
            pass
    repo.add(AuditLog(
        user_id=user_id, actor_type=actor_type, action=action,
        entity_type=entity_type, entity_id=entity_id,
        old_values=jsonable_encoder(old_values), new_values=jsonable_encoder(new_values),
        ip_address=address,
    ))
    await repo.session.flush()


async def record_platform_audit(
    session, request, actor, action, *, tenant_id=None, before=None, after=None, entity_type=None, entity_id=None,
):
    address = None
    if request.client:
        try:
            address = ip_address(request.client.host)
        except ValueError:
            pass
    session.add(AuditLog(
        tenant_id=tenant_id, platform_admin_id=actor.id, actor_type="platform_admin", action=action,
        entity_type=entity_type or ("tenant" if tenant_id else "platform"), entity_id=entity_id or tenant_id or actor.id,
        old_values=jsonable_encoder(before), new_values=jsonable_encoder(after), ip_address=address,
    ))
    await session.flush()
