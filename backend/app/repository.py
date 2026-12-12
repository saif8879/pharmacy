from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Base, Tenant


class TenantRepository:
    """Build tenant-scoped statements from a verified tenant ID."""

    def __init__(self, session: AsyncSession, tenant_id: UUID):
        self.session = session
        self.tenant_id = UUID(str(tenant_id))

    def select[Model: Base](self, model: type[Model]) -> Select[tuple[Model]]:
        scope = Tenant.id if model is Tenant else model.__table__.c.tenant_id
        return select(model).where(scope == self.tenant_id)

    async def get[Model: Base](
        self, model: type[Model], row_id: UUID, *, lock: bool = False,
    ) -> Model | None:
        query = self.select(model).where(model.__table__.c.id == row_id)
        if lock:
            query = query.with_for_update().execution_options(populate_existing=True)
        return await self.session.scalar(query)

    def add(self, row: Base) -> None:
        if "tenant_id" not in row.__table__.c:
            raise ValueError("The model must be tenant scoped")
        if row.tenant_id not in (None, self.tenant_id):
            raise ValueError("The row belongs to another tenant")
        row.tenant_id = self.tenant_id
        self.session.add(row)
