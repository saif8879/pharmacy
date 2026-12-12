import logging
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from pydantic import EmailStr, Field, StrictBool, StringConstraints
from redis.exceptions import RedisError
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from app.audit import record_platform_audit
from app.auth import provision_pharmacy
from app.dependencies import Bearer, Session
from app.features import TenantFeatures, tenant_features
from app.models import Branch, PlatformAdmin, Sale, SubscriptionPlan, Tenant, TenantWhatsAppConfig, User
from app.platform_security import SuperAdmin, issue_platform_session, read_platform_session
from app.repository import TenantRepository
from app.schemas import BranchProfile, Input, Refresh, Signup, TenantProfile, UserProfile
from app.security import hash_password, issue_support_token, unauthorized, verify_password
from app.subscriptions import PlanCreate, PlanPatch, PlanView, SubscriptionPatch, assign_plan, subscription_view

router = APIRouter(prefix="/api/v1/super-admin", tags=["platform administration"])
logger = logging.getLogger(__name__)


class PlatformLogin(Input):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class PharmacyStatus(Input):
    is_active: StrictBool
    suspended_reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


class ImpersonationRequest(Input):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


@router.get("/plans")
async def list_plans(request: Request, session: Session, actor: SuperAdmin) -> list[PlanView]:
    plans = (await session.scalars(select(SubscriptionPlan).order_by(SubscriptionPlan.monthly_price, SubscriptionPlan.name))).all()
    await record_platform_audit(session, request, actor, "platform.plans_view")
    await session.commit()
    return [PlanView.model_validate(plan) for plan in plans]


async def save_plan(session, request, actor, plan, *, before=None):
    try:
        await session.flush()
    except IntegrityError as error:
        if getattr(error.orig, "sqlstate", None) != "23505":
            raise
        raise HTTPException(409, "A subscription plan with this name already exists") from error
    view = PlanView.model_validate(plan)
    await record_platform_audit(session, request, actor, "platform.plan_updated" if before else "platform.plan_created",
                                entity_type="subscription_plan", entity_id=plan.id, before=before, after=view.model_dump())
    await session.commit()
    return view


@router.post("/plans", status_code=201)
async def create_plan(payload: PlanCreate, request: Request, session: Session, actor: SuperAdmin) -> PlanView:
    plan = SubscriptionPlan(**payload.model_dump())
    session.add(plan)
    return await save_plan(session, request, actor, plan)


@router.patch("/plans/{plan_id}")
async def update_plan(plan_id: UUID, payload: PlanPatch, request: Request, session: Session, actor: SuperAdmin) -> PlanView:
    plan = await session.get(SubscriptionPlan, plan_id, with_for_update=True)
    if plan is None:
        raise HTTPException(404, "Subscription plan not found")
    before = PlanView.model_validate(plan).model_dump()
    changes = payload.model_dump(exclude_unset=True)
    if "default_feature_flags" in changes:
        changes["default_feature_flags"] = {**before["default_feature_flags"], **changes["default_feature_flags"]}
    for field, value in changes.items():
        setattr(plan, field, value)
    return await save_plan(session, request, actor, plan, before=before)


@router.post("/auth/login")
async def login(payload: PlatformLogin, request: Request, session: Session):
    admin = await session.scalar(select(PlatformAdmin).where(
        PlatformAdmin.email == payload.email.casefold(), PlatformAdmin.is_active.is_(True),
    ))
    if not await verify_password(payload.password, admin.password_hash if admin else None) or admin is None:
        raise unauthorized()
    tokens = await issue_platform_session(request, admin)
    await record_platform_audit(session, request, admin, "platform.login")
    await session.commit()
    return tokens


@router.post("/auth/refresh")
async def refresh(payload: Refresh, request: Request, session: Session):
    admin, key, raw = await read_platform_session(request, session, payload.refresh_token, refresh=True)
    tokens = await issue_platform_session(request, admin, previous=(key, raw))
    await record_platform_audit(session, request, admin, "platform.refresh")
    await session.commit()
    return tokens


@router.post("/auth/logout", status_code=204)
async def logout(request: Request, session: Session, actor: SuperAdmin, credentials: Bearer):
    sid = credentials.credentials.split(".")[0]
    try:
        await request.app.state.redis.delete(f"super-admin:session:{sid}")
    except RedisError as error:
        raise HTTPException(503, "Session service unavailable") from error
    await record_platform_audit(session, request, actor, "platform.logout")
    await session.commit()
    return Response(status_code=204)


def summary(tenant, branch_count, user_count, configured):
    flags = tenant_features(tenant)
    return {
        **TenantProfile.model_validate(tenant).model_dump(),
        "created_at": tenant.created_at, "is_active": tenant.is_active, "suspended_reason": tenant.suspended_reason,
        "branch_count": branch_count, "user_count": user_count,
        "whatsapp_enabled": tenant.is_active and flags["whatsapp_enabled"] and configured,
    }


