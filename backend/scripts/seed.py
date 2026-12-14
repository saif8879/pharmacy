"""Load the two disposable pharmacy demos into a migrated development stack."""

import asyncio
import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

import httpx
from redis.asyncio import Redis
from sqlalchemy import event, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from starlette.requests import Request

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.custom_fields import cache_key
from app.dependencies import TenantContext
from app.features import FeatureSwitches
from app.medicine_index import reindex_items
from app.models import (
    AuditLog, Base, Branch, CustomFieldDefinition, Customer, CustomerFamilyMember, Item, ItemBatch,
    LedgerEntry, Payment, PlatformAdmin, Purchase, Sale, StockLedger, SubscriptionPlan, Supplier, Tenant, User,
)
from app.purchases import inward, replace_lines
from app.repository import TenantRepository
from app.sales import build_lines, complete_sale, sale_lines, stage_sale_return
from app.search import TypesenseClient
from app.security import hash_password
from app.settings import Settings
from app.subscriptions import assign_plan
from app.transaction_schemas import PurchaseLineInput, ReturnInput, SaleLineInput, SaleTender, Tender
from app.transactions import kpi_cache_key, lock_batches, money, record_transaction
from scripts.demo_catalog import CUSTOMERS, FAMILIES, MEDICINES, STAFF, SUPPLIERS

DEMO_SLUGS = ("medicare-mumbai", "wellness-pune")
DEMO_PASSWORD = "PharmacyDemo!2026"
DEMO_PLATFORM_EMAIL = "superadmin@pharmacycloud.in"
DEMO_PLATFORM_PASSWORD = "PharmacyPlatformDemo!2026"
DEMO_PLANS = (
    ("Starter", 999, 1, 5, FeatureSwitches(bulk_import_enabled=False, tally_export_enabled=False)),
    ("Growth", 2499, 5, 20, FeatureSwitches(whatsapp_enabled=True)),
    ("Enterprise", 5999, 25, 100, FeatureSwitches(whatsapp_enabled=True)),
)
LOCAL = ZoneInfo("Asia/Kolkata")
DEMO_REQUEST = Request({"type": "http", "client": ("127.0.0.1", 0)})
POSTED_COLUMNS = {
    AuditLog: "created_at", LedgerEntry: "entry_date", Payment: "paid_at", StockLedger: "created_at",
    Purchase: "created_at", Sale: "created_at",
}


@dataclass(frozen=True)
class DemoTenant:
    id: UUID
    slug: str
    branch_ids: tuple[UUID, ...]


def demo_id(slug: str, key: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"pharmacy-cloud/demo/{slug}/{key}")


def set_posting_dates(session, flush_context, instances) -> None:
    posted_at = session.info.get("demo_posted_at")
    if posted_at is not None:
        for row in session.new:
            if column := POSTED_COLUMNS.get(type(row)):
                setattr(row, column, posted_at)


@contextmanager
def posting_at(session: AsyncSession, when: datetime):
    session.info["demo_posted_at"] = when
    try:
        yield
    finally:
        session.info.pop("demo_posted_at", None)


async def ensure[Model: Base](
    repo: TenantRepository, slug: str, model: type[Model], key: str, **values,
) -> Model:
    row_id = demo_id(slug, key)
    existing = await repo.get(model, row_id)
    if existing is not None:
        return existing
    row = model(id=row_id, **values)
    repo.add(row)
    return row


async def demo_identity(session: AsyncSession, slug: str, password_hash: str, *, mumbai: bool):
    tenant_id = demo_id(slug, "tenant")
    tenant = await session.scalar(select(Tenant).where(Tenant.pharmcode == slug).with_for_update())
    if tenant is not None and (tenant.id != tenant_id or tenant.settings.get("demo_seed") != 1):
        raise RuntimeError(f"Refusing to change {slug!r}: this pharmacy was not created by the demo seed")
    if tenant is None:
        tenant = Tenant(
            id=tenant_id, pharmcode=slug, name="MediCare Pharmacy" if mumbai else "Wellness Chemist",
            address="Dadar, Mumbai, Maharashtra" if mumbai else "Shivajinagar, Pune, Maharashtra",
            settings={"demo_seed": 1, "timezone": LOCAL.key, "default_branch_id": str(demo_id(slug, "branch/main"))},
        )
        session.add(tenant)
        await session.flush()

    repo = TenantRepository(session, tenant.id)
    main = await ensure(repo, slug, Branch, "branch/main", name="Main Branch" if mumbai else "Pune Branch",
                        code="MAIN", address=tenant.address, printer_config={"paper": "A4"})
    branches = [main]
    if mumbai:
        branches.append(await ensure(
            repo, slug, Branch, "branch/station", name="Station Branch", code="STATION",
            address="Dadar Station Road, Mumbai", printer_config={"paper": "thermal"},
        ))
    await session.flush()
    for role, username, name in STAFF if mumbai else (("owner_admin", "owner", "Neha Patil"),):
        await ensure(
            repo, slug, User, f"user/{username}", full_name=name, email=f"{username}@{slug}.example.com",
            role=role, password_hash=password_hash,
            branch_id=None if role == "owner_admin" else (branches[-1].id if role == "cashier" else main.id),
        )
    return tenant, repo, branches


