import asyncio
import os
from datetime import date, datetime, timedelta
from io import BytesIO
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from openpyxl import load_workbook

from app.family_reports import dates
from app.models import ItemBatch, Sale
from app.repository import TenantRepository
from test_phase2 import BASE, PASSWORD, api, auth, checked, signup
from test_phase4 import catalog, create_master, purchase_data, transactions_api

ROOT = BASE + "/family"
db = pytest.mark.skipif(
    not (os.getenv("PHARMACY_LIVE_TESTS") or os.getenv("PHARMACY_TRANSACTIONS_TESTS")),
    reason="needs Postgres and Redis",
)


def test_reporting_dates():
    assert dates(date(2024, 2, 17), "month")[1] == date(2024, 2, 29)
    assert dates(date(2025, 1, 1), "week") == (date(2024, 12, 30), date(2025, 1, 5))


@db
def test_business_records():
    async def verify():
        async with transactions_api() as (client, owner, *_):
            businesses = checked(await client.get(ROOT + "/businesses", headers=owner), 200)
            branch = businesses["items"][0]["id"]
            path = ROOT + "/" + branch
            today = businesses["today"]
            customer = checked(
                await client.post(
                    path + "/customers",
                    headers=owner,
                    json={
                        "name": "Rani",
                        "phone": "9000000001",
                        "address": "East",
                        "notes": "Call back",
                        "follow_up": today,
                    },
                ),
                201,
            )
            item, supplier, _ = await catalog(client, owner)
            batch = (await create_master(client, owner, "purchases", purchase_data(item, supplier, "FB1")))[
                "lines"
            ][0]
            lines = [
                {"batch_id": batch["batch_id"], "qty": 2, "discount_amount": 2},
                {"service_name": "Delivery", "unit_cost": "4", "qty": 1, "unit_price": 20, "tax_rate": 10},
            ]
            sale = checked(
                await client.post(
                    path + "/sales",
                    headers=owner,
                    json={
                        "customer_id": customer["id"],
                        "lines": lines,
                        "payments": [{"amount": 15, "mode": "bank_transfer"}],
                    },
                ),
                201,
            )
            assert sale["due_amount"] == 35
            receipt = b"%PDF-1.4\n%%EOF"
            fields = {"category": "rent", "amount": "8.25", "description": "=SUM(A1)", "incurred_on": today}
            checked(
                await client.post(
                    path + "/expenses",
                    data=fields,
                    headers=owner,
                    files={"receipt": ("f.pdf", b"invalid", "application/pdf")},
                ),
                422,
            )
            expense = checked(
                await client.post(
                    path + "/expenses",
                    data=fields,
                    headers=owner,
                    files={"receipt": ("f.pdf", receipt, "application/pdf")},
                ),
                201,
            )
            eid = path + "/expenses/" + expense["id"]
            assert (await client.get(eid + "/receipt", headers=owner)).content == receipt
            for period in ("day", "week", "month", "year"):
                result = checked(await client.get(path + "/report?period=" + period, headers=owner), 200)
                assert result["current"] == dict(
                    invoices=1,
                    sales=50,
                    revenue=48,
                    collected=15,
                    expenses=8.25,
                    cogs=24,
                    gross_profit=24,
                    net_profit=15.75,
                )
                assert result["outstanding"] == 35 and result["follow_ups"] == 1 and result["today"] == 50
                assert result["customer_count"] == 1 and len(result["products"]) == 2
            book = load_workbook(BytesIO((await client.get(path + "/export/xlsx", headers=owner)).content))
            assert book["Expense Register"]["C3"].data_type == "s"
            for suffix in ("/export/pdf", "/sales/" + sale["id"] + "/invoice"):
                assert (await client.get(path + suffix, headers=owner)).content.startswith(b"%PDF")
            checked(
                await client.post(
                    path + "/payments",
                    headers=owner,
                    json={
                        "party_type": "customer",
                        "party_id": customer["id"],
                        "amount": 35,
                        "mode": "upi",
                    },
                ),
                201,
            )
            bills = checked(await client.get(path + "/sales", headers=owner), 200)["items"]
            assert bills[0]["payment_status"] == "paid" and len(bills[0]["payments"]) == 2
            detail = checked(await client.get(BASE + "/sales/" + sale["id"], headers=owner), 200)
            assert all("unit_cost" not in line for line in detail["lines"])
            line = next(line for line in detail["lines"] if not line["batch_id"])
            checked(
                await client.post(
                    BASE + "/sales/" + sale["id"] + "/return",
                    headers=owner,
                    json={
                        "reason": "Cancelled service",
                        "lines": [{"line_id": line["id"], "qty": 1}],
                        "payments": [{"mode": "cash", "amount": 22}],
                    },
                ),
                200,
            )
            updated = checked(await client.get(path + "/report", headers=owner), 200)
            assert updated["current"]["collected"] == 28 and updated["outstanding"] == 0
            assert updated["current"]["net_profit"] == -0.25
            checked(await client.post(eid + "/void", headers=owner, json={"reason": "Duplicate"}), 200)
            assert checked(await client.get(path + "/report", headers=owner), 200)["current"]["net_profit"] == 8
            assert checked(await client.get(path + "/activity", headers=owner), 200)["total"] >= 6
            assert checked(await client.get(path + "/customers?due=true", headers=owner), 200)["total"] == 1

    asyncio.run(verify())


