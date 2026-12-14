import asyncio
import csv
import io
import json
import os
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.models import Sale
from app.repository import TenantRepository
from app.search import TypesenseClient
from app.settings import Settings
from test_phase2 import BASE, PASSWORD, api, auth, checked, signup, staff_create
from test_phase3 import SearchTransport
from test_phase4 import catalog, create_master, payment, purchase_data, stock, transactions_api
from test_platform_admin import ROOT, platform_session

LIVE = os.getenv("PHARMACY_LIVE_TESTS") == "1"
pytestmark = pytest.mark.skipif(
    os.getenv("PHARMACY_REPORTS_TESTS") != "1" and not LIVE, reason="requires PostgreSQL and Redis",
)


def csv_rows(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["content-disposition"].startswith("attachment;")
    return list(csv.DictReader(io.StringIO(response.text)))


def test_dashboard_reports_csv_and_tally():
    async def verify():
        async with transactions_api() as (client, headers, tenant, key, redis, sessions, _):
            today = datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
            item, supplier, customer = await catalog(client, headers)
            checked(await client.patch(f"{BASE}/items/{item['id']}", headers=headers, json={"gst_rate": 10}), 200)
            invoice = purchase_data(item, supplier, "REPORTS-001")
            invoice["invoice_date"] = today
            purchase = await create_master(client, headers, "purchases", {
                **invoice, "payments": [payment("bank_transfer", "20.00")],
            })
            batch_id = purchase["lines"][0]["batch_id"]
            dashboard_uri = f"{BASE}/dashboard/summary"
            start = checked(await client.get(dashboard_uri, headers=headers), 200)
            assert start["today"]["sales_total"] == 0
            assert start["supplier_dues"] == 46
            assert start["near_expiry_count"] == 1
            assert 50 <= await redis.ttl(key) <= 60
            assert json.loads(await redis.get(key)) == start
            checked(await client.get(dashboard_uri, headers=headers), 200)

            held = await create_master(client, headers, "sales", {
                "status": "held",
                "customer_id": customer["id"],
                "lines": [{"batch_id": batch_id, "qty": 2, "discount_amount": 1}],
            })
            async with sessions() as session, session.begin():
                old = await TenantRepository(session, tenant).get(Sale, UUID(held["id"]))
                old.created_at -= timedelta(days=1)
            sale = checked(await client.post(f"{BASE}/sales/{held['id']}/resume", headers=headers, json={
                "payments": [payment("cash", "10.00"), payment("card", "5.00"), payment("credit", "16.90")],
            }), 200)
            assert sale["grand_total"] == 31.9
            assert not await redis.exists(key)
            dashboard = checked(await client.get(dashboard_uri, headers=headers), 200)
            assert dashboard["today"]["sales_total"] == 31.9
            assert dashboard["today"]["invoice_count"] == 1
            assert dashboard["today"]["collections"]["cash"]["inflows"] == 10
            assert dashboard["today"]["collections"]["bank_transfer"]["outflows"] == 20
            assert dashboard["low_stock_count"] == 1
            assert [len(dashboard[key]) for key in ("sales_trend_7d", "sales_trend_30d")] == [7, 30]
            assert dashboard["top_items"][0]["qty_sold"] == 2
            assert dashboard["top_items"][0]["net_revenue"] == 29
            assert {row["type"] for row in dashboard["recent_activity"]} >= {"sale", "purchase"}
            assert dashboard["alerts"]["near_expiry"][0]["batch_id"] == batch_id

            period = {"from_date": today, "to_date": today}
            expected = {
                "daily-sales": ("grand_total", 31.9, period),
                "item-sales": ("net_revenue", 29, period),
                "purchases": ("grand_total", 66, period),
                "low-stock": ("current_stock", 4, period),
                "near-expiry": ("stock_value_at_risk", 40, {}),
                "supplier-outstanding": ("net_payable", 46, period),
                "daily-collections": ("net", 10, period),
                "margin-summary": ("gross_profit", 9, period),
            }
            for report, (field, value, dates) in expected.items():
                url = f"{BASE}/reports/{report}"
                data = checked(await client.get(url, headers=headers, params=dates), 200)
                assert any(row[field] == value for row in data["items"]), report
                if report == "daily-collections":
                    assert data["cash_book"] == {"inflows": 15, "outflows": 20, "net": -5}
                exported = csv_rows(await client.get(url, headers=headers, params={**dates, "format": "csv"}))
                assert any(Decimal(row[field]) == Decimal(str(value)) for row in exported), report

            export = f"{BASE}/exports/tally"
            tally = csv_rows(await client.get(export, headers=headers, params=period))
            assert {row["row_type"] for row in tally} == {"voucher", "gst_total", "party_ledger"}
            assert {Decimal(row["gst_total"]) for row in tally if row["row_type"] == "gst_total"} == {
                Decimal("2.90"), Decimal("6"),
            }
            xml = await client.get(export, headers=headers, params={**period, "format": "xml"})
            assert xml.status_code == 200 and xml.headers["content-type"].startswith("application/xml")
            vouchers = ElementTree.fromstring(xml.content).findall(".//VOUCHER")
            assert {voucher.findtext("VOUCHERTYPENAME") for voucher in vouchers} == {"Sales", "Purchase"}
            for voucher in vouchers:
                assert sum(Decimal(entry.text) for entry in voucher.findall(".//AMOUNT")) == 0

            branch = purchase["branch_id"]
            staff = checked(await staff_create(client, {"access_token": headers["Authorization"].split()[1]}, branch), 201)
            cashier = checked(await client.post(f"{BASE}/auth/login", json={
                "pharmcode": checked(await client.get(f"{BASE}/auth/me", headers=headers), 200)["tenant"]["pharmcode"],
                "email": staff["email"], "password": PASSWORD,
            }), 200)
            checked(await client.get(export, headers=auth(cashier), params=period), 403)
            checked(await client.get(f"{BASE}/reports/daily-sales", headers=auth(cashier), params=period), 403)
            assert await redis.exists(key)
            await create_master(client, headers, "purchases", {**invoice, "invoice_no": "REPORTS-002"})
            assert not await redis.exists(key)

    asyncio.run(verify())


def test_whatsapp_tenant_isolation_audit_and_held_draft():
    async def verify():
        settings = Settings()
        transport = None if LIVE else httpx.MockTransport(SearchTransport())
        async with httpx.AsyncClient(
            transport=transport, base_url=settings.typesense_url,
            headers={"X-TYPESENSE-API-KEY": settings.typesense_api_key.get_secret_value()},
        ) as http:
            typesense = TypesenseClient(http)
            if LIVE:
                await typesense.initialize()
            async with api(typesense) as (client, slugs, _, sessions, _), platform_session(client, sessions) as platform:
                a, profile = await signup(client, slugs[0])
                b, other = await signup(client, slugs[1])
                for current in (profile, other):
                    checked(await client.patch(
                        f"{ROOT}/tenants/{current['tenant']['id']}/features",
                        headers=platform, json={"whatsapp_enabled": True},
                    ), 200)
                a, b = auth(a), auth(b)
                tenant_id = UUID(profile["tenant"]["id"])
                whatsapp = f"{BASE}/integrations/whatsapp"
                phone = "+919999012345"
                created = checked(await client.post(f"{whatsapp}/patient", headers=a, json={
                    "name": "Tenant A Patient", "phone": phone, "whatsapp_opt_in": True, "family_members": [{"name": "A Child", "relation": "child"}],
                }), 201)
                assert created["patient"]["whatsapp_opt_in"] is True
                member_id = created["family_members"][0]["id"]
                checked(await client.get(f"{whatsapp}/patient-lookup", headers=b, params={"phone": phone}), 404)
                checked(await client.post(f"{whatsapp}/patient", headers=b, json={
                    "name": "Tenant B Patient", "phone": phone, "whatsapp_opt_in": True, "family_members": [{"name": "B Child"}],
                }), 201)
                changed = checked(await client.post(f"{whatsapp}/patient", headers=a, json={
                    "name": "Tenant A Updated", "phone": phone,
                    "family_members": [{"id": member_id, "name": "Updated Child"}],
                }), 200)
                assert changed["family_members"][0]["relation"] == "child"
                lookup = checked(await client.get(f"{whatsapp}/patient-lookup", headers=a, params={"phone": phone}), 200)
                assert lookup["patient"]["name"] == "Tenant A Updated"
                assert not lookup["recent_orders"]
                outsider = checked(await client.get(f"{whatsapp}/patient-lookup", headers=b,
                                    params={"phone": phone}), 200)
                assert [member["name"] for member in outsider["family_members"]] == ["B Child"]

                item, supplier, _ = await catalog(client, a)
                other = await create_master(client, b, "items", {"brand_name": item["brand_name"]})
                purchase = await create_master(client, a, "purchases", purchase_data(item, supplier, "WA-001"))
                batch_id = purchase["lines"][0]["batch_id"]
                availability = checked(await client.get(f"{BASE}/counter/medicine-availability", headers=a, params={
                    "q": item["brand_name"],
                }), 200)
                assert [row["id"] for row in availability["items"]] == [item["id"]]
                assert availability["items"][0]["total_stock"] == 6
                foreign = checked(await client.get(f"{BASE}/counter/medicine-availability", headers=b, params={
                    "q": item["brand_name"],
                }), 200)
                assert [row["id"] for row in foreign["items"]] == [other["id"]]

                draft_payload = {
                    "customer_id": created["patient"]["id"], "family_member_id": member_id,
                    "lines": [{"batch_id": batch_id, "qty": 2}],
                }
                checked(await client.post(f"{BASE}/counter/sale-draft", headers=b, json=draft_payload), 404)
                draft = checked(await client.post(f"{BASE}/counter/sale-draft", headers=a, json=draft_payload), 201)
                assert draft["status"] == "held"
                assert await stock(sessions, tenant_id, batch_id) == 6
                checked(await client.post(f"{BASE}/sales/{draft['id']}/resume", headers=a, json={
                    "payments": [payment("cash", "30.00")],
                }), 200)
                lookup = checked(await client.get(f"{whatsapp}/patient-lookup", headers=a, params={"phone": phone}), 200)
                assert [order["id"] for order in lookup["recent_orders"]] == [draft["id"]]
                audit = checked(await client.get(f"{BASE}/audit-logs", headers=a), 200)["items"]
                assert any(e["action"] == "sale.held" and e["actor_type"] == "user" for e in audit)
                activities = {
                    entry["action"] for entry in audit if entry["actor_type"] == "whatsapp_agent"
                }
                assert activities >= {
                    "whatsapp.patient_create", "whatsapp.patient_update", "whatsapp.patient_lookup",
                    "whatsapp.medicine_availability",
                }

    asyncio.run(verify())
