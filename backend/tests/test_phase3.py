import asyncio
import json
import os
from datetime import date, timedelta
from uuid import UUID, uuid4

import httpx
import pytest

from app.custom_fields import cache_key
from app.models import ItemBatch
from app.repository import TenantRepository
from app.search import MEDICINES_SCHEMA, TypesenseClient
from app.settings import Settings
from test_phase2 import BASE, api, auth, checked, signup

pytestmark = pytest.mark.skipif(
    os.getenv("PHARMACY_MASTERS_TESTS") != "1" and os.getenv("PHARMACY_LIVE_TESTS") != "1",
    reason="requires PostgreSQL and Redis",
)


def definition(entity, key, kind, **settings):
    return {"entity_type": entity, "field_key": key, "field_label": key.title(), "field_type": kind, **settings}


def test_custom_field_cache_validation_and_family_isolation():
    async def verify():
        async with api() as (client, slugs, redis, *_):
            owner, profile = await signup(client, slugs[0])
            outsider, _ = await signup(client, slugs[1])
            headers = auth(owner)
            key = cache_key(UUID(profile["tenant"]["id"]), "customer")
            fields = f"{BASE}/custom-fields"
            params = {"entity_type": "customer"}
            assert checked(await client.get(fields, headers=headers, params=params), 200) == []
            assert await redis.get(key) == b"[]"
            created = checked(await client.post(fields, headers=headers, json=definition(
                "customer", "plan", "select", is_required=True, options=["Standard", "Premium"],
            )), 201)
            checked(await client.post(fields, headers=headers, json=definition(
                "customer", "consent", "boolean", is_required=True,
            )), 201)
            assert not await redis.exists(key)
            active = checked(await client.get(fields, headers=headers, params=params), 200)
            assert len(active) == 2
            assert 590 <= await redis.ttl(key) <= 600
            assert json.loads(await redis.get(key)) == active
            assert checked(await client.get(fields, headers=auth(outsider), params=params), 200) == []
            checked(await client.patch(f"{fields}/{created['id']}", headers=auth(outsider),
                                       json={"display_order": 5}), 404)

            customer = {"name": "Morgan", "phone": "5551234"}
            for custom in ({}, {"plan": "Unknown", "consent": True}, {"plan": "Standard", "consent": 1}):
                checked(await client.post(f"{BASE}/customers", headers=headers, json={
                    **customer, "custom_fields": custom,
                }), 422)
            valid = checked(await client.post(f"{BASE}/customers", headers=headers, json={
                **customer, "custom_fields": {"plan": "Standard", "consent": True},
            }), 201)
            matched = checked(await client.get(f"{BASE}/customers", headers=headers, params={"q": "123"}), 200)
            assert matched["total"] == 1
            path = f"{BASE}/customers/{valid['id']}"
            family = checked(await client.post(f"{path}/family-members", headers=headers, json={
                "name": "Alex", "relation": "Child", "age": 12,
            }), 201)
            member = f"{path}/family-members/{family['id']}"
            checked(await client.patch(member, headers=headers, json={"age": 13}), 200)
            detail = checked(await client.get(path, headers=headers), 200)
            assert detail["family_members"][0]["age"] == 13
            assert detail["sales_history"] == []
            for url in (path, f"{path}/family-members"):
                checked(await client.get(url, headers=auth(outsider)), 404)
            checked(await client.patch(member, headers=auth(outsider), json={"age": 14}), 404)
            checked(await client.delete(member, headers=auth(outsider)), 404)
            checked(await client.delete(member, headers=headers), 204)
            assert checked(await client.get(f"{path}/family-members", headers=headers), 200) == []

            checked(await client.patch(f"{fields}/{created['id']}", headers=headers,
                                       json={"display_order": 9}), 200)
            assert not await redis.exists(key)
            checked(await client.get(fields, headers=headers, params=params), 200)
            checked(await client.delete(f"{fields}/{created['id']}", headers=headers), 204)
            assert not await redis.exists(key)
            updated = checked(await client.patch(path, headers=headers, json={"name": "Morgan Updated"}), 200)
            assert updated["custom_fields"]["plan"] == "Standard"
            active = checked(await client.get(fields, headers=headers, params=params), 200)
            assert [field["field_key"] for field in active] == ["consent"]

    asyncio.run(verify())