def registry_query():
    branches = select(Branch.tenant_id, func.count().label("count")).group_by(Branch.tenant_id).subquery()
    users = select(User.tenant_id, func.count().label("count")).group_by(User.tenant_id).subquery()
    return select(
        Tenant, func.coalesce(branches.c.count, 0), func.coalesce(users.c.count, 0),
        func.coalesce(TenantWhatsAppConfig.is_enabled, False),
    ).outerjoin(branches, branches.c.tenant_id == Tenant.id).outerjoin(users, users.c.tenant_id == Tenant.id).outerjoin(
        TenantWhatsAppConfig, TenantWhatsAppConfig.tenant_id == Tenant.id,
    )


async def find_pharmacy(session, tenant_id, *, lock=False):
    repo = TenantRepository(session, tenant_id)
    tenant = await repo.get(Tenant, tenant_id, lock=lock)
    if tenant is None:
        raise HTTPException(404, "Pharmacy not found")
    return tenant


@router.get("/dashboard")
async def dashboard(request: Request, session: Session, actor: SuperAdmin):
    total, active = (await session.execute(select(
        func.count(), func.count().filter(Tenant.is_active.is_(True)),
    ).select_from(Tenant))).one()
    whatsapp = await session.scalar(select(func.count()).select_from(Tenant).join(
        TenantWhatsAppConfig, TenantWhatsAppConfig.tenant_id == Tenant.id,
    ).where(Tenant.is_active.is_(True), TenantWhatsAppConfig.is_enabled.is_(True),
            Tenant.feature_flags["whatsapp_enabled"].as_boolean().is_(True)))
    branches = await session.scalar(select(func.count()).select_from(Branch))
    users = await session.scalar(select(func.count()).select_from(User))
    recent = (await session.execute(registry_query().order_by(Tenant.created_at.desc(), Tenant.id).limit(8))).all()
    await record_platform_audit(session, request, actor, "platform.dashboard_view")
    await session.commit()
    return {
        "total_pharmacies": total, "active_pharmacies": active, "disabled_pharmacies": total - active,
        "total_branches": branches, "total_users": users, "whatsapp_enabled_pharmacies": whatsapp,
        "recent_signups": [summary(*row) for row in recent],
    }


@router.get("/tenants")
async def pharmacies(
    request: Request, session: Session, actor: SuperAdmin,
    q: Annotated[str, Query(max_length=100)] = "",
    status: Literal["active", "disabled"] | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25, offset: Annotated[int, Query(ge=0)] = 0,
):
    query = registry_query()
    if term := q.strip():
        query = query.where(or_(Tenant.name.icontains(term, autoescape=True), Tenant.pharmcode.icontains(term, autoescape=True)))
    if status:
        query = query.where(Tenant.is_active.is_(status == "active"))
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    results = (await session.execute(query.order_by(Tenant.name, Tenant.id).offset(offset).limit(limit))).all()
    await record_platform_audit(session, request, actor, "platform.tenant_list")
    await session.commit()
    return {"items": [summary(*row) for row in results], "total": total, "limit": limit, "offset": offset}


@router.post("/tenants", status_code=201)
async def create_pharmacy(payload: Signup, request: Request, session: Session, actor: SuperAdmin):
    tenant, _ = await provision_pharmacy(payload, session, await hash_password(payload.password))
    await record_platform_audit(session, request, actor, "platform.tenant_created", tenant_id=tenant.id,
                                after={"pharmcode": tenant.pharmcode, "feature_flags": tenant_features(tenant)})
    await session.commit()
    return {**summary(tenant, 1, 1, False), "feature_flags": tenant_features(tenant)}


@router.get("/tenants/{tenant_id}")
async def pharmacy(tenant_id: UUID, request: Request, session: Session, actor: SuperAdmin):
    await find_pharmacy(session, tenant_id)
    repo = TenantRepository(session, tenant_id)
    row = (await session.execute(registry_query().where(Tenant.id == tenant_id))).one()
    tenant = row[0]
    branches = (await session.scalars(repo.select(Branch).order_by(Branch.name, Branch.id))).all()
    users = (await session.scalars(repo.select(User).order_by(User.full_name, User.id))).all()
    sales = await session.scalar(select(func.count()).select_from(repo.select(Sale).subquery()))
    plan = await session.get(SubscriptionPlan, tenant.plan_id) if tenant.plan_id else None
    await record_platform_audit(session, request, actor, "platform.tenant_view", tenant_id=tenant_id)
    await session.commit()
    return {
        **summary(*row), "feature_flags": tenant_features(tenant),
        "subscription": {**subscription_view(tenant), "plan": PlanView.model_validate(plan) if plan else None},
        "branches": [BranchProfile.model_validate(branch) for branch in branches],
        "users": [UserProfile.model_validate(user) for user in users],
        "usage": {"active_branches": sum(branch.is_active for branch in branches),
                  "active_users": sum(user.is_active for user in users), "sales": sales},
    }


