from datetime import datetime
from ipaddress import IPv4Address, IPv6Address
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints, model_validator

from app.models import user_role

Role = Literal["owner_admin", "pharmacist", "purchase_manager", "cashier", "accountant"]
ROLES = frozenset(user_role.enums)
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]
Pharmcode = Annotated[str, StringConstraints(
    strip_whitespace=True, to_lower=True, min_length=1, max_length=64,
)]
Password = Annotated[str, Field(min_length=8, max_length=128)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Output(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Signup(Input):
    pharmcode: Pharmcode = Field(pattern=r"^[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*$")
    pharmacy_name: Name
    branch_name: Name = "Main Branch"
    full_name: Name
    email: EmailStr
    phone: ShortText | None = None
    password: Password


class Login(Input):
    pharmcode: Pharmcode
    email: EmailStr | None = None
    phone: ShortText | None = None
    password: Annotated[str, Field(min_length=1, max_length=128)]

    @model_validator(mode="after")
    def one_identifier(self):
        if (self.email is None) == (self.phone is None):
            raise ValueError("Provide exactly one of email or phone")
        return self


class Refresh(Input):
    refresh_token: Annotated[str, Field(min_length=1, max_length=4096)]


class BranchFields(Input):
    code: ShortText | None = None
    address: str | None = None
    phone: ShortText | None = None
    printer_config: dict[str, Any] = Field(default_factory=dict)


class BranchCreate(BranchFields):
    name: Name
    is_active: bool = True


class BranchPatch(BranchFields):
    name: Name | None = None
    is_active: bool | None = None

    @model_validator(mode="after")
    def non_nullable_fields(self):
        for field in ("name", "is_active"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class UserCreate(Input):
    full_name: Name
    email: EmailStr
    phone: ShortText | None = None
    password: Password
    role: Role
    branch_id: UUID | None = None
    is_active: bool = True


class UserPatch(Input):
    full_name: Name | None = None
    email: EmailStr | None = None
    phone: ShortText | None = None
    password: Password | None = None
    role: Role | None = None
    branch_id: UUID | None = None
    is_active: bool | None = None

    @model_validator(mode="after")
    def non_nullable_fields(self):
        for field in self.model_fields_set - {"phone", "branch_id"}:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class DefaultBranchPatch(BranchFields):
    name: Name | None = None

    @model_validator(mode="after")
    def non_null_name(self):
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("name cannot be null")
        return self


class OnboardingPatch(Input):
    name: Name | None = None
    gst_number: ShortText | None = None
    tax_settings: dict[str, Any] | None = None
    address: str | None = None
    owner_contact: ShortText | None = None
    default_branch: DefaultBranchPatch | None = None

    @model_validator(mode="after")
    def non_null_name(self):
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("name cannot be null")
        return self


class BranchProfile(Output):
    id: UUID
    name: str
    code: str | None
    address: str | None
    phone: str | None
    printer_config: dict
    is_active: bool


class UserProfile(Output):
    id: UUID
    full_name: str
    email: str
    phone: str | None
    role: Role | Literal["family_member"]
    branch_id: UUID | None
    is_active: bool
    last_login_at: datetime | None


class TenantProfile(Output):
    id: UUID
    pharmcode: str
    name: str
    gst_number: str | None
    address: str | None
    owner_contact: str | None
    settings: dict


class CurrentProfile(BaseModel):
    feature_flags: dict[str, bool | int]
    whatsapp_enabled: bool
    subscription_status: Literal["trial", "active", "past_due", "expired"]
    subscription_ends_at: datetime | None
    support_mode: bool
    user: UserProfile
    tenant: TenantProfile
    active_branch_id: UUID | None
    branches: list[BranchProfile]


class OnboardingResult(BaseModel):
    tenant: TenantProfile
    default_branch: BranchProfile


class AuditEntry(Output):
    id: UUID
    tenant_id: UUID
    user_id: UUID | None
    platform_admin_id: UUID | None
    actor_type: str
    action: str
    entity_type: str
    entity_id: UUID | None
    old_values: dict | None
    new_values: dict | None
    ip_address: IPv4Address | IPv6Address | None
    created_at: datetime


class AuditPage(BaseModel):
    items: list[AuditEntry]
    limit: int
    offset: int
    total: int