class SearchTransport:
    """Records the HTTP contract while PostgreSQL and Redis run as live services."""

    def __init__(self):
        self.documents = {}
        self.filters = []

    def __call__(self, request):
        path = request.url.path
        params = request.url.params
        if request.method == "GET" and path == "/collections/medicines":
            return httpx.Response(200, json=MEDICINES_SCHEMA)
        if path.endswith("/import"):
            rows = [json.loads(line) for line in request.content.splitlines()]
            self.documents.update({row["id"]: row for row in rows})
            return httpx.Response(200, text="\n".join('{"success":true}' for _ in rows))
        if request.method == "POST":
            assert path == "/collections/medicines/documents"
            assert params["action"] == "upsert"
            row = json.loads(request.content)
            self.documents[row["id"]] = row
            return httpx.Response(201, json=row)
        if request.method == "DELETE":
            tenant, ids = params["filter_by"].split(" && id:[")
            requested_ids = set(ids.rstrip("]").split(","))
            for id_ in requested_ids:
                row = self.documents.get(id_)
                if row and tenant == f"tenant_id:={row['tenant_id']}":
                    del self.documents[id_]
            return httpx.Response(200, json={"num_deleted": 0})

        assert path.endswith("/search")
        self.filters.append(params["filter_by"])
        fields = params["query_by"].split(",")
        query = params["q"].lower()
        hits = [
            {"document": row} for row in self.documents.values()
            if params["filter_by"] == f"tenant_id:={row['tenant_id']}"
            and any(query in str(row.get(field, "")).lower() for field in fields)
        ]
        return httpx.Response(200, json={"hits": hits})


async def verify_search(typesense, transport=None):
    async with api(typesense) as (client, slugs, _, sessions, _):
        owner_a, profile_a = await signup(client, slugs[0])
        owner_b, profile_b = await signup(client, slugs[1])
        a, b = auth(owner_a), auth(owner_b)
        tenant = UUID(profile_a["tenant"]["id"])
        branch_a = profile_a["active_branch_id"]
        branch_b = profile_b["active_branch_id"]
        a_second = checked(await client.post(f"{BASE}/branches", headers=a, json={"name": "Second"}), 201)
        definition_a = checked(await client.post(f"{BASE}/custom-fields", headers=a, json=definition(
            "item", "verification_code", "text", is_searchable=True,
        )), 201)
        brand = f"Primamed {uuid4().hex[:12]}"
        first = checked(await client.post(f"{BASE}/items", headers=a, json={
            "brand_name": brand, "company_name": "Wellness", "item_code": "A-101",
            "custom_fields": {"verification_code": "phase-three-code"},
        }), 201)
        foreign = checked(await client.post(f"{BASE}/items", headers=b, json={"brand_name": brand}), 201)
        updated = checked(await client.patch(f"{BASE}/items/{first['id']}", headers=a,
                             json={"generic_name": "Updated Generic"}), 200)
        assert updated["custom_fields"]["verification_code"] == "phase-three-code"

        async with sessions() as session, session.begin():
            repo = TenantRepository(session, tenant)
            for branch, quantity, days, rate in (
                (branch_a, 4, 30, 12), (a_second["id"], 7, 40, 20), (branch_a, 99, -2, 1),
            ):
                repo.add(ItemBatch(
                    item_id=UUID(first["id"]), branch_id=UUID(branch), batch_no=str(uuid4()),
                    expiry_date=date.today() + timedelta(days=days), qty_on_hand=quantity,
                    mrp=100, purchase_rate=1, sale_rate=rate,
                ))
        checked(await client.post(f"{BASE}/search/reindex", headers=a), 200)
        search = f"{BASE}/search/medicines"
        results = checked(await client.get(search, headers=a, params={
            "q": brand, "tenant_id": profile_b["tenant"]["id"],
        }), 200)["items"]
        assert [row["id"] for row in results] == [first["id"]]
        assert results[0]["total_stock"] == 4
        assert results[0]["min_sale_rate"] == 12
        assert results[0]["generic_name"] == "Updated Generic"
        assert results[0]["cf_verification_code"] == "phase-three-code"
        switched = checked(await client.get(search, headers=a, params={
            "q": brand, "branch_id": a_second["id"],
        }), 200)["items"]
        assert switched[0]["total_stock"] == 7
        checked(await client.get(search, headers=a, params={"q": brand, "branch_id": branch_b}), 403)
        b_results = checked(await client.get(search, headers=b, params={"q": brand}), 200)["items"]
        assert [row["id"] for row in b_results] == [foreign["id"]]
        custom = checked(await client.get(search, headers=a, params={"q": "phase-three-code"}), 200)
        assert [row["id"] for row in custom["items"]] == [first["id"]]
        if transport:
            assert f"tenant_id:={tenant}" in transport.filters
            assert transport.documents[first["id"]]["cf_verification_code"] == "phase-three-code"
            assert transport.documents[first["id"]]["total_stock"] == 11

        # Global searches apply the same tenant boundary to Postgres directories.
        for headers in (a, b):
            checked(await client.post(f"{BASE}/customers", headers=headers, json={
                "name": brand, "phone": "5551000",
            }), 201)
            checked(await client.post(f"{BASE}/suppliers", headers=headers, json={"name": brand}), 201)
        global_a = checked(await client.get(f"{BASE}/search/global", headers=a, params={"q": brand}), 200)
        global_b = checked(await client.get(f"{BASE}/search/global", headers=b, params={"q": brand}), 200)
        for key in ("customers", "suppliers"):
            assert len(global_a[key]) == len(global_b[key]) == 1
            assert global_a[key][0]["id"] != global_b[key][0]["id"]

        checked(await client.delete(f"{BASE}/custom-fields/{definition_a['id']}", headers=a), 204)
        raw = await typesense.search_medicines(tenant, brand)
        assert "cf_verification_code" not in raw["hits"][0]["document"]
        checked(await client.delete(f"{BASE}/items/{first['id']}", headers=a), 204)
        assert checked(await client.get(search, headers=a, params={"q": brand}), 200)["items"] == []
        assert [row["id"] for row in checked(
            await client.get(search, headers=b, params={"q": brand}), 200,
        )["items"]] == [foreign["id"]]


