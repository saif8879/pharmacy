from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.models import Tenant, TenantWhatsAppConfig


class FeatureSwitches(BaseModel):
    model_config = ConfigDict(extra="forbid")

    whatsapp_enabled: StrictBool = False
    bulk_import_enabled: StrictBool = True
    tally_export_enabled: StrictBool = True
    custom_fields_enabled: StrictBool = True


class TenantFeatures(FeatureSwitches):
    max_branches: int = Field(default=5, ge=1, le=10000, strict=True)
    max_users: int = Field(default=20, ge=1, le=10000, strict=True)


DEFAULT_FEATURES = TenantFeatures().model_dump()
DISABLED_MESSAGE = "Pharmacy account is disabled. Contact support."


def tenant_features(tenant) -> dict:
    return {**DEFAULT_FEATURES, **(tenant.feature_flags or {})}


def disabled_pharmacy():
    return HTTPException(403, DISABLED_MESSAGE)


async def whatsapp_available(repo, tenant):
    return tenant.is_active and tenant_features(tenant)["whatsapp_enabled"] and (
        await repo.session.scalar(repo.select(TenantWhatsAppConfig).where(
            TenantWhatsAppConfig.is_enabled.is_(True),
        ).with_only_columns(TenantWhatsAppConfig.tenant_id)) is not None
    )


async def require_whatsapp_feature(repo):
    tenant = await repo.get(Tenant, repo.tenant_id)
    if tenant is None or not tenant.is_active:
        raise disabled_pharmacy()
    if not tenant_features(tenant)["whatsapp_enabled"]:
        raise HTTPException(403, "WhatsApp is disabled for this pharmacy")
