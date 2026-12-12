import asyncio
import os
from contextlib import asynccontextmanager
from datetime import date, timedelta
from uuid import UUID

import httpx
import pytest

from app.models import ItemBatch, LedgerEntry, Payment, Sale, StockLedger
from app.repository import TenantRepository
from app.search import TypesenseClient
from app.settings import Settings
from test_phase2 import BASE, api, auth, checked, signup
from test_phase3 import SearchTransport

LIVE = os.getenv("PHARMACY_LIVE_TESTS") == "1"
pytestmark = pytest.mark.skipif(
    os.getenv("PHARMACY_TRANSACTIONS_TESTS") != "1" and not LIVE, reason="requires PostgreSQL and Redis",
)


@asynccontextmanager
async def transactions_api():
    config = Settings()
    transport = None if LIVE else httpx.MockTransport(SearchTransport())
    async with httpx.AsyncClient(
        transport=transport, base_url=config.typesense_url,
        headers={"X-TYPESENSE-API-KEY": config.typesense_api_key.get_secret_value()},
    ) as http:
        typesense = TypesenseClient(http)
        if LIVE:
            await typesense.initialize()
        async with api(typesense) as (client, slugs, redis, sessions, _):
            tokens, profile = await signup(client, slugs[0])
            tenant = UUID(profile["tenant"]["id"])
            key = f"kpi:{tenant}:{profile['active_branch_id']}:today"
            try:
                yield client, auth(tokens), tenant, key, redis, sessions, typesense
            finally:
                await redis.delete(key)


async def create_master(client, headers, path, payload):
    return checked(await client.post(f"{BASE}/{path}", headers=headers, json=payload), 201)


def payment(mode, amount):
    return {"mode": mode, "amount": amount}


async def catalog(client, headers):
    item = await create_master(client, headers, "items", {
        "brand_name": "Phase Four Medicine", "gst_rate": "0.00", "reorder_level": 10,
    })
    supplier = await create_master(client, headers, "suppliers", {"name": "Supplier"})
    customer = await create_master(client, headers, "customers", {"name": "Buyer", "phone": "5550101"})
    return item, supplier, customer


def purchase_data(item, supplier, invoice, *, status="completed", qty=6, batch_name="LOT A", days=30):
    return {
        "supplier_id": supplier["id"], "invoice_no": invoice, "invoice_date": date.today().isoformat(),
        "status": status, "lines": [{
            "item_id": item["id"], "batch_no": batch_name, "expiry_date": (date.today() + timedelta(days=days)).isoformat(),
            "qty": qty, "cost_rate": "10.00", "mrp": "20.00", "sale_rate": "15.00",
        }],
    }


async def stock(sessions, tenant, batch_id):
    async with sessions() as session:
        batch = await TenantRepository(session, tenant).get(ItemBatch, UUID(batch_id))
        return batch.qty_on_hand


async def rows(sessions, tenant, model):
    async with sessions() as session:
        return list(await session.scalars(TenantRepository(session, tenant).select(model)))


async def assert_indexed(typesense, tenant, item_id, quantity):
    result = await typesense.search_medicines(tenant, "Phase Four Medicine")
    document = next(hit["document"] for hit in result["hits"] if hit["document"]["id"] == item_id)
    assert document["total_stock"] == quantity
    if quantity:
        assert document["min_sale_rate"] == 15
        assert document["nearest_expiry"] > 0


