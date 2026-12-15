import asyncio
import os
from uuid import UUID

import pytest

from app.models import AuditLog, CustomerCare, LedgerEntry, Payment, Sale, SaleItem, StockLedger
from app.wa_models import Link, Message
from test_phase2 import BASE, PASSWORD, api, auth, checked, signup, staff_create
from test_phase4 import catalog, create_master, payment, purchase_data, rows, transactions_api

pytestmark = pytest.mark.skipif(
    os.getenv("PHARMACY_LIVE_TESTS") != "1" and os.getenv("PHARMACY_TRANSACTIONS_TESTS") != "1",
    reason="requires PostgreSQL and Redis",
)


def family(customer):
    return f"{BASE}/customers/{customer['id']}/family"


def confirm(preview, acknowledge=True):
    return {"destination_id": (preview["destination"] or {}).get("id"),
            "review_token": preview["review_token"], "acknowledge_warnings": acknowledge}


async def snapshot(sessions, tenant):
    return {model.__name__: {r.id: {column.name: getattr(r, column.name) for column in model.__table__.c}
                             for r in await rows(sessions, tenant, model)}
            for model in (Sale, SaleItem, LedgerEntry, Payment, StockLedger, CustomerCare, Message, Link)}


def test_customer_link_move_unlink_preserves_history_and_net_totals():
    async def verify():
        async with transactions_api() as (client, headers, tenant, _, _, sessions, _):
            async def get(path, **params):
                return checked(await client.get(path, headers=headers, params=params), 200)

            item, supplier, source = await catalog(client, headers)
            url = family(source)
            account = f"{BASE}/customers/{source['id']}"
            checked(await client.put(account + "/care", headers=headers, json={
                "conditions": "Hypertension", "version": 0, "medical_consent": False, "credit_consent": True,
            }), 200)
            target = await create_master(client, headers, "customers", {
                "name": "Asha", "family_name": "Mehta household", "phone": "+91 98765-43210",
            })
            second = await create_master(client, headers, "customers", {"name": "Nisha", "phone": "5550120"})
            dep = await create_master(client, headers, f"customers/{target['id']}/family-members",
                                      {"name": source["name"], "phone": source["phone"]})
            child = await create_master(client, headers, f"customers/{source['id']}/family-members",
                                        {"name": "Child"})
            for q in ("Mehta", "Asha", "9876543210", target["id"]):
                result = await get(BASE + "/customer-families", q=q, exclude=source["id"])
                assert result["total"] == 1
                assert result["items"][0]["members"][0]["dependents"][0]["id"] == dep["id"]

            purchase = await create_master(client, headers, "purchases", purchase_data(item, supplier, "IN"))
            batch = purchase["lines"][0]["batch_id"]
            line = {"batch_id": batch, "qty": 1}
            tender = {**payment("upi", 5), "external_ref": "UTR123"}
            await create_master(client, headers, "sales", {
                "customer_id": target["id"], "family_member_id": dep["id"], "lines": [line], "payments": [tender],
            })
            sale = await create_master(client, headers, "sales", {
                "customer_id": source["id"], "lines": [{**line, "qty": 2}], "payments": [tender, payment("cash", 15)],
            })
            checked(await client.post(f"{BASE}/sales/{sale['id']}/return", headers=headers, json={
                "lines": [{"line_id": sale["lines"][0]["id"], "qty": 1}], "reason": "Return",
                "payments": [payment("cash", 5)],
            }), 200)
            await create_master(client, headers, "sales", {
                "customer_id": source["id"], "family_member_id": child["id"], "lines": [line],
            })
            await create_master(client, headers, "sales", {
                "customer_id": source["id"], "lines": [line], "status": "held",
            })
            stale = await get(url + "/review", destination_id=target["id"])
            await create_master(client, headers, "payments/settle", {
                "party_type": "customer", "party_id": source["id"], **payment("cash", 3),
            })
            checked(await client.put(url, headers=headers, json=confirm(stale)), 409)
            before = await snapshot(sessions, tenant)
            preview = await get(url + "/review", destination_id=target["id"])
            assert len(preview["warnings"]) == 3
            assert preview["customer"]["totals"] == {"invoices": 2, "purchases": 30, "paid": 18, "outstanding": 12}
            checked(await client.put(url, headers=headers, json=confirm(preview, False)), 409)
            results = await asyncio.gather(*[client.put(url, headers=headers, json=confirm(preview)) for _ in range(2)])
            assert sorted(r.status_code for r in results) == [200, 409]
            group = await get(url)
            assert group == await get(family(target))
            assert group["totals"] == {"invoices": 3, "purchases": 45, "paid": 23, "outstanding": 22}
            assert group["members"][1]["dependents"][0]["totals"]["outstanding"] == 12
            assert (await get(account + "/account"))["outstanding"] == 12
            assert (await get(account + "/activity"))["total"] == 2
            history = await get(account + "/activity", scope="family")
            assert history["total"] == 3 and len({s["id"] for s in history["items"]}) == 3
            assert (await get(account + "/activity", scope="family", patient_id=dep["id"]))["total"] == 1
            report = await get(BASE + "/reports/family-sales")
            assert len(report["items"]) == 1
            assert report["items"][0]["total_purchases"] == 45 and report["items"][0]["due_amount"] == 22
            assert "Mehta household" in (await client.get(BASE + "/reports/family-sales?format=csv", headers=headers)).text

            for start, end in [(target, second), (target, source), (source, source), (second, source)]:
                checked(await client.get(family(start) + "/review", headers=headers,
                                         params={"destination_id": end["id"]}), 409)
            move = await get(url + "/review", destination_id=second["id"])
            assert move["previous"]["id"] == target["id"]
            checked(await client.put(url, headers=headers, json=confirm(move)), 200)
            assert (await get(family(target)))["totals"]["purchases"] == 15
            assert (await get(family(second)))["totals"]["purchases"] == 30
            unlink = await get(url + "/review")
            checked(await client.put(url, headers=headers, json=confirm(unlink)), 200)
            checked(await client.put(url, headers=headers, json=confirm(preview)), 409)
            assert (await get(family(second)))["totals"]["invoices"] == 0
            assert (await get(url))["id"] == source["id"]
            assert await snapshot(sessions, tenant) == before
            logs = {log.action: log for log in await rows(sessions, tenant, AuditLog)
                    if log.action.startswith("customer.family_")}
            assert set(logs) == {"customer.family_link", "customer.family_move", "customer.family_unlink"}
            assert logs["customer.family_move"].old_values["family_primary_id"] == target["id"]
            assert logs["customer.family_move"].new_values["family_primary_id"] == second["id"]
            assert all(log.user_id and log.created_at and log.entity_id == UUID(source["id"]) for log in logs.values())

    asyncio.run(verify())


