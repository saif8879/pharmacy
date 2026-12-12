import asyncio
import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.main import create_app
from app.models import Item, Tenant, User
from app.repository import TenantRepository
from app.security import decode_token, session_key
from app.settings import Settings

pytestmark = pytest.mark.skipif(
    os.getenv("PHARMACY_AUTH_TESTS") != "1" and os.getenv("PHARMACY_LIVE_TESTS") != "1",
    reason="requires live PostgreSQL and Redis",
)

PASSWORD = "integration-test-password"
BASE = "/api/v1"


@asynccontextmanager
async def api(typesense=None, *, source=None, whatsapp_http=None):
    settings = Settings()
    engine = create_async_engine(settings.database_url)
    redis = Redis.from_url(settings.redis_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    app = create_app(settings)
    # Auth and administration use PostgreSQL and Redis. The separate health test exercises Typesense startup.
    app.state.config = settings
    app.state.sessions = sessions
    app.state.redis = redis
    if typesense is not None:
        app.state.typesense = typesense
    if whatsapp_http is not None:
        app.state.whatsapp_http = whatsapp_http
    slugs = [f"phase2-{uuid4().hex}" for _ in range(2)]
    try:
        await redis.ping()
        source = source or f"fd00::{uuid4().hex[:4]}:{uuid4().hex[:4]}"
        async with AsyncClient(transport=ASGITransport(app=app, client=(source, 1)),
                               base_url="http://test") as client:
            yield client, slugs, redis, sessions, settings
    finally:
        try:
            async with engine.begin() as connection:
                tenant_ids = (await connection.scalars(select(Tenant.id).where(Tenant.pharmcode.in_(slugs)))).all()
                if typesense is not None:
                    for tenant_id in tenant_ids:
                        items = await connection.scalars(select(Item.id).where(Item.tenant_id == tenant_id))
                        await typesense.remove_items(tenant_id, list(items))
                await connection.execute(delete(Tenant).where(Tenant.id.in_(tenant_ids)))
            for tenant_id in tenant_ids:
                for pattern in (f"session:{tenant_id}:*", f"cfd:{tenant_id}:*"):
                    async for key in redis.scan_iter(match=pattern):
                        await redis.delete(key)
        finally:
            await redis.aclose()
            await engine.dispose()


def auth(tokens, **headers):
    return {"Authorization": f"Bearer {tokens['access_token']}", **headers}


def checked(response, code):
    assert response.status_code == code, response.text
    return response.json() if response.content else None


def signup_payload(slug):
    return {
        "pharmcode": slug, "pharmacy_name": "Integration Pharmacy", "branch_name": "Main",
        "full_name": "Owner Example", "email": "owner@example.com", "phone": "+15550101000",
        "password": PASSWORD,
    }


async def signup(client, slug):
    tokens = checked(await client.post(f"{BASE}/auth/signup", json=signup_payload(slug)), 201)
    profile = checked(await client.get(f"{BASE}/auth/me", headers=auth(tokens)), 200)
    return tokens, profile


async def staff_create(client, tokens, branch_id, role="cashier"):
    return await client.post(f"{BASE}/users", headers=auth(tokens), json={
        "full_name": "Staff Example", "email": "staff@example.com", "phone": "+15550101010",
        "password": PASSWORD, "role": role, "branch_id": branch_id,
    })


def test_auth_signup_login_refresh_and_logout():
    async def verify():
        async with api() as (client, slugs, redis, sessions, settings):
            slug = slugs[0]
            invalid = await client.post(f"{BASE}/auth/signup", json={
                **signup_payload(slug), "password": "secret",
            })
            checked(invalid, 422)
            assert "secret" not in invalid.text
            signup_tokens, profile = await signup(client, slug)
            assert profile["tenant"]["pharmcode"] == slug
            assert profile["user"]["role"] == "owner_admin"
            assert profile["user"]["last_login_at"] is None
            assert len(profile["branches"]) == 1
            assert profile["active_branch_id"] == profile["branches"][0]["id"]
            checked(await client.post(f"{BASE}/auth/signup", json=signup_payload(slug.upper())), 409)
            checked(await client.get(f"{BASE}/auth/me", headers={"X-Tenant-ID": profile["tenant"]["id"]}), 401)
            checked(await client.post(f"{BASE}/auth/login", json={
                "pharmcode": slug, "email": "owner@example.com", "password": "wrong-password",
            }), 401)
            checked(await client.post(f"{BASE}/auth/refresh", json={
                "refresh_token": signup_tokens["access_token"],
            }), 401)

            login = checked(await client.post(f"{BASE}/auth/login", json={
                "pharmcode": slug.upper(), "phone": "+15550101000", "password": PASSWORD,
            }), 200)
            logged_in = checked(await client.get(f"{BASE}/auth/me", headers=auth(login)), 200)
            assert logged_in["user"]["last_login_at"]
            claims = decode_token(login["refresh_token"], "refresh", settings)
            key = session_key(claims.tenant_id, claims.sub, claims.jti)
            assert 604790 <= await redis.ttl(key) <= 604800
            async with sessions() as session:
                owner = await TenantRepository(session, claims.tenant_id).get(User, claims.sub)
                assert owner.password_hash.startswith("$argon2id$")

            body = {"refresh_token": login["refresh_token"]}
            attempts = await asyncio.gather(*[client.post(f"{BASE}/auth/refresh", json=body) for _ in range(2)])
            assert sorted(response.status_code for response in attempts) == [200, 401]
            rotated = next(response.json() for response in attempts if response.status_code == 200)
            assert rotated["refresh_token"] != login["refresh_token"]
            assert not await redis.exists(key)
            checked(await client.post(f"{BASE}/auth/refresh", json=body), 401)
            rotated_claims = decode_token(rotated["refresh_token"], "refresh", settings)
            rotated_key = session_key(rotated_claims.tenant_id, rotated_claims.sub, rotated_claims.jti)
            assert await redis.exists(rotated_key)
            body = {"refresh_token": rotated["refresh_token"]}
            checked(await client.post(f"{BASE}/auth/logout", json=body), 204)
            assert not await redis.exists(rotated_key)
            checked(await client.post(f"{BASE}/auth/refresh", json=body), 401)
            logs = checked(await client.get(f"{BASE}/audit-logs", headers=auth(login)), 200)
            assert {entry["action"] for entry in logs["items"]} >= {"signup", "login"}

    asyncio.run(verify())


def test_cross_tenant_isolation_and_branch_switching():
    async def verify():
        async with api() as (client, slugs, *_):
            owner_a, profile_a = await signup(client, slugs[0])
            owner_b, profile_b = await signup(client, slugs[1])
            branch_a = profile_a["active_branch_id"]
            branch_b = profile_b["active_branch_id"]
            staff_b = checked(await staff_create(client, owner_b, branch_b), 201)
            secondary = checked(await client.post(f"{BASE}/branches", headers=auth(owner_a), json={
                "name": "Second", "code": "SECOND",
            }), 201)
            switched = checked(await client.get(f"{BASE}/auth/me",
                               headers=auth(owner_a, **{"X-Branch-ID": secondary["id"]})), 200)
            assert switched["active_branch_id"] == secondary["id"]
            checked(await client.get(f"{BASE}/auth/me", headers=auth(owner_a, **{"X-Branch-ID": branch_b})), 403)
            branches = checked(await client.get(f"{BASE}/branches", headers=auth(owner_a)), 200)
            assert {branch["id"] for branch in branches} == {branch_a, secondary["id"]}
            users = checked(await client.get(f"{BASE}/users", headers=auth(owner_a)), 200)
            assert {user["id"] for user in users} == {profile_a["user"]["id"]}
            checked(await client.patch(f"{BASE}/branches/{branch_b}", headers=auth(owner_a),
                                       json={"name": "Foreign"}), 404)
            checked(await client.patch(f"{BASE}/users/{staff_b['id']}", headers=auth(owner_a),
                                       json={"role": "owner_admin"}), 404)
            checked(await staff_create(client, owner_a, branch_b), 404)
            logs = checked(await client.get(f"{BASE}/audit-logs", headers=auth(owner_a)), 200)
            assert all(entry["tenant_id"] == profile_a["tenant"]["id"] for entry in logs["items"])
            foreign = checked(await client.get(f"{BASE}/audit-logs", headers=auth(owner_a),
                              params={"entity_id": staff_b["id"]}), 200)
            assert foreign["total"] == 0
            unchanged = checked(await client.get(f"{BASE}/branches", headers=auth(owner_b)), 200)
            assert unchanged[0]["name"] == "Main"
            users = checked(await client.get(f"{BASE}/users", headers=auth(owner_b)), 200)
            assert next(user for user in users if user["id"] == staff_b["id"])["role"] == "cashier"

    asyncio.run(verify())


def test_rbac_onboarding_and_user_audit():
    async def verify():
        async with api(source="127.0.0.1") as (client, slugs, *_):
            owner, profile = await signup(client, slugs[0])
            default = profile["active_branch_id"]
            secondary = checked(await client.post(f"{BASE}/branches", headers=auth(owner), json={
                "name": "Second", "code": "SECOND",
            }), 201)
            checked(await client.post(f"{BASE}/branches", headers=auth(owner), json={
                "name": "Duplicate", "code": "SECOND",
            }), 409)
            staff = checked(await staff_create(client, owner, default), 201)
            staff_login = {"pharmcode": slugs[0], "email": staff["email"], "password": PASSWORD}
            cashier = checked(await client.post(f"{BASE}/auth/login", json=staff_login), 200)
            cashier_profile = checked(await client.get(f"{BASE}/auth/me", headers=auth(cashier)), 200)
            assert [branch["id"] for branch in cashier_profile["branches"]] == [default]
            checked(await client.get(f"{BASE}/auth/me", headers=auth(cashier,
                          **{"X-Branch-ID": secondary["id"]})), 403)
            for path in ("users", "branches", "audit-logs"):
                checked(await client.get(f"{BASE}/{path}", headers=auth(cashier)), 403)
            checked(await staff_create(client, cashier, default), 403)
            checked(await client.patch(f"{BASE}/branches/{default}", headers=auth(cashier),
                                       json={"name": "Unauthorized"}), 403)
            checked(await client.patch(f"{BASE}/tenant/onboarding", headers=auth(cashier),
                                       json={"name": "Unauthorized"}), 403)

            onboarded = checked(await client.patch(f"{BASE}/tenant/onboarding",
                headers=auth(owner, **{"X-Branch-ID": secondary["id"]}), json={
                    "name": "Updated Pharmacy", "gst_number": "TESTGST01", "tax_settings": {"gst_enabled": True},
                    "address": "Test address", "owner_contact": "Owner contact",
                    "default_branch": {"name": "Updated Main", "printer_config": {"paper": "A4"}},
                }), 200)
            assert onboarded["tenant"]["settings"]["tax"] == {"gst_enabled": True}
            assert onboarded["default_branch"]["id"] == default
            assert onboarded["default_branch"]["printer_config"] == {"paper": "A4"}
            logs = checked(await client.get(f"{BASE}/audit-logs", headers=auth(owner)), 200)
            assert {entry["action"] for entry in logs["items"]} >= {"branch.create", "onboarding.update"}

            uri = f"{BASE}/users/{staff['id']}"
            changed = checked(await client.patch(uri, headers=auth(owner), json={"role": "pharmacist"}), 200)
            assert changed["role"] == "pharmacist"
            live_profile = checked(await client.get(f"{BASE}/auth/me", headers=auth(cashier)), 200)
            assert live_profile["user"]["role"] == "pharmacist"
            checked(await client.patch(uri, headers=auth(owner), json={"is_active": False}), 200)
            checked(await client.post(f"{BASE}/auth/login", json=staff_login), 401)
            checked(await client.post(f"{BASE}/auth/refresh", json={"refresh_token": cashier["refresh_token"]}), 401)
            checked(await client.get(f"{BASE}/auth/me", headers=auth(cashier)), 401)

            filter_params = {"entity_type": "user", "entity_id": staff["id"], "limit": 1}
            logs = checked(await client.get(f"{BASE}/audit-logs", headers=auth(owner),
                           params={**filter_params, "action": "user.role_change"}), 200)
            assert logs["total"] == 1
            role_entry = logs["items"][0]
            assert role_entry["old_values"]["role"] == "cashier"
            assert role_entry["new_values"]["role"] == "pharmacist"
            assert role_entry["ip_address"] == "127.0.0.1"
            day = datetime.now(UTC).date().isoformat()
            history = checked(await client.get(f"{BASE}/audit-logs", headers=auth(owner),
                              params={**filter_params, "limit": 10, "date_from": day, "date_to": day}), 200)
            assert {entry["action"] for entry in history["items"]} >= {
                "user.create", "user.role_change", "user.status_change",
            }
            assert all("password_hash" not in (entry["new_values"] or {}) for entry in history["items"])

    asyncio.run(verify())