def test_purchase_draft_inward_return_and_supplier_settlement():
    async def verify():
        async with transactions_api() as (client, headers, tenant, key, redis, sessions, typesense):
            item, supplier, _ = await catalog(client, headers)
            await create_master(client, headers, "custom-fields", {
                "entity_type": "batch", "field_key": "source", "field_label": "Source",
                "field_type": "text", "is_required": True,
            })
            payload = purchase_data(item, supplier, "SUP-001", status="draft", qty=6)
            payload["lines"][0]["batch_custom_fields"] = {"source": "Warehouse"}
            draft = await create_master(client, headers, "purchases", payload)
            draft_url = f"{BASE}/purchases/{draft['id']}"
            assert draft["status"] == "draft"
            assert not await rows(sessions, tenant, ItemBatch)
            assert not await rows(sessions, tenant, StockLedger)
            await redis.set(key, "stale", ex=60)
            completed = checked(await client.patch(draft_url, headers=headers, json={
                "status": "completed", "payments": [payment("bank_transfer", "20.00")],
            }), 200)
            assert completed["warnings"] == []
            assert await redis.get(key) is None
            assert completed["due_amount"] == 40
            batch = completed["lines"][0]["batch_id"]
            assert await stock(sessions, tenant, batch) == 6
            await assert_indexed(typesense, tenant, item["id"], 6)
            ledger_rows = await rows(sessions, tenant, StockLedger)
            assert [(entry.movement_type, entry.qty_change) for entry in ledger_rows] == [("purchase_inward", 6)]
            batches = checked(await client.get(f"{BASE}/inventory/batches", headers=headers), 200)
            assert batches["items"][0]["custom_fields"] == {"source": "Warehouse"}

            duplicate = {**payload, "status": "completed"}
            checked(await client.post(f"{BASE}/purchases", headers=headers, json=duplicate), 409)
            extra = await create_master(client, headers, "purchases", purchase_data(item, supplier, "SUP-002", qty=2))
            assert extra["lines"][0]["batch_id"] == batch
            assert await stock(sessions, tenant, batch) == 8
            await assert_indexed(typesense, tenant, item["id"], 8)

            checked(await client.post(f"{draft_url}/return", headers=headers, json={
                "reason": "Wrong shipment", "lines": [{"line_id": completed["lines"][0]["id"], "qty": 7}],
            }), 400)
            returned = checked(await client.post(f"{draft_url}/return", headers=headers, json={
                "reason": "Wrong shipment", "lines": [{"line_id": completed["lines"][0]["id"], "qty": 2}],
            }), 200)
            assert returned["due_amount"] == 20
            assert await stock(sessions, tenant, batch) == 6

            settlement = await create_master(client, headers, "payments/settle", {
                "party_type": "supplier", "party_id": supplier["id"], **payment("bank_transfer", "25.00"),
            })
            assert settlement["outstanding"] == 15
            assert len(settlement["allocations"]) == 2
            assert [entry["direction"] for entry in settlement["payments"]] == ["outflow", "outflow"]
            ledger_result = checked(await client.get(f"{BASE}/ledger", headers=headers, params={
                "party_type": "supplier", "party_id": supplier["id"], "limit": 1,
            }), 200)
            assert ledger_result["balance"] == ledger_result["items"][0]["running_balance"] == 15
            history = checked(await client.get(f"{BASE}/purchases", headers=headers, params={
                "supplier_id": supplier["id"], "status": "completed", "date_from": date.today().isoformat(),
            }), 200)
            assert history["total"] == 2
            prepaid = await create_master(client, headers, "purchases", {
                **purchase_data(item, supplier, "SUP-003", qty=1, batch_name="LOT C"),
                "lines": [{
                    **purchase_data(item, supplier, "SUP-003", qty=1, batch_name="LOT C")["lines"][0],
                    "batch_custom_fields": {"source": "Warehouse"},
                }],
                "payments": [payment("cash", "10.00")],
            })
            credited = checked(await client.post(f"{BASE}/purchases/{prepaid['id']}/return", headers=headers, json={
                "reason": "Supplier credit", "lines": [{"line_id": prepaid["lines"][0]["id"], "qty": 1}],
            }), 200)
            assert credited["status"] == "returned"
            assert credited["lines"][0]["returned_qty"] == 1
            assert credited["due_amount"] == 0
            ledger_result = checked(await client.get(f"{BASE}/ledger", headers=headers, params={
                "party_type": "supplier", "party_id": supplier["id"],
            }), 200)
            assert ledger_result["balance"] == 5

    asyncio.run(verify())


