import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from app.models import Sale
from app.repository import TenantRepository
from test_phase2 import BASE, checked
from test_phase4 import catalog, create_master, payment, purchase_data, rows, transactions_api

pytestmark = pytest.mark.skipif(
    os.getenv("PHARMACY_LIVE_TESTS") != "1" and os.getenv("PHARMACY_TRANSACTIONS_TESTS") != "1",
    reason="requires PostgreSQL and Redis",
)
POLICY = BASE + "/settings/credit"


def test_cross_branch_limits_age_settlements_and_concurrent_checkout():
    async def verify():
        async with transactions_api() as (client, main, tenant, _, _, sessions, _):
            item, supplier, customer = await catalog(client, main)
            account = f"{BASE}/customers/{customer['id']}"
            other = await create_master(client, main, "branches", {"name": "East", "code": "EAST"})
            east = {**main, "X-Branch-ID": other["id"]}
            checked(await client.patch(account, headers=main, json={"phone": "+91 98765-43210"}), 200)
            match = checked(await client.get(BASE + "/customers?q=9876543210", headers=east), 200)
            assert match["total"] == 1 and match["items"][0]["id"] == customer["id"]
            checked(await client.post(BASE + "/customers", headers=east,
                                      json={"name": "Duplicate", "phone": "9876543210"}), 409)
            checked(await client.put(POLICY, headers=main, json={"credit_limit": "20", "max_days": 5}), 200)
            payloads = []
            for index, headers in enumerate([main, east]):
                purchase = await create_master(client, headers, "purchases", purchase_data(item, supplier, str(index)))
                payloads.append({"customer_id": customer["id"], "lines": [
                    {"batch_id": purchase["lines"][0]["batch_id"], "qty": 1},
                ]})
            held = await create_master(client, east, "sales", {**payloads[1], "status": "held"})
            assert checked(await client.get(account + "/account", headers=main), 200)["outstanding"] == 0
            responses = await asyncio.gather(*[
                client.post(BASE + "/sales", headers=headers, json=body)
                for headers, body in zip([main, east], payloads, strict=True)
            ])
            assert sorted(r.status_code for r in responses) == [201, 409]
            index = 0 if responses[0].status_code == 201 else 1
            sold = responses[index].json()
            local, remote = (main, east) if index == 0 else (east, main)
            summary = checked(await client.get(account + "/account", headers=remote), 200)
            assert summary["outstanding"] == 15 and summary["branch_due"] == 0
            resume = f"{BASE}/sales/{held['id']}/resume"
            checked(await client.post(resume, headers=east, json={}), 409)
            async with sessions() as session:
                row = await TenantRepository(session, tenant).get(Sale, UUID(sold["id"]), lock=True)
                row.completed_at = datetime.now(UTC) - timedelta(days=5)
                await session.commit()
            checked(await client.put(POLICY, headers=main, json={"credit_limit": 30, "max_days": 5}), 200)
            rejected = checked(await client.post(resume, headers=east, json={}), 409)
            assert "5 days" in rejected["detail"]
            checked(await client.post(resume, headers=east, json={"payments": [payment("upi", 15)]}), 200)
            await create_master(client, local, "payments/settle", {
                "party_id": customer["id"], "party_type": "customer", **payment("cash", 15),
            })
            assert checked(await client.get(account + "/account", headers=remote), 200)["outstanding"] == 0
            history = checked(await client.get(account + "/activity", headers=remote), 200)
            assert history["total"] == 2 and all(r["payments"] and r["items"] for r in history["items"])
            credit = await create_master(client, remote, "sales", payloads[1-index])
            checked(await client.post(f"{BASE}/sales/{credit['id']}/return", headers=remote, json={
                "reason": "Return", "lines": [{"line_id": credit["lines"][0]["id"], "qty": 1}],
            }), 200)
            assert checked(await client.get(account + "/account", headers=local), 200)["outstanding"] == 0
    asyncio.run(verify())



def test_medical_data_stays_in_app_and_care_is_restricted():
    async def verify():
        async with transactions_api() as (client, headers, tenant, _, _, sessions, _):
            item, supplier, customer = await catalog(client, headers)
            url = f"{BASE}/customers/{customer['id']}"
            data = {"version": 0, "conditions": "Diabetes", "medical_consent": True, "credit_consent": True}
            checked(await client.put(url + "/care", headers=headers, json=data), 200)
            checked(await client.put(url + "/care", headers=headers, json=data), 409)
            assert "Diabetes" not in (await client.get(url, headers=headers)).text
            purchase = await create_master(client, headers, "purchases", purchase_data(item, supplier, "MED"))
            await create_master(client, headers, "sales", {"customer_id": customer["id"], "lines": [
                {"batch_id": purchase["lines"][0]["batch_id"], "qty": 1},
            ]})
            from app.models import Notification
            from app.wa_models import Message
            assert not await rows(sessions, tenant, Message)
            assert any(n.kind == "wa_review" and "Diabetes" not in n.detail for n in await rows(sessions, tenant, Notification))
    asyncio.run(verify())