async def demo_masters(repo, slug: str, *, mumbai: bool):
    definitions = [("item", "cold_storage", "Cold storage", "boolean", [], True, True)]
    if mumbai:
        definitions.extend([
            ("customer", "blood_group", "Blood group", "select", list(dict.fromkeys(group for _, group in CUSTOMERS)),
             False, True),
            ("sale", "prescription_ref", "Prescription reference", "text", [], False, True),
        ])
    for entity, key, label, kind, options, searchable, show in definitions:
        await ensure(
            repo, slug, CustomFieldDefinition, f"field/{entity}/{key}", entity_type=entity, field_key=key,
            field_label=label, field_type=kind, options=options, is_searchable=searchable, show_in_list=show,
        )

    items = []
    for index, (brand, generic, company, category) in enumerate(MEDICINES if mumbai else MEDICINES[:8], start=1):
        prefix = "890710" if mumbai else "890720"
        code = f"MED-{index:03}"
        barcode_base = f"{prefix}{index:06}"
        check_digit = -sum(int(digit) * (1 if pos % 2 == 0 else 3) for pos, digit in enumerate(barcode_base)) % 10
        items.append(await ensure(
            repo, slug, Item, f"item/{code}", item_code=code, barcode=f"{barcode_base}{check_digit}",
            brand_name=brand, generic_name=generic, company_name=company, category=category,
            hsn_code="30049099", gst_rate=Decimal(12 if index % 4 == 0 else 5),
            rack_location=f"{chr(65 + (index - 1) // 12)}-{(index - 1) % 12 + 1:02}", reorder_level=10,
            custom_fields={"cold_storage": generic in ("Human insulin", "Insulin glargine")},
        ))
    suppliers = []
    for index, name in enumerate(SUPPLIERS if mumbai else ("Pune Medico Distribution",), start=1):
        suppliers.append(await ensure(
            repo, slug, Supplier, f"supplier/{index}", name=name, contact_name=f"Accounts Desk {index}",
            email=f"supplier{index}@{slug}.example.com", phone=f"+91900000010{index}",
            payment_terms=f"Net {15 + (index - 1) * 5}", address="Maharashtra",
        ))

    customers = []
    for index, (name, group) in enumerate(CUSTOMERS if mumbai else (), start=1):
        customer = await ensure(
            repo, slug, Customer, f"customer/{index}", name=name, phone=f"+9190010001{index:02}",
            age=24 + index * 3, whatsapp_opt_in=index <= 4, custom_fields={"blood_group": group},
        )
        customers.append(customer)
        if index <= len(FAMILIES):
            member_name, relation = FAMILIES[index - 1]
            await ensure(
                repo, slug, CustomerFamilyMember, f"family/{index}", customer_id=customer.id,
                name=member_name, relation=relation, age=(31, 62, 8, 39)[index - 1],
            )
    await repo.session.flush()
    return items, suppliers, customers


def purchase_lines_for(items, today: date, *, full_stock: bool, rate_offset: int) -> list[PurchaseLineInput]:
    lines = []
    for item in items:
        index = int(item.item_code.split("-")[-1])
        cost = Decimal(24 + index * 3 + rate_offset)
        for lot in range(2):
            expiry_days = 15 + (index - 1) * 6 if lot == 0 and index <= 8 else 130 + index * 2 + lot * 90
            qty = 3 - lot if full_stock and index <= 6 else 16 + (index % 8) * 3 + lot * 8
            lines.append(PurchaseLineInput(
                item_id=item.id, batch_no=f"{item.item_code}-{'AB'[lot]}", qty=qty,
                expiry_date=today + timedelta(days=expiry_days), cost_rate=cost,
                mrp=cost + 16, sale_rate=cost + 12,
            ))
    return lines