def test_sale_hold_rollback_returns_inventory_and_kpi():
    async def verify():
        async with transactions_api() as (client, headers, tenant, key, redis, sessions, typesense):
            item, supplier, customer = await catalog(client, headers)
            first = await create_master(client, headers, "purchases", purchase_data(item, supplier, "S-ONE"))
            second = await create_master(client, headers, "purchases", purchase_data(
                item, supplier, "S-TWO", qty=2, batch_name="LOT B", days=120,
            ))
            first_batch = first["lines"][0]["batch_id"]
            other_batch = second["lines"][0]["batch_id"]
            sale_payload = {"lines": [{"batch_id": first_batch, "qty": 2}], "customer_id": customer["id"]}
            await redis.set(key, "stale", ex=60)
            held = await create_master(client, headers, "sales", {**sale_payload, "status": "held"})
            assert await stock(sessions, tenant, first_batch) == 6
            assert await redis.get(key) == b"stale"
            assert checked(await client.get(f"{BASE}/sales/held", headers=headers), 200)["total"] == 1
            assert not await rows(sessions, tenant, Payment)
            snapshots = [len(await rows(sessions, tenant, model)) for model in (Sale, StockLedger, LedgerEntry, Payment)]
            good, bad = sorted([first_batch, other_batch])
            checked(await client.post(f"{BASE}/sales", headers=headers, json={
                **sale_payload, "lines": [{"batch_id": good, "qty": 1}, {"batch_id": bad, "qty": 99}],
            }), 400)
            assert [len(await rows(sessions, tenant, model)) for model in (Sale, StockLedger, LedgerEntry, Payment)] == snapshots
            assert await stock(sessions, tenant, first_batch) == 6
            assert await stock(sessions, tenant, other_batch) == 2

            sale_url = f"{BASE}/sales/{held['id']}"
            sold = checked(await client.post(f"{sale_url}/resume", headers=headers, json={
                "payments": [payment("cash", "10.00"), payment("upi", "5.00"), payment("credit", "15.00")],
            }), 200)
            assert sold["invoice_no"] == "S-000000001"
            assert sold["warnings"] == []
            assert sold["grand_total"] == 30
            assert sold["due_amount"] == 15
            assert sold["lines"][0]["batch_no"] == "LOT A"
            assert sold["customer"]["name"] == customer["name"]
            assert {row["mode"] for row in sold["payments"]} == {"cash", "upi"}
            assert not await redis.exists(key)
            await assert_indexed(typesense, tenant, item["id"], 6)
            assert await stock(sessions, tenant, first_batch) == 4

            return_payload = {"reason": "Customer return", "lines": [{"line_id": sold["lines"][0]["id"], "qty": 1}]}
            partial = checked(await client.post(f"{sale_url}/return", headers=headers, json=return_payload), 200)
            assert partial["status"] == "partially_returned"
            assert partial["due_amount"] == 0
            assert await stock(sessions, tenant, first_batch) == 5
            checked(await client.post(f"{sale_url}/return", headers=headers, json={
                **return_payload, "lines": [{"line_id": sold["lines"][0]["id"], "qty": 2}],
            }), 400)
            checked(await client.post(f"{sale_url}/return", headers=headers, json=return_payload), 400)
            assert await stock(sessions, tenant, first_batch) == 5
            full = checked(await client.post(f"{sale_url}/return", headers=headers, json={
                **return_payload, "payments": [payment("cash", "15.00")],
            }), 200)
            assert full["status"] == "returned"
            assert full["lines"][0]["returned_qty"] == 2
            assert await stock(sessions, tenant, first_batch) == 6
            assert any(row["direction"] == "outflow" for row in full["payments"])
            await assert_indexed(typesense, tenant, item["id"], 8)

            adjusted = await create_master(client, headers, "inventory/adjustments", {
                "batch_id": first_batch, "qty": 1, "movement_type": "damage_writeoff", "reason": "Damaged box",
            })
            assert adjusted["qty_on_hand"] == 5
            low = checked(await client.get(f"{BASE}/inventory/low-stock", headers=headers), 200)
            assert low["items"][0]["total_stock"] == 7
            near = checked(await client.get(f"{BASE}/inventory/near-expiry", headers=headers, params={"days": 90}), 200)
            assert [row["id"] for row in near["items"]] == [first_batch]
            ledger_result = checked(await client.get(f"{BASE}/ledger", headers=headers, params={
                "party_type": "customer", "party_id": customer["id"],
            }), 200)
            assert ledger_result["balance"] == 0

            sold_out = {"lines": [{"batch_id": other_batch, "qty": 2}], "payments": [payment("cash", "30.00")]}
            attempts = await asyncio.gather(*[client.post(f"{BASE}/sales", headers=headers, json=sold_out) for _ in range(2)])
            assert sorted(attempt.status_code for attempt in attempts) == [201, 400]
            successful = next(attempt.json() for attempt in attempts if attempt.status_code == 201)
            assert successful["invoice_no"] == "S-000000002"
            assert await stock(sessions, tenant, other_batch) == 0
            credit_sale = await create_master(client, headers, "sales", {
                "customer_id": customer["id"], "lines": [{"batch_id": first_batch, "qty": 1}],
                "payments": [payment("credit", "15.00")],
            })
            collection = await create_master(client, headers, "payments/settle", {
                "party_type": "customer", "party_id": customer["id"], **payment("card", "15.00"),
            })
            assert collection["outstanding"] == 0
            assert collection["allocations"][0]["document_id"] == credit_sale["id"]
            collected = checked(await client.get(f"{BASE}/sales/{credit_sale['id']}", headers=headers), 200)
            assert collected["paid_amount"] == 15
            assert collected["due_amount"] == 0
            assert collected["payments"][0]["direction"] == "inflow"

    asyncio.run(verify())
