from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.repository import TenantRepository


@dataclass(frozen=True)
class TenantPrincipal:
    tenant_id: UUID
    role: str


def require_principal(request: Request) -> TenantPrincipal:
    # Authentication can populate this server-side context before invoking tenant routes.
    principal = getattr(request.state, "tenant_principal", None)
    if not isinstance(principal, TenantPrincipal):
        raise HTTPException(status_code=401, detail="Authentication required")
    return principal


Principal = Annotated[TenantPrincipal, Depends(require_principal)]


def require_roles(*roles: str) -> Callable[[TenantPrincipal], TenantPrincipal]:
    def authorize(principal: Principal) -> TenantPrincipal:
        if principal.role not in roles:
            raise HTTPException(status_code=403, detail="Insufficient permissions")
        return principal

    return authorize


async def tenant_repository(request: Request, principal: Principal) -> AsyncIterator[TenantRepository]:
    async with AsyncSession(request.app.state.engine, expire_on_commit=False) as session:
        yield TenantRepository(session, principal.tenant_id)