async def demo_purchases(repo, tenant, branches, owner, items, suppliers, today: date, *, mumbai: bool):
    date_received = today - timedelta(days=18)
    for branch_index, branch in enumerate(branches):
        actor = TenantContext(tenant, owner, branch.id)
        branch_items = items if branch_index == 0 else items[:16]
        for index, supplier in enumerate(suppliers):
            order_items = branch_items[index::len(suppliers)]
            if not order_items:
                continue
            key = f"purchase/{branch.code}/{index + 1}"
            pid = demo_id(tenant.pharmcode, key)
            if await repo.get(Purchase, pid) is not None:
                continue
            with posting_at(repo.session, datetime.combine(date_received, time(9, 30), LOCAL)):
                purchase = Purchase(
                    id=pid, branch_id=branch.id, supplier_id=supplier.id,
                    invoice_no=f"DEMO-{branch.code}-{index + 1:02}", invoice_date=date_received,
                    status="draft", created_by=owner.id, notes="Demo opening stock",
                )
                repo.add(purchase)
                await repo.session.flush()
                lines = await replace_lines(repo, purchase, purchase_lines_for(
                    order_items, today, full_stock=mumbai, rate_offset=0 if mumbai else 9,
                ), [])
                initial_payment = money(purchase.grand_total * Decimal("0.35"))
                await inward(repo, actor, purchase, lines, [Tender(mode="bank_transfer", amount=initial_payment)])
                await record_transaction(repo, DEMO_REQUEST, actor, purchase, entity="purchase", action="purchase.inward")


async def demo_sales(repo, tenant, branches, owner, items, customers, today: date, now: datetime):
    slug = tenant.pharmcode
    family = await repo.session.scalar(repo.select(CustomerFamilyMember).where(
        CustomerFamilyMember.customer_id == customers[0].id,
    ))
    branch_batches = {
        (row.branch_id, row.item_id): row
        for row in await repo.session.scalars(repo.select(ItemBatch).where(
            ItemBatch.branch_id.in_([branch.id for branch in branches]), ItemBatch.batch_no.like("MED-%-A"),
        ))
    }
    for index in range(20):
        held = index >= 18
        sale_id = demo_id(slug, f"sale/{index + 1}")
        sale = await repo.get(Sale, sale_id)
        if sale is not None:
            continue
        branch = branches[-1] if index in (5, 11, 17, 19) else branches[0]
        actor = TenantContext(tenant, owner, branch.id)
        customer = customers[index % len(customers)]
        sellable = items[6:16] if branch is branches[-1] else items[6:]
        batch = branch_batches[(branch.id, sellable[index % len(sellable)].id)]
        when = datetime.combine(today - timedelta(days=max(0, 13 - index)), time(9 + index % 8, 15), LOCAL)
        with posting_at(repo.session, min(when, now)):
            sale = Sale(
                id=sale_id, branch_id=branch.id, invoice_no=f"H-DEMO-{index + 1:02}", status="held",
                customer_id=customer.id, family_member_id=family.id if family and customer.id == family.customer_id else None,
                custom_fields={"prescription_ref": f"RX-DEMO-{index + 1:03}"}, created_by=owner.id,
            )
            repo.add(sale)
            await repo.session.flush()
            batches = await lock_batches(repo, branch.id, {batch.id})
            lines = await build_lines(repo, sale, [SaleLineInput(batch_id=batch.id, qty=2 + index % 3)], batches)
            if not held:
                paid = sale.grand_total if index < 2 or index % 5 != 4 else money(sale.grand_total * Decimal("0.60"))
                tender = SaleTender(mode=("cash", "upi", "card")[index % 3], amount=paid)
                await complete_sale(repo, DEMO_REQUEST, actor, sale, lines, batches, [tender])
                sale.completed_at = min(when, now)
            await record_transaction(repo, DEMO_REQUEST, actor, sale, entity="sale", action=f"sale.{sale.status}")

    for index in range(2):
        sale_id = demo_id(slug, f"sale/{index + 1}")
        sale = await repo.get(Sale, sale_id)
        if sale.status not in ("completed", "partially_returned"):
            continue
        line = (await sale_lines(repo, sale))[0]
        if line.returned_qty != 0:
            continue
        if sale.paid_amount != sale.grand_total:
            continue
        refund = money(line.line_total / line.qty)
        return_at = datetime.combine(today - timedelta(days=10 - index), time(12), LOCAL)
        with posting_at(repo.session, return_at):
            await stage_sale_return(sale.id, ReturnInput(
                reason="Demo customer return",
                lines=[{"line_id": line.id, "qty": 1}],
                payments=[{"mode": ("cash", "upi")[index], "amount": refund}],
            ), DEMO_REQUEST, TenantContext(tenant, owner, branches[0].id), repo)


