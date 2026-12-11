import asyncio
import os
from datetime import date
from uuid import uuid4

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from starlette.requests import Request

from app.dependencies import TenantPrincipal, require_principal, require_roles
from app.main import create_app
from app.models import Branch, Item, ItemBatch, Tenant
from app.repository import TenantRepository
from app.settings import Settings

live = pytest.mark.skipif(os.getenv("PHARMACY_LIVE_TESTS") != "1", reason="requires live services")
live_postgres = pytest.mark.skipif(
    os.getenv("PHARMACY_POSTGRES_TESTS") != "1" and os.getenv("PHARMACY_LIVE_TESTS") != "1",
    reason="requires live PostgreSQL",
)


def test_role_guard():
    request = Request({"type": "http", "headers": [(b"x-tenant-id", str(uuid4()).encode())]})
    with pytest.raises(HTTPException) as missing:
        require_principal(request)
    assert missing.value.status_code == 401

    request.state.tenant_principal = TenantPrincipal(uuid4(), "cashier")
    principal = require_principal(request)
    with pytest.raises(HTTPException) as forbidden:
        require_roles("owner_admin")(principal)
    assert forbidden.value.status_code == 403
    assert require_roles("cashier")(principal) == principal


def test_repository_scopes_reads_and_inserts():
    tenant_id = uuid4()
    session = AsyncSession()
    repository = TenantRepository(session, tenant_id)
    query = repository.select(Item)
    assert list(query.compile().params.values()) == [tenant_id]

    item = Item(brand_name="Test item")
    repository.add(item)
    assert item.tenant_id == tenant_id
    with pytest.raises(ValueError):
        repository.add(Item(tenant_id=uuid4(), brand_name="Other tenant"))


@live
def test_health_with_live_services():
    async def request_health():
        app = create_app()
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                return await client.get("/api/v1/health")

    response = asyncio.run(request_health())
    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy",
        "services": {"postgres": "healthy", "redis": "healthy", "typesense": "healthy"},
    }


@live_postgres
def test_live_tenant_isolation_and_stock_lock():
    async def verify():
        engine = create_async_engine(Settings().database_url)
        tenant_ids = [uuid4(), uuid4()]
        try:
            async with AsyncSession(engine, expire_on_commit=False) as session, session.begin():
                session.add_all([
                    Tenant(id=tenant_id, pharmcode=str(tenant_id), name="Integration test")
                    for tenant_id in tenant_ids
                ])
                await session.flush()
                first = TenantRepository(session, tenant_ids[0])
                second = TenantRepository(session, tenant_ids[1])
                first.add(branch := Branch(name="Branch"))
                first.add(item := Item(brand_name="Integration test"))
                second.add(other := Item(brand_name="Integration test"))
                await session.flush()
                first.add(batch := ItemBatch(
                    branch_id=branch.id, item_id=item.id, batch_no="test",
                    expiry_date=date(2030, 1, 1),
                    mrp=10, purchase_rate=5, sale_rate=8, qty_on_hand=2,
                ))

            async with AsyncSession(engine) as holder, holder.begin():
                repo = TenantRepository(holder, tenant_ids[0])
                data = await holder.scalars(repo.select(Item).where(Item.id.in_([item.id, other.id])))
                assert [row.id for row in data] == [item.id]
                stock_query = repo.select(ItemBatch).where(ItemBatch.id == batch.id).with_for_update()
                locked = (await holder.scalars(stock_query)).one()
                locked.qty_on_hand -= 1
                async with AsyncSession(engine) as contender:
                    with pytest.raises(DBAPIError) as error:
                        async with contender.begin():
                            await contender.execute(text("SET LOCAL lock_timeout = '250ms'"))
                            await contender.execute(stock_query)
                    assert error.value.orig.sqlstate == "55P03"

            async with AsyncSession(engine) as session:
                quantity = await session.scalar(select(ItemBatch.qty_on_hand).where(ItemBatch.id == batch.id))
                assert quantity == 1
        finally:
            try:
                async with engine.begin() as connection:
                    await connection.execute(delete(Tenant).where(Tenant.id.in_(tenant_ids)))
            finally:
                await engine.dispose()

    asyncio.run(verify())
