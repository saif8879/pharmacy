from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Branch, FamilyGrant, Tenant, User
from app.features import disabled_pharmacy, tenant_features
from app.repository import TenantRepository
from app.schemas import ROLES
from app.security import TokenClaims, decode_token, unauthorized, verify_support_session
from app.subscriptions import EXPIRED_MESSAGE, effective_subscription_status


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.sessions() as session:
        yield session


Session = Annotated[AsyncSession, Depends(get_session)]
Bearer = Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]


@dataclass(frozen=True)
class TenantContext:
    tenant: Tenant
    user: User
    branch_id: UUID | None
    support_mode: bool = False

    @property
    def subscription_expired(self) -> bool:
        return effective_subscription_status(self.tenant) == "expired"

    @property
    def tenant_id(self) -> UUID:
        return self.tenant.id

    @property
    def user_id(self) -> UUID:
        return self.user.id

    @property
    def role(self) -> str:
        return self.user.role


async def active_identity(session: AsyncSession, claims: TokenClaims, *, lock: bool = False) -> tuple[Tenant, User]:
    repo = TenantRepository(session, claims.tenant_id)
    tenant = await repo.get(Tenant, claims.tenant_id, lock=lock)
    user = await repo.get(User, claims.sub)
    if tenant is None or user is None or not user.is_active:
        raise unauthorized()
    if not tenant.is_active:
        raise disabled_pharmacy()
    if claims.session_version != tenant.session_version:
        raise unauthorized()
    return tenant, user


def accessible_branches(repo: TenantRepository, user: User):
    query = repo.select(Branch).where(Branch.is_active.is_(True))
    if user.role == "family_member":
        branches = repo.select(FamilyGrant).where(FamilyGrant.user_id == user.id).with_only_columns(FamilyGrant.branch_id)
        return query.where(Branch.id.in_(branches)).order_by(Branch.created_at, Branch.id)
    if user.role != "owner_admin" or user.branch_id is not None:
        query = query.where(Branch.id == user.branch_id)
    return query.order_by(Branch.created_at, Branch.id)


async def default_branch(repo: TenantRepository, tenant: Tenant) -> Branch | None:
    query = repo.select(Branch).where(Branch.is_active.is_(True))
    preferred = tenant.settings.get("default_branch_id")
    if preferred:
        try:
            preferred_id = UUID(preferred)
        except (ValueError, TypeError, AttributeError):
            pass
        else:
            query = query.order_by((Branch.id == preferred_id).desc())
    return await repo.session.scalar(query.order_by(Branch.created_at, Branch.id).limit(1))


async def get_current_context(
    request: Request, credentials: Bearer, session: Session,
    selected_branch_id: Annotated[UUID | None, Header(alias="X-Branch-ID")] = None,
) -> TenantContext:
    if credentials is None:
        raise unauthorized()
    config = request.app.state.config
    claims = decode_token(credentials.credentials, "access", config, allow_support=True)
    tenant, user = await active_identity(session, claims)
    support_mode = claims.kind == "support"
    if support_mode:
        await verify_support_session(request, session, claims)
        if user.role != "owner_admin":
            raise unauthorized()
    request.state.tenant_id = str(tenant.id)
    request.state.user_id = str(claims.platform_admin_id if support_mode else user.id)
    repo = TenantRepository(session, tenant.id)

    family = user.role == "family_member"
    route = request.scope["route"].path
    definitions = (route == "/api/v1/custom-fields" and request.method == "GET"
                   and request.query_params.get("entity_type") in {"sale", "customer"})
    if family and not (route == "/api/v1/auth/me" or route.startswith("/api/v1/family/") or definitions):
        raise HTTPException(403, "Family accounts only have access to the business workspace")
    if not family and user.role != "owner_admin" and user.branch_id is None:
        raise HTTPException(403, "An active branch assignment is required")
    if user.branch_id is not None and selected_branch_id not in (None, user.branch_id):
        raise HTTPException(403, "Branch access denied")

    selected = selected_branch_id or user.branch_id
    if selected is None:
        branch = await session.scalar(accessible_branches(repo, user).limit(1)) if family else await default_branch(repo, tenant)
    else:
        branch = await session.scalar(accessible_branches(repo, user).where(Branch.id == selected))
        if branch is None:
            raise HTTPException(403, "Branch access denied")
    context = TenantContext(tenant, user, branch.id if branch else None, support_mode)
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        if support_mode:
            raise HTTPException(403, "Support mode is read-only")
        if context.subscription_expired:
            raise HTTPException(403, EXPIRED_MESSAGE)
    return context


Context = Annotated[TenantContext, Depends(get_current_context)]


def require_roles(*roles: str):
    if not roles or not set(roles) <= ROLES:
        raise ValueError("Specify valid pharmacy roles")

    def authorize(context: Context) -> TenantContext:
        if context.role not in roles:
            raise HTTPException(403, "Insufficient permissions")
        return context

    return authorize


Owner = Annotated[TenantContext, Depends(require_roles("owner_admin"))]


def require_feature(key: str):
    def authorize(context: Context) -> None:
        if not tenant_features(context.tenant)[key]:
            raise HTTPException(403, "This feature is disabled for this pharmacy")

    return authorize


def tenant_repository(session: Session, context: Context) -> TenantRepository:
    return TenantRepository(session, context.tenant_id)


Repository = Annotated[TenantRepository, Depends(tenant_repository)]