def test_family_balances_follow_post_link_sales_settlements_and_returns_across_branches():
    async def verify():
        async with transactions_api() as (client, main, _, _, _, _, _):
            item, supplier, source = await catalog(client, main)
            target = await create_master(client, main, "customers", {"name": "Rina", "phone": "5550111"})
            east = await create_master(client, main, "branches", {"name": "East", "code": "EAST"})
            remote = {**main, "X-Branch-ID": east["id"]}
            preview = checked(await client.get(family(source) + "/review", headers=main,
                                               params={"destination_id": target["id"]}), 200)
            assert preview["warnings"] == []
            checked(await client.put(family(source), headers=main, json=confirm(preview, False)), 200)
            for headers, customer, invoice in ((main, target, "MAIN"), (remote, source, "EAST")):
                purchase = await create_master(client, headers, "purchases", purchase_data(item, supplier, invoice))
                sale = await create_master(client, headers, "sales", {
                    "customer_id": customer["id"], "lines": [{"batch_id": purchase["lines"][0]["batch_id"], "qty": 1}],
                })
            await create_master(client, remote, "payments/settle", {
                "party_type": "customer", "party_id": source["id"], **payment("upi", 10),
            })
            report = BASE + "/reports/family-sales"
            local = checked(await client.get(report, headers=main, params={"branch_id": east["id"]}), 200)
            assert local["items"][0]["primary_customer_id"] == target["id"]
            assert local["items"][0]["due_amount"] == 5
            summary = checked(await client.get(family(target), headers=main), 200)
            assert summary["totals"] == {"invoices": 2, "paid": 10, "outstanding": 20, "purchases": 30}
            checked(await client.post(f"{BASE}/sales/{sale['id']}/return", headers=remote, json={
                "reason": "Return", "payments": [payment("upi", 10)],
                "lines": [{"line_id": sale["lines"][0]["id"], "qty": 1}],
            }), 200)
            summary = checked(await client.get(family(source), headers=remote), 200)
            assert summary["totals"] == {"invoices": 2, "paid": 0, "outstanding": 15, "purchases": 15}
            assert checked(await client.get(report, headers=main), 200)["items"][0]["total_purchases"] == 15
            result = checked(await client.get(BASE + "/customer-families", params={"q": source["id"]}, headers=main), 200)
            assert result["items"][0]["id"] == target["id"]

    asyncio.run(verify())


def test_customer_families_tenant_boundaries_and_roles():
    async def verify():
        async with api() as (client, slugs, *_):
            owner, profile = await signup(client, slugs[0])
            outsider, _ = await signup(client, slugs[1])
            a = await create_master(client, auth(owner), "customers", {"name": "Alice", "phone": "111"})
            b = await create_master(client, auth(outsider), "customers", {"name": "Bob", "phone": "111"})
            url = family(a)
            data = {"destination_id": b["id"], "review_token": "0" * 64}
            checked(await client.put(url, headers=auth(owner), json=data), 404)
            checked(await client.get(url, headers=auth(outsider)), 404)
            found = checked(await client.get(BASE + "/customer-families?q=Bob", headers=auth(owner)), 200)
            assert found["total"] == 0
            staff = checked(await staff_create(client, owner, profile["active_branch_id"]), 201)
            cashier = auth(checked(await client.post(BASE + "/auth/login", json={
                "pharmcode": slugs[0], "email": staff["email"], "password": PASSWORD,
            }), 200))
            checked(await client.get(BASE + "/customer-families", headers=cashier), 403)
            checked(await client.get(url + "/review", headers=cashier), 403)
            checked(await client.put(url, headers=cashier, json=data), 403)
            checked(await client.patch(f"{BASE}/customers/{a['id']}", headers=cashier,
                                       json={"family_primary_id": b["id"]}), 422)
            checked(await client.get(BASE + "/reports/family-sales", headers=cashier), 403)

    asyncio.run(verify())