@db
def test_family_boundaries():
    async def verify():
        async with api() as (client, slugs, *_):
            tokens, profile = await signup(client, slugs[0])
            outsider, _ = await signup(client, slugs[1])
            owner = auth(tokens)
            path = ROOT + "/" + profile["active_branch_id"]
            other = ROOT + "/" + (await create_master(client, owner, "branches", {"name": "Second"}))["id"]
            member = checked(
                await client.post(
                    path + "/members",
                    headers=owner,
                    json={
                        "name": "Member",
                        "email": "family@example.com",
                        "password": PASSWORD,
                        "role": "viewer",
                    },
                ),
                201,
            )
            headers = auth(
                checked(
                    await client.post(
                        BASE + "/auth/login",
                        json={
                            "pharmcode": slugs[0],
                            "email": "family@example.com",
                            "password": PASSWORD,
                        },
                    ),
                    200,
                )
            )
            checked(await client.get(BASE + "/auth/me", headers=headers), 200)
            report = checked(await client.get(path + "/report", headers=headers), 200)
            assert set(report["current"]) == {"invoices"} and "outstanding" not in report
            assert "customers" not in report and len(report["businesses"]) == 1
            for url in [
                other + "/report",
                path + "/sales",
                path + "/customers",
                path + "/export/pdf",
                ROOT + "/members",
                BASE + "/customers",
                BASE + "/sales",
            ]:
                checked(await client.get(url, headers=headers), 403)
            checked(await client.get(path + "/report", headers=auth(outsider)), 403)
            grant = "/members/" + member["id"]
            checked(
                await client.put(other + grant, headers=owner, json={"role": "accountant", "financial": True}), 200
            )
            second = checked(await client.get(other + "/report", headers=headers), 200)
            assert "net_profit" in second["current"] and len(second["businesses"]) == 2
            assert "net_profit" not in next(row for row in second["businesses"] if row["name"] == "Main")
            checked(
                await client.post(other + "/customers", headers=headers, json={"name": "Private", "phone": "123"}),
                403,
            )
            checked(await client.put(other + grant, headers=owner, json={"role": "manager"}), 200)
            manager = checked(await client.get(other + "/report", headers=headers), 200)
            assert "revenue" in manager["current"] and "expenses" not in manager["current"]
            checked(await client.get(other + "/export/pdf", headers=headers), 403)
            data = {"category": "other", "description": "Supplies", "amount": "10", "incurred_on": manager["start"]}
            checked(await client.post(other + "/expenses", headers=headers, data=data), 403)
            checked(
                await client.put(other + grant, headers=owner, json={"role": "manager", "financial": True}), 200
            )
            added = checked(await client.post(other + "/expenses", headers=headers, data=data), 201)
            checked(
                await client.post(
                    other + "/expenses/" + added["id"] + "/void", headers=headers, json={"reason": "unauthorized"}
                ),
                403,
            )
            checked(await client.get(path + "/expenses/" + added["id"] + "/receipt", headers=owner), 404)
            checked(await client.delete(other + grant, headers=owner), 204)
            checked(await client.get(other + "/report", headers=headers), 403)
            checked(await client.delete(path + grant, headers=owner), 204)
            checked(await client.get(path + "/report", headers=headers), 401)

    asyncio.run(verify())


@db
def test_payment_date_is_independent_of_revenue_and_cost():
    async def verify():
        async with transactions_api() as (client, owner, tenant, _, _, sessions, _):
            business = checked(await client.get(ROOT + "/businesses", headers=owner), 200)
            today = date.fromisoformat(business["today"])
            path = ROOT + "/" + business["items"][0]["id"]
            item, supplier, customer = await catalog(client, owner)
            batch = (await create_master(client, owner, "purchases", purchase_data(item, supplier, "C1")))["lines"][
                0
            ]
            payload = {"customer_id": customer["id"], "lines": [{"batch_id": batch["batch_id"], "qty": 2}]}
            invoice = await create_master(client, owner, "sales", payload)
            await create_master(client, owner, "sales", {**payload, "status": "held"})
            async with sessions.begin() as session:
                repo = TenantRepository(session, tenant)
                sale = await repo.get(Sale, UUID(invoice["id"]), lock=True)
                sale.completed_at = datetime.combine(
                    today, datetime.min.time(), ZoneInfo("Asia/Kolkata")
                ) - timedelta(seconds=1)
                stock = await repo.get(ItemBatch, UUID(batch["batch_id"]), lock=True)
                stock.purchase_rate = 13
            checked(
                await client.post(
                    path + "/payments",
                    headers=owner,
                    json={
                        "party_type": "customer",
                        "party_id": customer["id"],
                        "amount": 10,
                        "mode": "cash",
                    },
                ),
                201,
            )
            day = checked(await client.get(path + "/report?period=day", headers=owner), 200)
            assert day["current"]["collected"] == 10 and day["current"]["revenue"] == 0
            assert day["outstanding"] == 20 and day["previous"]["revenue"] == 30
            assert day["previous"]["cogs"] == 20 and day["previous"]["net_profit"] == 10
            assert day["previous"]["collected"] == 0 and day["previous"]["invoices"] == 1
            before = checked(
                await client.get(path + "/report?period=day&anchor=" + day["previous_start"], headers=owner), 200
            )
            assert before["current"] == day["previous"]

    asyncio.run(verify())


@pytest.mark.skipif(os.getenv("PHARMACY_FAMILY_BROWSER") != "1", reason="opt-in local Chrome journey")
def test_family_chrome():
    from wa_browser import browser_check

    async def verify():
        async with transactions_api() as (client, headers, _, _, _, sessions, _):
            profile = checked(await client.get(BASE + "/auth/me", headers=headers), 200)
            await browser_check(client, sessions, profile["tenant"]["pharmcode"], "family.cjs")

    asyncio.run(verify())