@router.patch("/tenants/{tenant_id}/subscription")
async def change_subscription(
    tenant_id: UUID, payload: SubscriptionPatch, request: Request, session: Session, actor: SuperAdmin,
):
    tenant = await find_pharmacy(session, tenant_id, lock=True)
    before = {**subscription_view(tenant), "feature_flags": tenant_features(tenant)}
    changes = payload.model_dump(exclude_unset=True)
    if "plan_id" in changes and payload.plan_id != tenant.plan_id:
        if payload.plan_id is None:
            tenant.plan_id = None
        else:
            plan = await session.get(SubscriptionPlan, payload.plan_id, with_for_update={"read": True})
            if plan is None:
                raise HTTPException(404, "Subscription plan not found")
            if not plan.is_active:
                raise HTTPException(409, "An inactive plan cannot be assigned")
            assign_plan(tenant, plan)
    for field in ("subscription_status", "subscription_ends_at"):
        if field in changes:
            setattr(tenant, field, changes[field])
    tenant.updated_at = func.now()
    after = {**subscription_view(tenant), "feature_flags": tenant_features(tenant)}
    await record_platform_audit(session, request, actor, "platform.subscription_updated", tenant_id=tenant_id,
                                before=before, after=after)
    await session.commit()
    return after


@router.post("/tenants/{tenant_id}/impersonate")
async def impersonate(
    tenant_id: UUID, payload: ImpersonationRequest, request: Request, response: Response,
    session: Session, actor: SuperAdmin, credentials: Bearer,
):
    tenant = await find_pharmacy(session, tenant_id, lock=True)
    if not tenant.is_active:
        raise HTTPException(409, "Enable the pharmacy before starting a support session")
    repo = TenantRepository(session, tenant_id)
    owner = await session.scalar(repo.select(User).where(User.role == "owner_admin", User.is_active.is_(True)).order_by(
        User.branch_id.is_not(None), User.created_at, User.id,
    ).limit(1))
    if owner is None:
        raise HTTPException(409, "This pharmacy has no active owner admin")
    jti = uuid4()
    await record_platform_audit(session, request, actor, "super_admin.impersonate", tenant_id=tenant_id,
                                after={"reason": payload.reason, "owner_user_id": owner.id, "session_id": jti})
    await session.commit()
    response.headers["Cache-Control"] = "no-store"
    return await issue_support_token(request, tenant, owner, actor, jti, credentials.credentials.split(".", 1)[0])


@router.patch("/tenants/{tenant_id}/status")
async def change_status(tenant_id: UUID, payload: PharmacyStatus, request: Request, session: Session, actor: SuperAdmin):
    tenant = await find_pharmacy(session, tenant_id, lock=True)
    before = {"is_active": tenant.is_active, "suspended_reason": tenant.suspended_reason}
    disabling = tenant.is_active and not payload.is_active
    tenant.is_active = payload.is_active
    if tenant.is_active:
        tenant.suspended_reason = None
    elif "suspended_reason" in payload.model_fields_set:
        tenant.suspended_reason = payload.suspended_reason or None
    if disabling:
        tenant.session_version += 1
        redis = request.app.state.redis
        try:
            async for key in redis.scan_iter(match=f"session:{tenant_id}:*", count=256):
                await redis.delete(key)
        except RedisError:
            logger.warning("tenant_session_purge_failed", extra={"fields": {"tenant_id": str(tenant_id)}})
    after = {"is_active": tenant.is_active, "suspended_reason": tenant.suspended_reason}
    if before != after:
        tenant.updated_at = func.now()
    await record_platform_audit(session, request, actor, "platform.tenant_status", tenant_id=tenant_id,
                                before=before, after=after)
    await session.commit()
    return jsonable_encoder({"id": tenant_id, **after})


@router.patch("/tenants/{tenant_id}/features")
async def change_features(tenant_id: UUID, payload: TenantFeatures, request: Request, session: Session, actor: SuperAdmin):
    tenant = await find_pharmacy(session, tenant_id, lock=True)
    before = tenant_features(tenant)
    tenant.feature_flags = TenantFeatures.model_validate({
        **before, **payload.model_dump(exclude_unset=True),
    }).model_dump()
    tenant.updated_at = func.now()
    await record_platform_audit(session, request, actor, "platform.tenant_features", tenant_id=tenant_id,
                                before=before, after=tenant.feature_flags)
    await session.commit()
    return {"feature_flags": tenant.feature_flags}
