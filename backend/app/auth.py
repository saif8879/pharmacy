from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request, Response
from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.audit import record_audit_log
from app.dependencies import Bearer, Context, Repository, Session, accessible_branches, active_identity
from app.features import disabled_pharmacy, tenant_features, whatsapp_available
from app.models import Branch, Tenant, User
from app.repository import TenantRepository
from app.schemas import BranchProfile, CurrentProfile, Login, Refresh, Signup, TenantProfile, UserProfile
from app.security import (
    TokenClaims, TokenPair, decode_token, hash_password, issue_tokens, session_key,
    support_key, unauthorized, verify_password,
)
from app.subscriptions import effective_subscription_status

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


async def respond_with_tokens(
    request: Request, response: Response, tenant: Tenant, user: User, *, previous: TokenClaims | None = None,
) -> TokenPair:
    response.headers["Cache-Control"] = "no-store"
    state = request.app.state
    try:
        tokens = await issue_tokens(user, state.config, state.redis,
                                    session_version=tenant.session_version, previous=previous)
    except RedisError as error:
        raise HTTPException(503, "Session service unavailable") from error
    request.state.tenant_id = str(user.tenant_id)
    request.state.user_id = str(user.id)
    return tokens


async def provision_pharmacy(payload: Signup, session: Session, password_hash: str) -> tuple[Tenant, User]:
    tenant = Tenant(name=payload.pharmacy_name, pharmcode=payload.pharmcode)
    session.add(tenant)
    try:
        await session.flush()
    except IntegrityError as error:
        if getattr(error.orig, "sqlstate", None) != "23505":
            raise
        raise HTTPException(409, "Pharmacy code is already in use") from error
    repo = TenantRepository(session, tenant.id)
    branch = Branch(name=payload.branch_name)
    user = User(full_name=payload.full_name, email=payload.email.lower(), phone=payload.phone,
                password_hash=password_hash, role="owner_admin")
    repo.add(branch)
    repo.add(user)
    await session.flush()
    tenant.settings = {"default_branch_id": str(branch.id)}
    return tenant, user


@router.post("/signup", status_code=201)
async def signup(payload: Signup, request: Request, response: Response, session: Session) -> TokenPair:
    password_hash = await hash_password(payload.password)
    async with session.begin():
        tenant, user = await provision_pharmacy(payload, session, password_hash)
        await record_audit_log(
            TenantRepository(session, tenant.id), request, user_id=user.id, action="signup",
            entity_type="tenant", entity_id=tenant.id, new_values={"pharmcode": tenant.pharmcode},
        )
        tokens = await respond_with_tokens(request, response, tenant, user)
    return tokens


@router.post("/login")
async def login(payload: Login, request: Request, response: Response, session: Session) -> TokenPair:
    tenant_id = await session.scalar(select(Tenant.id).where(
        Tenant.pharmcode == payload.pharmcode,
    ))
    if tenant_id is None:
        await verify_password(payload.password, None)
        raise unauthorized()

    repo = TenantRepository(session, tenant_id)
    identifier = (
        func.lower(User.email) == payload.email.lower() if payload.email else User.phone == payload.phone
    )
    matches = (await session.scalars(repo.select(User).where(
        User.is_active.is_(True), identifier,
    ).limit(2))).all()
    user = matches[0] if len(matches) == 1 else None

    if not await verify_password(payload.password, user.password_hash if user else None) or user is None:
        raise unauthorized()

    tenant = await repo.get(Tenant, tenant_id, lock=True)
    if tenant is None:
        raise unauthorized()
    if not tenant.is_active:
        raise disabled_pharmacy()
    previous_login = user.last_login_at
    user.last_login_at = datetime.now(UTC)
    await record_audit_log(
        repo, request, user_id=user.id, action="login", entity_type="user", entity_id=user.id,
        old_values={"last_login_at": previous_login}, new_values={"last_login_at": user.last_login_at},
    )
    tokens = await respond_with_tokens(request, response, tenant, user)
    await session.commit()
    return tokens


@router.post("/refresh")
async def refresh(payload: Refresh, request: Request, response: Response, session: Session) -> TokenPair:
    claims = decode_token(payload.refresh_token, "refresh", request.app.state.config)
    tenant, user = await active_identity(session, claims, lock=True)
    tokens = await respond_with_tokens(request, response, tenant, user, previous=claims)
    await session.commit()
    return tokens


@router.post("/logout", status_code=204)
async def logout(payload: Refresh, request: Request, session: Session) -> Response:
    claims = decode_token(payload.refresh_token, "refresh", request.app.state.config)
    await active_identity(session, claims)
    try:
        await request.app.state.redis.delete(session_key(claims.tenant_id, claims.sub, claims.jti))
    except RedisError as error:
        raise HTTPException(503, "Session service unavailable") from error
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/me")
async def me(context: Context, repo: Repository) -> CurrentProfile:
    branches = await repo.session.scalars(accessible_branches(repo, context.user))
    tenant = TenantProfile.model_validate(context.tenant)
    profiles = [BranchProfile.model_validate(branch) for branch in branches]
    if context.role == "family_member":
        tenant.settings = {}
        tenant.owner_contact = None
        for profile in profiles:
            profile.printer_config = {}
    return CurrentProfile(
        user=UserProfile.model_validate(context.user), tenant=tenant,
        active_branch_id=context.branch_id, branches=profiles,
        feature_flags=tenant_features(context.tenant), whatsapp_enabled=await whatsapp_available(repo, context.tenant),
        subscription_status=effective_subscription_status(context.tenant),
        subscription_ends_at=context.tenant.subscription_ends_at, support_mode=context.support_mode,
    )


@router.post("/support/exit", status_code=204)
async def exit_support(request: Request, credentials: Bearer) -> Response:
    if credentials is None:
        raise unauthorized()
    claims = decode_token(credentials.credentials, "support", request.app.state.config)
    try:
        await request.app.state.redis.delete(support_key(claims.tenant_id, claims.jti))
    except RedisError as error:
        raise HTTPException(503, "Session service unavailable") from error
    return Response(status_code=204)
