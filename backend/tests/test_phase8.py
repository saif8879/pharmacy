import asyncio
import os
from contextlib import AsyncExitStack
from datetime import datetime, timedelta
from io import BytesIO
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
import pytest
from openpyxl import Workbook

from app.models import Item, StockLedger
from app.search import TypesenseClient
from app.settings import Settings
from test_phase2 import BASE, PASSWORD, api, auth, checked, signup, staff_create
from test_phase3 import SearchTransport, definition
from test_phase4 import catalog, create_master, purchase_data, rows, transactions_api

LIVE = os.getenv("PHARMACY_LIVE_TESTS") == "1"
pytestmark = pytest.mark.skipif(
    os.getenv("PHARMACY_OPERATIONAL_TESTS") != "1" and not LIVE,
    reason="requires PostgreSQL and Redis",
)


def business_today():
    return datetime.now(ZoneInfo("Asia/Kolkata")).date()


def test_bulk_import_preview_row_errors_idempotency_and_search():
    async def verify():
        config = Settings()
        transport = None if LIVE else httpx.MockTransport(SearchTransport())
        async with httpx.AsyncClient(
            transport=transport, base_url=config.typesense_url,
            headers={"X-TYPESENSE-API-KEY": config.typesense_api_key.get_secret_value()},
        ) as http:
            typesense = TypesenseClient(http)
            if LIVE:
                await typesense.initialize()
            async with api(typesense) as (client, slugs, _, sessions, _):
                owner, profile = await signup(client, slugs[0])
                headers = auth(owner)
                tenant_id = UUID(profile["tenant"]["id"])
                await create_master(client, headers, "custom-fields", definition(
                    "item", "shelf_code", "text", is_required=True, is_searchable=True,
                ))
                await create_master(client, headers, "custom-fields", definition("batch", "checked", "boolean"))
                template = await client.get(f"{BASE}/imports/items/template", headers=headers)
                assert template.status_code == 200
                assert template.headers["content-type"].startswith("text/csv")
                assert template.text.strip().endswith("cf_shelf_code,batch_cf_checked")

                expiry = (business_today() + timedelta(days=60)).isoformat()
                csv = (
                    "item_code,brand_name,barcode,cf_shelf_code,batch_no,expiry_date,qty,mrp,purchase_rate,sale_rate,batch_cf_checked\n"
                    f"A1,Import Test Medicine,0123456789234,pineapple,B-1,{expiry},12,100,80,95,yes\n"
                    f"BAD,Malformed,,bad,B-2,{expiry},-2,30,10,20,yes\n"
                    "MISSING,Missing Custom Field,,,,,,,,,\n"
                    "A2,Second Medicine,,blueberry,,,,,,,\n"
                )
                endpoint = f"{BASE}/imports/items"
                files = {"file": ("medicines.csv", csv, "text/csv")}
                preview = checked(await client.post(endpoint, params={"preview": True}, files=files, headers=headers), 200)
                assert preview["valid_rows"] == preview["invalid_rows"] == 2
                assert not await rows(sessions, tenant_id, Item)
                assert not await rows(sessions, tenant_id, StockLedger)
                assert not (await typesense.search_medicines(tenant_id, "pineapple", custom_keys=["shelf_code"]))["hits"]

                result = checked(await client.post(endpoint, files=files, headers=headers), 200)
                assert result["valid_rows"] == 2 and not result["warnings"]
                assert [row["status"] for row in result["rows"]] == ["created", "error", "error", "created"]
                assert result["rows"][1]["errors"][0]["field"] == "qty"
                assert result["rows"][2]["errors"][0]["field"] == "shelf_code"
                repeat = checked(await client.post(endpoint, files=files, headers=headers), 200)
                assert repeat["rows"][0]["batch_status"] == "existing"
                movements = await rows(sessions, tenant_id, StockLedger)
                assert [(entry.reference_type, entry.qty_change, entry.qty_after) for entry in movements] == [
                    ("import", 12, 12),
                ]
                found = await typesense.search_medicines(tenant_id, "pineapple", custom_keys=["shelf_code"])
                doc = found["hits"][0]["document"]
                assert doc["total_stock"] == 12 and doc["cf_shelf_code"] == "pineapple"
                assert doc["barcode"] == "0123456789234"
                labels = checked(await client.get(f"{BASE}/inventory/barcode-labels", headers=headers,
                                                  params={"item_id": doc["id"]}), 200)
                assert labels["items"][0]["batch_no"] == "B-1"
                assert labels["items"][0]["barcode"] == doc["barcode"]

                workbook = Workbook()
                workbook.active.append(["item_code", "brand_name", "cf_shelf_code"])
                workbook.active.append(["A1", "Renamed Medicine", "pineapple"])
                binary = BytesIO()
                workbook.save(binary)
                workbook.close()
                xlsx = checked(await client.post(endpoint, headers=headers, files={
                    "file": ("medicines.xlsx", binary.getvalue()),
                }), 200)
                assert xlsx["rows"][0]["status"] == "updated"
                updated = await typesense.search_medicines(tenant_id, "Renamed")
                assert updated["hits"][0]["document"]["id"] == doc["id"]
                assert updated["hits"][0]["document"]["total_stock"] == 12

                outsider, _ = await signup(client, slugs[1])
                assert (await client.get(f"{BASE}/inventory/barcode-labels", headers=auth(outsider),
                                         params={"item_id": doc["id"]})).status_code == 404
                branch = profile["active_branch_id"]
                checked(await staff_create(client, owner, branch), 201)
                cashier = checked(await client.post(f"{BASE}/auth/login", json={
                    "pharmcode": slugs[0], "email": "staff@example.com", "password": PASSWORD,
                }), 200)
                checked(await client.post(endpoint, files=files, headers=auth(cashier)), 403)

    asyncio.run(verify())