def test_item_search_and_tenant_filter_http_contract():
    async def verify():
        transport = SearchTransport()
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport), base_url="http://typesense") as http:
            await verify_search(TypesenseClient(http), transport)

    asyncio.run(verify())


def test_supplier_and_doctor_masters():
    async def verify():
        async with api() as (client, slugs, *_):
            owner, _ = await signup(client, slugs[0])
            headers = auth(owner)
            supplier = checked(await client.post(f"{BASE}/suppliers", headers=headers, json={
                "name": "Test Supplier", "gst_number": "TESTGST-19", "payment_terms": "Net 30",
            }), 201)
            supplier_url = f"{BASE}/suppliers/{supplier['id']}"
            assert checked(await client.get(supplier_url, headers=headers), 200)["payment_terms"] == "Net 30"
            checked(await client.patch(supplier_url, headers=headers, json={"payment_terms": "Net 10"}), 200)
            checked(await client.delete(supplier_url, headers=headers), 204)
            assert checked(await client.get(f"{BASE}/suppliers", headers=headers), 200)["total"] == 0
            assert checked(await client.get(f"{BASE}/suppliers", headers=headers,
                                 params={"include_inactive": True}), 200)["total"] == 1

            checked(await client.post(f"{BASE}/custom-fields", headers=headers, json=definition(
                "doctor", "specialties", "multi_select", options=["General", "Pediatrics"], default_value=["General"],
            )), 201)
            doctor = checked(await client.post(f"{BASE}/doctors", headers=headers, json={
                "name": "Dr. Example", "registration_no": "REG-123", "clinic_name": "Practice",
            }), 201)
            assert doctor["custom_fields"] == {"specialties": ["General"]}
            doctor_url = f"{BASE}/doctors/{doctor['id']}"
            checked(await client.patch(doctor_url, headers=headers, json={
                "custom_fields": {"specialties": ["Unlisted"]},
            }), 422)
            checked(await client.patch(doctor_url, headers=headers, json={
                "custom_fields": {"specialties": ["General", "Pediatrics"]},
            }), 200)
            matched = checked(await client.get(f"{BASE}/doctors", headers=headers, params={"q": "REG-123"}), 200)
            assert matched["items"][0]["custom_fields"]["specialties"] == ["General", "Pediatrics"]

    asyncio.run(verify())


@pytest.mark.skipif(os.getenv("PHARMACY_LIVE_TESTS") != "1", reason="requires live Typesense")
def test_item_sync_with_live_typesense():
    async def verify():
        settings = Settings()
        async with httpx.AsyncClient(
            base_url=settings.typesense_url, headers={"X-TYPESENSE-API-KEY": settings.typesense_api_key.get_secret_value()},
        ) as http:
            typesense = TypesenseClient(http)
            await typesense.initialize()
            await verify_search(typesense)

    asyncio.run(verify())
