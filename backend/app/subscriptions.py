from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, StrictBool, StringConstraints, model_validator

from app.features import FeatureSwitches, TenantFeatures
from app.models import SubscriptionPlan, Tenant
from app.schemas import Input, Output

SubscriptionStatus = Literal["trial", "active", "past_due", "expired"]
PlanName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
MonthlyPrice = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]
PlanLimit = Annotated[int, Field(ge=1, le=10000, strict=True)]
EXPIRED_MESSAGE = "Subscription expired. This pharmacy is read-only. Contact support to renew."


class PlanCreate(Input):
    name: PlanName
    monthly_price: MonthlyPrice
    max_branches: PlanLimit
    max_users: PlanLimit
    default_feature_flags: FeatureSwitches = Field(default_factory=FeatureSwitches)
    is_active: StrictBool = True


class PlanPatch(Input):
    name: PlanName | None = None
    monthly_price: MonthlyPrice | None = None
    max_branches: PlanLimit | None = None
    max_users: PlanLimit | None = None
    default_feature_flags: FeatureSwitches | None = None
    is_active: StrictBool | None = None

    @model_validator(mode="after")
    def reject_null_fields(self):
        if any(getattr(self, field) is None for field in self.model_fields_set):
            raise ValueError("Plan fields cannot be null")
        return self


class PlanView(Output):
    id: UUID
    name: str
    monthly_price: Decimal
    max_branches: int
    max_users: int
    default_feature_flags: FeatureSwitches
    is_active: bool


class SubscriptionPatch(Input):
    plan_id: UUID | None = None
    subscription_status: SubscriptionStatus = "active"
    subscription_ends_at: AwareDatetime | None = None


def effective_subscription_status(tenant: Tenant) -> SubscriptionStatus:
    if tenant.subscription_ends_at is not None and tenant.subscription_ends_at <= datetime.now(UTC):
        return "expired"
    return tenant.subscription_status


def subscription_view(tenant: Tenant) -> dict:
    return {
        "plan_id": tenant.plan_id,
        "subscription_status": tenant.subscription_status,
        "effective_subscription_status": effective_subscription_status(tenant),
        "subscription_ends_at": tenant.subscription_ends_at,
    }


def assign_plan(tenant: Tenant, plan: SubscriptionPlan) -> None:
    tenant.plan_id = plan.id
    tenant.feature_flags = TenantFeatures(
        **plan.default_feature_flags, max_branches=plan.max_branches, max_users=plan.max_users,
    ).model_dump()
