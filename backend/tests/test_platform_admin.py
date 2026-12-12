import asyncio
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import httpx
from sqlalchemy import delete, select

from app.models import AuditLog, PlatformAdmin
from app.repository import TenantRepository
from app.search import TypesenseClient
from app.security import decode_token, hash_password, session_key
from test_phase2 import BASE, PASSWORD, api, auth, checked, signup, signup_payload
from test_phase2 import pytestmark as pytestmark
from test_phase3 import SearchTransport

ROOT = BASE + "/super-admin"
DISABLED = "Pharmacy account is disabled. Contact support."


async def operator(client, sessions):
    email = f"operator-{uuid4().hex}@example.com"
    async with sessions.begin() as session:
        session.add(PlatformAdmin(email=email, password_hash=await hash_password(PASSWORD)))
    tokens = checked(await client.post(ROOT + "/auth/login", json={"email": email, "password": PASSWORD}), 200)
    return email, tokens


async def remove_operator(sessions, email):
    # The fixture must delete the operator's global and tenant-scoped audit records before the FK target.
    async with sessions.begin() as session:
        admin = await session.scalar(select(PlatformAdmin).where(PlatformAdmin.email == email))
        await session.execute(delete(AuditLog).where(AuditLog.platform_admin_id == admin.id))
        await session.delete(admin)


@asynccontextmanager
async def platform_session(client, sessions):
    email, tokens = await operator(client, sessions)
    try:
        yield auth(tokens)
    finally:
        await remove_operator(sessions, email)


def test_super_admin_session_onboarding_suspension_and_audit():
    async def verify():
        async with api() as (client, slugs, redis, sessions, config):
            email, tokens = await operator(client, sessions)
            platform = auth(tokens)
            try:
                owner, first = await signup(client, slugs[0])
                second = checked(await client.post(ROOT + "/tenants", json=signup_payload(slugs[1]), headers=platform), 201)
                assert second["is_active"] is True
                assert second["feature_flags"]["whatsapp_enabled"] is False
                assert second["branch_count"] == second["user_count"] == 1
                registry = checked(await client.get(ROOT + "/tenants", headers=platform, params={"q": slugs[0]}), 200)
                assert registry["total"] == 1 and registry["items"][0]["id"] == first["tenant"]["id"]
                assert registry["items"][0]["is_active"] is True
                dashboard = checked(await client.get(ROOT + "/dashboard", headers=platform), 200)
                assert dashboard["total_pharmacies"] >= 2 and dashboard["total_users"] >= 2
                path = f"{ROOT}/tenants/{first['tenant']['id']}"
                detail = checked(await client.get(path, headers=platform), 200)
                assert detail["is_active"] is True
                assert detail["usage"]["active_branches"] == detail["usage"]["active_users"] == 1
                assert "password_hash" not in detail["users"][0]
                for url in (ROOT + "/dashboard", ROOT + "/tenants", path, path + "/whatsapp"):
                    checked(await client.get(url, headers=auth(owner)), 403)
                checked(await client.put(path + "/whatsapp", headers=auth(owner), json={}), 403)
                checked(await client.get(BASE + "/settings/whatsapp", headers=auth(owner)), 403)
                checked(await client.put(BASE + "/settings/whatsapp", headers=auth(owner), json={}), 403)
                checked(await client.get(BASE + "/auth/me", headers=platform), 401)

                refresh = owner["refresh_token"]
                claims = decode_token(refresh, "refresh", config)
                key = session_key(claims.tenant_id, claims.sub, claims.jti)
                assert await redis.exists(key)
                updated = checked(await client.patch(path + "/status", headers=platform, json={
                    "is_active": False, "suspended_reason": "Awaiting renewal",
                }), 200)
                assert updated["suspended_reason"] == "Awaiting renewal"
                assert not await redis.exists(key)
                signin = {"pharmcode": slugs[0], "email": "owner@example.com", "password": PASSWORD}
                for response in (
                    await client.get(BASE + "/auth/me", headers=auth(owner)),
                    await client.post(BASE + "/auth/login", json=signin),
                    await client.post(BASE + "/auth/refresh", json={"refresh_token": refresh}),
                ):
                    assert checked(response, 403)["detail"] == DISABLED
                disabled = checked(await client.get(ROOT + "/tenants", headers=platform,
                                   params={"q": slugs[0], "status": "disabled"}), 200)
                assert disabled["total"] == 1 and disabled["items"][0]["is_active"] is False
                enabled = checked(await client.patch(path + "/status", headers=platform, json={"is_active": True}), 200)
                assert enabled["suspended_reason"] is None
                checked(await client.get(BASE + "/auth/me", headers=auth(owner)), 401)
                checked(await client.post(BASE + "/auth/login", json=signin), 200)

                async with sessions() as session:
                    repo = TenantRepository(session, claims.tenant_id)
                    logs = list(await session.scalars(repo.select(AuditLog).where(
                        AuditLog.action == "platform.tenant_status",
                    ).order_by(AuditLog.created_at)))
                    assert [log.new_values["is_active"] for log in logs] == [False, True]
                    assert all(log.platform_admin_id is not None for log in logs)
                rotated = checked(await client.post(ROOT + "/auth/refresh", json={
                    "refresh_token": tokens["refresh_token"],
                }), 200)
                checked(await client.post(ROOT + "/auth/refresh", json={"refresh_token": tokens["refresh_token"]}), 401)
                checked(await client.get(ROOT + "/tenants", headers=platform), 401)
                checked(await client.post(ROOT + "/auth/logout", headers=auth(rotated)), 204)
                checked(await client.get(ROOT + "/tenants", headers=auth(rotated)), 401)
            finally:
                await remove_operator(sessions, email)

    asyncio.run(verify())


def test_feature_flags_block_direct_api_calls_and_active_limits():
    async def verify():
        async with (
            httpx.AsyncClient(base_url="http://typesense", transport=httpx.MockTransport(SearchTransport())) as http,
            api(TypesenseClient(http)) as (client, slugs, _, sessions, _),
        ):
            email, tokens = await operator(client, sessions)
            owner, profile = await signup(client, slugs[0])
            tenant_id = UUID(profile["tenant"]["id"])
            headers = auth(owner)
            try:
                checked(await client.patch(f"{ROOT}/tenants/{tenant_id}/features", headers=auth(tokens), json={
                    "max_users": 1, "max_branches": 1, "bulk_import_enabled": False,
                    "tally_export_enabled": False, "custom_fields_enabled": False,
                }), 200)
                assert checked(await client.get(BASE + "/auth/me", headers=headers), 200)["feature_flags"]["max_users"] == 1
                for url in ("/imports/items/template", "/exports/tally"):
                    checked(await client.get(BASE + url, headers=headers), 403)
                checked(await client.post(BASE + "/branches", headers=headers, json={"name": "Extra"}), 403)
                checked(await client.post(BASE + "/users", headers=headers, json={
                    "full_name": "Extra Staff", "email": "extra@example.com",
                    "password": PASSWORD, "role": "owner_admin",
                }), 403)
                checked(await client.post(BASE + "/custom-fields", headers=headers, json={
                    "entity_type": "item", "field_key": "note", "field_label": "Note", "field_type": "text",
                }), 403)
                assert checked(await client.get(BASE + "/custom-fields?entity_type=item", headers=headers), 200) == []
                checked(await client.post(BASE + "/items", headers=headers, json={"brand_name": "Ordinary item"}), 201)
            finally:
                await remove_operator(sessions, email)

    asyncio.run(verify())