def test_reorder_velocity_supplier_and_branch_scope():
    async def verify():
        async with transactions_api() as (client, headers, _, _, _, _, _):
            item, supplier, _ = await catalog(client, headers)
            other = await create_master(client, headers, "suppliers", {"name": "Latest Supplier"})
            item = checked(await client.patch(f"{BASE}/items/{item['id']}", headers=headers, json={
                "reorder_level": 3, "item_code": "ORDER-A",
            }), 200)
            payload = purchase_data(item, supplier, "OPEN-01", qty=55, days=200)
            payload["invoice_date"] = (business_today() - timedelta(days=3)).isoformat()
            purchase = await create_master(client, headers, "purchases", payload)
            recent = purchase_data(item, other, "OPEN-02", qty=2, days=150, batch_name="NEW-02")
            recent["invoice_date"] = business_today().isoformat()
            recent["lines"][0]["cost_rate"] = "13.75"
            last = await create_master(client, headers, "purchases", recent)
            checked(await client.get(f"{BASE}/purchases/{last['id']}/barcode-labels", headers=headers), 200)
            sale = {
                "status": "completed",
                "lines": [{"batch_id": purchase["lines"][0]["batch_id"], "qty": 50}],
                "payments": [{"mode": "cash", "amount": "750"}],
            }
            await create_master(client, headers, "sales", sale)
            endpoint = f"{BASE}/inventory/reorder-suggestions"
            suggestions = checked(await client.get(endpoint, headers=headers), 200)
            suggestion, = suggestions["items"]
            assert suggestion["current_stock"] == 7
            assert suggestion["reorder_level"] == 3
            assert suggestion["sold_last_30_days"] == 50
            assert suggestion["average_daily_sales"] == 1.67
            assert suggestion["days_of_stock_remaining"] == 4.2
            assert suggestion["recommended_qty"] == 17
            assert suggestion["last_supplier_id"] == other["id"]
            assert float(suggestion["last_cost_rate"]) == 13.75
            branch = await create_master(client, headers, "branches", {"name": "Station"})
            elsewhere = checked(await client.get(endpoint, headers=headers, params={"branch_id": branch["id"]}), 200)
            suggestion, = elsewhere["items"]
            assert suggestion["current_stock"] == suggestion["average_daily_sales"] == 0
            assert suggestion["days_of_stock_remaining"] is None
            assert suggestion["recommended_qty"] == 4
            assert suggestion["last_supplier_id"] is None

    asyncio.run(verify())


