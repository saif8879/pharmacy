import asyncio
import os
from collections import Counter
from datetime import datetime

import httpx
import pytest
from sqlalchemy import func

from app.models import (
    Branch, Customer, CustomerFamilyMember, CustomFieldDefinition, Item, ItemBatch, LedgerEntry, Payment,
    Purchase, Sale, StockLedger, Supplier, User,
)
from app.repository import TenantRepository
from app.search import TypesenseClient
from app.settings import Settings
from scripts.seed import DEMO_PASSWORD, LOCAL, demo_id, publish_demo, seed_database
from test_phase2 import BASE, api, auth, checked
from test_phase3 import SearchTransport

LIVE = os.getenv("PHARMACY_LIVE_TESTS") == "1"
pytestmark = pytest.mark.skipif(
    os.getenv("PHARMACY_SEED_TESTS") != "1" and not LIVE, reason="requires PostgreSQL and Redis",
)

MODELS = (
    Branch, User, CustomFieldDefinition, Item, ItemBatch, Supplier, Customer, CustomerFamilyMember,
    Purchase, Sale, Payment, LedgerEntry, StockLedger,
)


async def counts(sessions, tenant_id):
    async with sessions() as session:
        repo = TenantRepository(session, tenant_id)
        return {model: await session.scalar(repo.select(model).with_only_columns(func.count(), maintain_column_froms=True))
                for model in MODELS}


async def login(client, slug, username):
    return checked(await client.post(f"{BASE}/auth/login", json={
        "pharmcode": slug, "email": f"{username}@{slug}.example.com", "password": DEMO_PASSWORD,
    }), 200)


async def verify_permissions(client, slug, profile):
    tests = {
        "owner": ("owner_admin", {"/branches": 200, "/users": 200, "/purchases": 200, "/sales": 200}),
        "pharmacist": ("pharmacist", {"/inventory": 200, "/sales": 200, "/purchases": 403, "/reports/daily-sales": 403}),
        "purchases": ("purchase_manager", {
            "/purchases": 200, "/reports/low-stock": 200, "/sales": 403, "/reports/daily-sales": 403,
        }),
        "cashier": ("cashier", {"/sales": 200, "/inventory": 200, "/purchases": 403, "/users": 403}),
        "accountant": ("accountant", {
            "/dashboard/summary": 200, "/reports/daily-sales": 200, "/sales": 403, "/purchases": 403,
        }),
    }
    for username, (role, routes) in tests.items():
        tokens = await login(client, slug, username)
        actual = checked(await client.get(f"{BASE}/auth/me", headers=auth(tokens)), 200)
        assert actual["user"]["role"] == role
        for endpoint, status in routes.items():
            checked(await client.get(f"{BASE}{endpoint}", headers=auth(tokens)), status)
        if username == "cashier":
            assert actual["active_branch_id"] != profile["active_branch_id"]
            checked(await client.get(f"{BASE}/inventory", headers=auth(
                tokens, **{"X-Branch-ID": profile["active_branch_id"]},
            )), 403)


def test_demo_seed_is_idempotent_indexed_and_ready_for_all_roles():
    async def verify():
        settings = Settings()
        transport = None if LIVE else httpx.MockTransport(SearchTransport())
        async with httpx.AsyncClient(
            base_url=settings.typesense_url, transport=transport,
            headers={"X-TYPESENSE-API-KEY": settings.typesense_api_key.get_secret_value()},
        ) as http:
            typesense = TypesenseClient(http)
            async with api(typesense) as (client, slugs, redis, sessions, _):
                now = datetime.now(LOCAL)
                demos = await seed_database(sessions, slugs=tuple(slugs), now=now)
                first_counts = [await counts(sessions, demo.id) for demo in demos]
                assert demos == await seed_database(sessions, slugs=tuple(slugs), now=now)
                assert [await counts(sessions, demo.id) for demo in demos] == first_counts
                await publish_demo(sessions, redis, typesense, demos)
                await publish_demo(sessions, redis, typesense, demos)
                mumbai, pune = first_counts
                assert (mumbai[Branch], mumbai[User], pune[Branch], pune[User]) == (2, 5, 1, 1)
                assert mumbai[Item] >= 50 and mumbai[ItemBatch] >= 2 * mumbai[Item]
                assert (mumbai[Supplier], mumbai[Customer], mumbai[CustomerFamilyMember], mumbai[Sale]) == (5, 10, 4, 20)
                assert mumbai[CustomFieldDefinition] == 3
                assert pune[Item] > 0 and pune[Item] < mumbai[Item]
                assert mumbai[Purchase] >= 5 and mumbai[Payment] > 0 and mumbai[LedgerEntry] > 0

                owner = await login(client, slugs[0], "owner")
                outsider = await login(client, slugs[1], "owner")
                profile = checked(await client.get(f"{BASE}/auth/me", headers=auth(owner)), 200)
                await verify_permissions(client, slugs[0], profile)
                low = checked(await client.get(f"{BASE}/inventory/low-stock", headers=auth(owner)), 200)
                expiry = checked(await client.get(f"{BASE}/inventory/near-expiry", headers=auth(owner)), 200)
                assert low["total"] >= 6 and expiry["total"] >= 6
                assert all(15 <= (datetime.fromisoformat(row["expiry_date"]).date() - now.date()).days <= 60
                           for row in expiry["items"])
                dashboard = checked(await client.get(f"{BASE}/dashboard/summary", headers=auth(owner)), 200)
                assert dashboard["today"]["invoice_count"] > 0 and dashboard["supplier_dues"] > 0
                assert sum(point["invoice_count"] > 0 for point in dashboard["sales_trend_30d"]) >= 10
                party = checked(await client.get(f"{BASE}/reports/supplier-outstanding", headers=auth(owner)), 200)
                assert all(row["total_purchases"] > row["paid"] > 0 for row in party["items"])

                main = checked(await client.get(f"{BASE}/sales", headers=auth(owner)), 200)
                other = checked(await client.get(f"{BASE}/sales", headers=auth(
                    owner, **{"X-Branch-ID": str(demos[0].branch_ids[1])},
                )), 200)
                statuses = Counter(row["status"] for row in main["items"] + other["items"])
                assert statuses == {"completed": 16, "partially_returned": 2, "held": 2}

                brand = {"q": "PyreCal"}
                a = checked(await client.get(f"{BASE}/search/medicines", headers=auth(owner), params=brand), 200)
                b = checked(await client.get(f"{BASE}/search/medicines", headers=auth(outsider), params=brand), 200)
                a_id = str(demo_id(slugs[0], "item/MED-001"))
                b_id = str(demo_id(slugs[1], "item/MED-001"))
                assert a_id in {row["id"] for row in a["items"]}
                assert b_id in {row["id"] for row in b["items"]}
                assert b_id not in {row["id"] for row in a["items"]}
                assert a_id not in {row["id"] for row in b["items"]}
                checked(await client.get(f"{BASE}/items/{a_id}", headers=auth(outsider)), 404)
                hits = await typesense.search_medicines(demos[0].id, "InsuHarbour")
                matching = [hit["document"] for hit in hits["hits"] if hit["document"]["brand_name"] == "InsuHarbour"]
                assert matching[0]["cf_cold_storage"] == "true"

    asyncio.run(verify())
