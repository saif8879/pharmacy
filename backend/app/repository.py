from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Base


class TenantRepository:
    """Build tenant-scoped statements from a verified tenant ID."""

    def __init__(self, session: AsyncSession, tenant_id: UUID):
        self.session = session
        self.tenant_id = UUID(str(tenant_id))

    def select(self, model: type[Base]):
        return select(model).where(model.tenant_id == self.tenant_id)

    def add(self, row: Base) -> None:
        if "tenant_id" not in row.__table__.c:
            raise ValueError("The model must be tenant scoped")
        if row.tenant_id not in (None, self.tenant_id):
            raise ValueError("The row belongs to another tenant")
        row.tenant_id = self.tenant_id
        self.session.add(row)