def test_notification_generation_idempotent_read_scope_and_resolution():
    async def verify():
        config = Settings()
        async with AsyncExitStack() as stack:
            http = await stack.enter_async_context(httpx.AsyncClient(
                transport=None if LIVE else httpx.MockTransport(SearchTransport()),
                base_url=config.typesense_url,
                headers={"X-TYPESENSE-API-KEY": config.typesense_api_key.get_secret_value()},
            ))
            typesense = TypesenseClient(http)
            if LIVE:
                await typesense.initialize()
            client, slugs, redis, _, _ = await stack.enter_async_context(api(typesense))
            owner, profile = await signup(client, slugs[0])
            outsider, _ = await signup(client, slugs[1])
            headers = auth(owner)
            item, supplier, _ = await catalog(client, headers)
            checked(await client.patch(f"{BASE}/suppliers/{supplier['id']}", headers=headers, json={
                "payment_terms": "Net 15",
            }), 200)
            for days in (20, 50, 80):
                payload = purchase_data(item, supplier, f"DUE-{days}", qty=1, days=days, batch_name=f"BATCH-{days}")
                payload["invoice_date"] = (business_today() - timedelta(days=20 if days == 20 else 5)).isoformat()
                payload["lines"][0]["expiry_date"] = (business_today() + timedelta(days=days)).isoformat()
                await create_master(client, headers, "purchases", payload)
            url = f"{BASE}/notifications"
            feed = checked(await client.get(url, headers=headers), 200)
            assert feed["total"] == feed["unread_count"] == 5
            assert sorted(row["kind"] for row in feed["items"]) == ["low_stock"] + ["near_expiry"] * 3 + ["overdue_payable"]
            assert {row["title"].split(" · ")[0] for row in feed["items"] if row["kind"] == "near_expiry"} == {
                "Expiry within 30 days", "Expiry within 60 days", "Expiry within 90 days",
            }
            assert await redis.exists(f"notifications:check:{profile['tenant']['id']}:{profile['active_branch_id']}")
            low = next(row for row in feed["items"] if row["kind"] == "low_stock")
            assert low["href"] == f"/inventory?view=low&id={item['id']}"
            read_url = f"{url}/{low['id']}/read"
            checked(await client.patch(read_url, headers=auth(outsider)), 404)
            assert checked(await client.patch(read_url, headers=headers), 200)["read"]
            checked(await client.post(f"{url}/check", headers=headers), 204)
            again = checked(await client.get(url, headers=headers), 200)
            assert again["total"] == 5 and again["unread_count"] == 4
            assert {row["id"] for row in again["items"]} == {row["id"] for row in feed["items"]}
            assert checked(await client.get(url, headers=auth(outsider)), 200)["total"] == 0

            checked(await staff_create(client, owner, profile["active_branch_id"]), 201)
            cashier = checked(await client.post(f"{BASE}/auth/login", json={
                "pharmcode": slugs[0], "email": "staff@example.com", "password": PASSWORD,
            }), 200)
            limited = checked(await client.get(url, headers=auth(cashier)), 200)
            assert limited["total"] == limited["unread_count"] == 4
            payable = next(row for row in feed["items"] if row["kind"] == "overdue_payable")
            checked(await client.patch(f"{url}/{payable['id']}/read", headers=auth(cashier)), 404)

            await create_master(client, headers, "purchases", purchase_data(item, supplier, "RESTOCK", qty=15,
                                days=180, batch_name="RESTOCK"))
            checked(await client.post(f"{url}/check", headers=headers), 204)
            resolved = checked(await client.get(url, headers=headers), 200)
            assert resolved["total"] == 4
            assert low["id"] not in {row["id"] for row in resolved["items"]}

    asyncio.run(verify())
