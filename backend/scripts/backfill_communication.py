"""Attach existing customer profiles without granting consent or sending anything."""
import asyncio
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import Customer, Sale, Tenant
from app.repository import TenantRepository
from app.settings import Settings
from app.wa_models import Link, Person


async def run():
    engine = create_async_engine(Settings().database_url, pool_pre_ping=True)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    count = 0
    try:
        async with sessions() as session:
            ids = list(await session.scalars(select(Tenant.id)))
        for tenant_id in ids:
            cursor = None
            while True:
                async with sessions.begin() as session:
                    repo = TenantRepository(session, tenant_id)
                    if not await repo.get(Tenant, tenant_id, lock=True):
                        break
                    query = repo.select(Customer).where(~repo.select(Link).where(Link.customer_id == Customer.id).exists())
                    if cursor:
                        query = query.where(Customer.id > cursor)
                    batch = list(await session.scalars(query.with_only_columns(Customer.id).order_by(Customer.id).limit(500)))
                    if not batch:
                        break
                    latest = dict((await session.execute(repo.select(Sale).where(Sale.customer_id.in_(batch)).with_only_columns(
                        Sale.customer_id, func.max(Sale.completed_at)).group_by(Sale.customer_id))).all())
                    people = {customer_id: uuid4() for customer_id in batch}
                    session.add_all(Person(id=id_, preferred=tenant_id) for id_ in people.values())
                    await session.flush()
                    for customer_id, person_id in people.items():
                        repo.add(Link(person_id=person_id, customer_id=customer_id, last_purchase=latest.get(customer_id)))
                    count += len(batch)
                    cursor = batch[-1]
        print(f"Added {count} unverified pharmacy links")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(run())