async def seed_database(
    sessions: async_sessionmaker[AsyncSession], *,
    slugs: tuple[str, str] = DEMO_SLUGS, password: str = DEMO_PASSWORD, now: datetime | None = None,
) -> list[DemoTenant]:
    now = now or datetime.now(LOCAL)
    today = now.astimezone(LOCAL).date()
    password_hash = await hash_password(password)
    result = []
    async with sessions.begin() as session:
        # Serialize concurrent invocations, including the first run when there are no tenant rows yet.
        await session.execute(text("SELECT pg_advisory_xact_lock(hashtext('pharmacy-cloud-demo-seed-v1'))"))
        await session.execute(insert(SubscriptionPlan).values([
            {"name": name, "monthly_price": price, "max_branches": branches, "max_users": users,
             "default_feature_flags": flags.model_dump()}
            for name, price, branches, users, flags in DEMO_PLANS
        ]).on_conflict_do_nothing(index_elements=[SubscriptionPlan.name]))
        plans = {plan.name: plan for plan in await session.scalars(
            select(SubscriptionPlan).where(SubscriptionPlan.name.in_(("Starter", "Growth"))),
        )}
        event.listen(session.sync_session, "before_flush", set_posting_dates)
        for index, slug in enumerate(slugs):
            mumbai = index == 0
            tenant, repo, branches = await demo_identity(session, slug, password_hash, mumbai=mumbai)
            if tenant.plan_id is None:
                assign_plan(tenant, plans["Growth" if mumbai else "Starter"])
                tenant.subscription_status = "active"
                tenant.subscription_ends_at = now + timedelta(days=30)
            owner = await repo.get(User, demo_id(slug, "user/owner"))
            items, suppliers, customers = await demo_masters(repo, slug, mumbai=mumbai)
            await demo_purchases(repo, tenant, branches, owner, items, suppliers, today, mumbai=mumbai)
            if mumbai:
                await demo_sales(repo, tenant, branches, owner, items, customers, today, now)
            result.append(DemoTenant(tenant.id, slug, tuple(branch.id for branch in branches)))
    return result


async def publish_demo(
    sessions: async_sessionmaker[AsyncSession], redis: Redis, typesense: TypesenseClient, tenants: list[DemoTenant],
) -> None:
    await typesense.initialize()
    for tenant in tenants:
        async with sessions() as session:
            await reindex_items(TenantRepository(session, tenant.id), typesense)
        await redis.delete(
            *(kpi_cache_key(tenant.id, branch_id) for branch_id in tenant.branch_ids),
            *(cache_key(tenant.id, entity) for entity in ("item", "customer", "sale")),
        )


async def main() -> None:
    settings = Settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis = Redis.from_url(settings.redis_url, socket_timeout=2)
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        tenants = await seed_database(sessions, password=os.getenv("PHARMACY_DEMO_PASSWORD", DEMO_PASSWORD))
        if settings.app_env == "development":
            password_hash = await hash_password(os.getenv("PHARMACY_DEMO_PLATFORM_PASSWORD", DEMO_PLATFORM_PASSWORD))
            async with sessions.begin() as session:
                statement = insert(PlatformAdmin).values(email=DEMO_PLATFORM_EMAIL, password_hash=password_hash)
                await session.execute(statement.on_conflict_do_nothing(index_elements=[PlatformAdmin.email]))
        try:
            async with httpx.AsyncClient(
                base_url=settings.typesense_url, timeout=3,
                headers={"X-TYPESENSE-API-KEY": settings.typesense_api_key.get_secret_value()},
            ) as http:
                await publish_demo(sessions, redis, TypesenseClient(http), tenants)
        except Exception as error:
            raise RuntimeError("Demo data committed to PostgreSQL. Rerun the seed to finish search and cache sync.") from error
        print("Seeded and indexed " + ", ".join(tenant.slug for tenant in tenants))
    finally:
        await redis.aclose()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
