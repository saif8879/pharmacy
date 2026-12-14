from datetime import UTC, date, datetime, time
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from app.audit import record_audit_log
from app.dependencies import Owner, Repository, default_branch
from app.features import disabled_pharmacy, tenant_features
from app.models import AuditLog, Branch, Tenant, User
from app.repository import TenantRepository
from app.schemas import (
    AuditEntry, AuditPage, BranchCreate, BranchPatch, BranchProfile, OnboardingPatch,
    OnboardingResult, TenantProfile, UserCreate, UserPatch, UserProfile,
)
from app.security import hash_password

router = APIRouter(prefix="/api/v1", tags=["tenant administration"])


async def lock_tenant(repo: TenantRepository, owner: Owner) -> Tenant:
    tenant = await repo.get(Tenant, owner.tenant_id, lock=True)
    if tenant is None or not tenant.is_active:
        raise disabled_pharmacy()
    current = await repo.session.scalar(
        repo.select(User).where(User.id == owner.user_id).execution_options(populate_existing=True)
    )
    if current is None or not current.is_active or current.role != "owner_admin":
        raise HTTPException(403, "Insufficient permissions")
    return tenant


async def branch_or_404(repo: TenantRepository, branch_id: UUID) -> Branch:
    branch = await repo.get(Branch, branch_id)
    if branch is None:
        raise HTTPException(404, "Branch not found")
    return branch


async def commit(repo: TenantRepository) -> None:
    try:
        await repo.session.commit()
    except IntegrityError as error:
        if getattr(error.orig, "sqlstate", None) != "23505":
            raise
        raise HTTPException(409, "A record with these details already exists") from error


def apply_changes(row, values: dict) -> None:
    for field, value in values.items():
        setattr(row, field, value)


async def enforce_limit(repo, tenant, model, key, label):
    query = repo.select(model)
    if model is User:
        query = query.where(User.is_active.is_(True))
    count = await repo.session.scalar(select(func.count()).select_from(query.subquery()))
    if count >= tenant_features(tenant)[key]:
        raise HTTPException(403, f"{label.capitalize()} limit reached. Contact support to upgrade your plan.")


async def audit_change(repo: TenantRepository, request: Request, owner: Owner, **event) -> None:
    try:
        await record_audit_log(repo, request, user_id=owner.user_id, **event)
    except IntegrityError as error:
        if getattr(error.orig, "sqlstate", None) != "23505":
            raise
        raise HTTPException(409, "A record with these details already exists") from error


async def validate_assignment(repo: TenantRepository, role: str, branch_id: UUID | None) -> None:
    if branch_id is None:
        if role != "owner_admin":
            raise HTTPException(422, "Staff users require a branch")
        return
    branch = await branch_or_404(repo, branch_id)
    if not branch.is_active:
        raise HTTPException(422, "The assigned branch must be active")


async def verify_unique_contact(
    repo: TenantRepository, email: str | None, phone: str | None, *, excluding: UUID | None = None,
) -> None:
    conditions = []
    if email is not None:
        conditions.append(func.lower(User.email) == email)
    if phone is not None:
        conditions.append(User.phone == phone)
    if not conditions:
        return
    query = repo.select(User).where(or_(*conditions))
    if excluding is not None:
        query = query.where(User.id != excluding)
    if await repo.session.scalar(query.limit(1)) is not None:
        raise HTTPException(409, "A user with this email or phone already exists")


@router.patch("/tenant/onboarding")
async def onboarding(
    payload: OnboardingPatch, request: Request, owner: Owner, repo: Repository,
) -> OnboardingResult:
    tenant = await lock_tenant(repo, owner)
    branch = await default_branch(repo, tenant)
    if branch is None:
        raise HTTPException(409, "Create an active branch before updating onboarding")
    before = {
        "tenant": TenantProfile.model_validate(tenant).model_dump(),
        "default_branch": BranchProfile.model_validate(branch).model_dump(),
    }
    apply_changes(tenant, payload.model_dump(exclude_unset=True, exclude={"default_branch", "tax_settings"}))
    settings = {**tenant.settings, "default_branch_id": str(branch.id)}
    if "tax_settings" in payload.model_fields_set:
        settings["tax"] = payload.tax_settings or {}
    tenant.settings = settings
    tenant.updated_at = datetime.now(UTC)
    if payload.default_branch:
        apply_changes(branch, payload.default_branch.model_dump(exclude_unset=True))
    after = OnboardingResult(
        tenant=TenantProfile.model_validate(tenant), default_branch=BranchProfile.model_validate(branch),
    )
    await audit_change(
        repo, request, owner, action="onboarding.update", entity_type="tenant", entity_id=tenant.id,
        old_values=before, new_values=after.model_dump(),
    )
    await commit(repo)
    return after


@router.get("/branches")
async def list_branches(owner: Owner, repo: Repository) -> list[BranchProfile]:
    branches = await repo.session.scalars(repo.select(Branch).order_by(Branch.created_at, Branch.id))
    return [BranchProfile.model_validate(branch) for branch in branches]


