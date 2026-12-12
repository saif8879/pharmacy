import asyncio
import os
from collections import Counter
from time import perf_counter
from uuid import UUID

import pytest

from app.models import Sale, SaleItem, StockLedger
from test_phase2 import BASE
from test_phase4 import catalog, create_master, purchase_data, rows, stock, transactions_api

pytestmark = pytest.mark.skipif(
    os.getenv("PHARMACY_LIVE_TESTS") != "1" and os.getenv("PHARMACY_TRANSACTIONS_TESTS") != "1",
    reason="requires PostgreSQL and Redis",
)


def test_ten_simultaneous_sales_compete_for_five_units(record_property):
    async def verify():
        async with transactions_api() as (client, headers, tenant, _, _, sessions, _):
            item, supplier, _ = await catalog(client, headers)
            inward = await create_master(client, headers, "purchases", purchase_data(item, supplier, "LOAD-001", qty=5))
            batch_id = inward["lines"][0]["batch_id"]
            assert await stock(sessions, tenant, batch_id) == 5

            start = asyncio.Event()
            joined = asyncio.Queue()
            payload = {
                "lines": [{"batch_id": batch_id, "qty": 1}],
                "payments": [{"mode": "cash", "amount": "15.00"}],
            }

            async def sell():
                joined.put_nowait(None)
                await start.wait()
                return await client.post(f"{BASE}/sales", headers=headers, json=payload)

            async with asyncio.TaskGroup() as group:
                tasks = [group.create_task(sell()) for _ in range(10)]
                for _ in tasks:
                    await joined.get()
                started = perf_counter()
                start.set()
            record_property("concurrent_request_count", len(tasks))
            record_property("request_wave_seconds", round(perf_counter() - started, 3))

            responses = [task.result() for task in tasks]
            assert Counter(response.status_code for response in responses) == {201: 5, 400: 5}, [
                (response.status_code, response.json().get("detail")) for response in responses
            ]
            assert all(response.json()["detail"] == "Insufficient batch stock"
                       for response in responses if response.status_code == 400)
            assert await stock(sessions, tenant, batch_id) == 0

            outward = [entry for entry in await rows(sessions, tenant, StockLedger)
                       if entry.batch_id == UUID(batch_id) and entry.movement_type == "sale_outward"]
            completed = {UUID(response.json()["id"]) for response in responses if response.status_code == 201}
            assert len(outward) == len(completed) == 5
            assert {entry.reference_id for entry in outward} == completed
            assert all(entry.qty_change == -1 for entry in outward)
            assert sorted(entry.qty_after for entry in outward) == [0, 1, 2, 3, 4]
            sales = await rows(sessions, tenant, Sale)
            assert {sale.id for sale in sales} == completed
            assert len({sale.invoice_no for sale in sales}) == 5
            assert len(await rows(sessions, tenant, SaleItem)) == 5

    asyncio.run(verify())