@router.post("/branches", status_code=201)
async def create_branch(payload: BranchCreate, request: Request, owner: Owner, repo: Repository) -> BranchProfile:
    tenant = await lock_tenant(repo, owner)
    await enforce_limit(repo, tenant, Branch, "max_branches", "branch")
    branch = Branch(id=uuid4(), **payload.model_dump())
    repo.add(branch)
    result = BranchProfile.model_validate(branch)
    await audit_change(
        repo, request, owner, action="branch.create", entity_type="branch", entity_id=branch.id,
        new_values=result.model_dump(),
    )
    await commit(repo)
    return result


@router.patch("/branches/{branch_id}")
async def update_branch(
    branch_id: UUID, payload: BranchPatch, request: Request, owner: Owner, repo: Repository,
) -> BranchProfile:
    await lock_tenant(repo, owner)
    branch = await branch_or_404(repo, branch_id)
    before = BranchProfile.model_validate(branch)
    apply_changes(branch, payload.model_dump(exclude_unset=True))
    result = BranchProfile.model_validate(branch)
    if before != result:
        await audit_change(
            repo, request, owner, action="branch.update", entity_type="branch", entity_id=branch_id,
            old_values=before.model_dump(), new_values=result.model_dump(),
        )
    await commit(repo)
    return result


@router.get("/users")
async def list_users(owner: Owner, repo: Repository) -> list[UserProfile]:
    users = await repo.session.scalars(repo.select(User).where(User.role != "family_member").order_by(User.created_at, User.id))
    return [UserProfile.model_validate(user) for user in users]


@router.post("/users", status_code=201)
async def create_user(payload: UserCreate, request: Request, owner: Owner, repo: Repository) -> UserProfile:
    password_hash = await hash_password(payload.password)
    tenant = await lock_tenant(repo, owner)
    if payload.is_active:
        await enforce_limit(repo, tenant, User, "max_users", "user")
    await validate_assignment(repo, payload.role, payload.branch_id)
    email = payload.email.lower()
    await verify_unique_contact(repo, email, payload.phone)
    values = payload.model_dump(exclude={"password", "email"})
    user = User(id=uuid4(), email=email, password_hash=password_hash, **values)
    repo.add(user)
    result = UserProfile.model_validate(user)
    await audit_change(
        repo, request, owner, action="user.create", entity_type="user", entity_id=user.id,
        new_values=result.model_dump(),
    )
    await commit(repo)
    return result


@router.patch("/users/{user_id}")
async def update_user(
    user_id: UUID, payload: UserPatch, request: Request, owner: Owner, repo: Repository,
) -> UserProfile:
    password_hash = await hash_password(payload.password) if payload.password is not None else None
    tenant = await lock_tenant(repo, owner)
    user = await repo.get(User, user_id)
    if user is None or user.role == "family_member":
        raise HTTPException(404, "User not found")
    if payload.is_active is True and not user.is_active:
        await enforce_limit(repo, tenant, User, "max_users", "user")
    before = UserProfile.model_validate(user)
    changes = payload.model_dump(exclude_unset=True, exclude={"password"})
    if "email" in changes:
        changes["email"] = changes["email"].lower()
    if {"role", "branch_id"} & changes.keys() or changes.get("is_active") is True:
        await validate_assignment(repo, changes.get("role", user.role), changes.get("branch_id", user.branch_id))
    await verify_unique_contact(repo, changes.get("email"), changes.get("phone"), excluding=user.id)
    if user.id == owner.user_id and (
        changes.get("is_active") is False or changes.get("role", user.role) != "owner_admin"
        or changes.get("branch_id", user.branch_id) != user.branch_id
    ):
        raise HTTPException(409, "An administrator cannot change their own role, status, or branch access")

    apply_changes(user, changes)
    if password_hash is not None:
        user.password_hash = password_hash
    result = UserProfile.model_validate(user)
    actions = []
    if before.role != result.role:
        actions.append("user.role_change")
    if before.is_active != result.is_active:
        actions.append("user.status_change")
    if before != result and not actions:
        actions.append("user.update")
    if password_hash is not None:
        actions.append("user.password_reset")
    for action in actions:
        await audit_change(
            repo, request, owner, action=action, entity_type="user", entity_id=user.id,
            old_values=before.model_dump(), new_values=result.model_dump(),
        )
    await commit(repo)
    return result


@router.get("/audit-logs")
async def list_audit_logs(
    owner: Owner, repo: Repository,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    action: Annotated[str | None, Query(max_length=100)] = None,
    entity_type: Annotated[str | None, Query(max_length=50)] = None,
    entity_id: UUID | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> AuditPage:
    if date_from and date_to and date_from > date_to:
        raise HTTPException(422, "date_from must be on or before date_to")
    query = repo.select(AuditLog)
    for column, value in ((AuditLog.action, action), (AuditLog.entity_type, entity_type), (AuditLog.entity_id, entity_id)):
        if value is not None:
            query = query.where(column == value)
    if date_from:
        query = query.where(AuditLog.created_at >= datetime.combine(date_from, time.min, UTC))
    if date_to:
        query = query.where(AuditLog.created_at <= datetime.combine(date_to, time.max, UTC))
    total = await repo.session.scalar(select(func.count()).select_from(query.subquery()))
    items = await repo.session.scalars(
        query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).offset(offset).limit(limit)
    )
    return AuditPage(items=[AuditEntry.model_validate(item) for item in items], limit=limit, offset=offset, total=total)
