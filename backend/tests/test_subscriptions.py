import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import delete, select

from app.models import PlatformAdmin, SubscriptionPlan
from test_phase2 import BASE, PASSWORD, api, auth, checked, signup
from test_phase2 import pytestmark as pytestmark
from test_platform_admin import ROOT, operator, platform_session
from test_platform_admin import remove_operator


def test_plan_management_applies_branch_and_active_user_quotas():
    async def verify():
        async with api() as (client, slugs, _, sessions, _), platform_session(client, sessions) as platform:
            owner, profile = await signup(client, slugs[0])
            headers = auth(owner)
            subscription = f"{ROOT}/tenants/{profile['tenant']['id']}/subscription"
            checked(await client.get(ROOT + "/plans", headers=headers), 403)
            payload = {"name": f"Quota {uuid4()}", "monthly_price": "1499.50", "max_branches": 1, "max_users": 1,
                       "default_feature_flags": {"bulk_import_enabled": False, "whatsapp_enabled": True}}
            plan = checked(await client.post(ROOT + "/plans", headers=platform, json=payload), 201)
            try:
                checked(await client.post(ROOT + "/plans", headers=platform, json=payload), 409)
                assert plan["monthly_price"] == "1499.50"
                assert any(row["id"] == plan["id"] for row in checked(await client.get(ROOT + "/plans", headers=platform), 200))
                updated = checked(await client.patch(f"{ROOT}/plans/{plan['id']}", headers=platform, json={
                    "default_feature_flags": {"custom_fields_enabled": False},
                }), 200)
                assert updated["default_feature_flags"]["whatsapp_enabled"] is True
                assigned = checked(await client.patch(subscription, headers=platform, json={"plan_id": plan["id"]}), 200)
                assert assigned["feature_flags"]["max_users"] == assigned["feature_flags"]["max_branches"] == 1
                assert assigned["feature_flags"]["bulk_import_enabled"] is False
                assert assigned["feature_flags"]["custom_fields_enabled"] is False
                detail = checked(await client.get(subscription.rsplit("/", 1)[0], headers=platform), 200)
                assert detail["subscription"]["plan"]["id"] == plan["id"]

                # An inactive branch still occupies a branch slot. Inactive staff do not occupy active-user slots.
                branch_id = profile["branches"][0]["id"]
                checked(await client.patch(f"{BASE}/branches/{branch_id}", headers=headers, json={"is_active": False}), 200)
                for active in (True, False):
                    denied = await client.post(BASE + "/branches", headers=headers, json={"name": "Extra", "is_active": active})
                    assert "upgrade your plan" in checked(denied, 403)["detail"]
                staff = {"full_name": "Second Owner", "email": "second@example.com", "password": PASSWORD, "role": "owner_admin"}
                denied = await client.post(BASE + "/users", headers=headers, json=staff)
                assert "upgrade your plan" in checked(denied, 403)["detail"]
                inactive = checked(await client.post(BASE + "/users", headers=headers, json={**staff, "is_active": False}), 201)
                checked(await client.patch(f"{BASE}/users/{inactive['id']}", headers=headers, json={"is_active": True}), 403)
            finally:
                checked(await client.patch(subscription, headers=platform, json={"plan_id": None}), 200)
                async with sessions.begin() as session:
                    await session.execute(delete(SubscriptionPlan).where(SubscriptionPlan.id == UUID(plan["id"])))

    asyncio.run(verify())


def test_expired_subscription_blocks_writes_and_allows_reports_and_export():
    async def verify():
        async with api() as (client, slugs, _, sessions, _), platform_session(client, sessions) as platform:
            owner, profile = await signup(client, slugs[0])
            headers = auth(owner)
            subscription = f"{ROOT}/tenants/{profile['tenant']['id']}/subscription"

            async def assert_read_only():
                assert checked(await client.get(BASE + "/auth/me", headers=headers), 200)["subscription_status"] == "expired"
                target = uuid4()
                for method, path, body in (
                    ("POST", "/sales", {"status": "held", "lines": [{"batch_id": str(target), "qty": 1}]}),
                    ("DELETE", f"/sales/{target}", None),
                    ("PATCH", f"/purchases/{target}", {"status": "completed"}),
                ):
                    response = await client.request(method, BASE + path, headers=headers, json=body)
                    assert "Subscription expired" in checked(response, 403)["detail"]
                checked(await client.get(BASE + "/reports/daily-sales", headers=headers), 200)
                csv = await client.get(BASE + "/reports/daily-sales?format=csv", headers=headers)
                assert csv.status_code == 200 and csv.headers["content-type"].startswith("text/csv")
                today = datetime.now(UTC).date().isoformat()
                tally = await client.get(BASE + "/exports/tally", headers=headers,
                                         params={"from_date": today, "to_date": today})
                assert tally.status_code == 200 and tally.headers["content-type"].startswith("text/csv")

            checked(await client.patch(subscription, headers=platform, json={"subscription_status": "expired"}), 200)
            await assert_read_only()
            checked(await client.patch(subscription, headers=platform, json={
                "subscription_status": "active", "subscription_ends_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
            }), 200)
            await assert_read_only()
            checked(await client.patch(subscription, headers=platform, json={
                "subscription_ends_at": (datetime.now(UTC) + timedelta(days=7)).isoformat(),
            }), 200)
            assert checked(await client.get(BASE + "/auth/me", headers=headers), 200)["subscription_status"] == "active"
            checked(await client.post(BASE + "/branches", headers=headers, json={"name": "Renewed branch"}), 201)

    asyncio.run(verify())


def test_support_token_is_scoped_read_only_audited_and_revocable():
    async def verify():
        async with api() as (client, slugs, _, sessions, _):
            operator_email, tokens = await operator(client, sessions)
            platform = auth(tokens)
            try:
                owner, pharmacy = await signup(client, slugs[0])
                _, other = await signup(client, slugs[1])
                route = f"{ROOT}/tenants/{pharmacy['tenant']['id']}/impersonate"
                body = {"reason": "Review ticket SUPPORT-412"}
                checked(await client.post(route, headers=platform, json={"reason": "  "}), 422)
                checked(await client.post(route, headers=auth(owner), json=body), 403)
                response = await client.post(route, headers=platform, json=body)
                grant = checked(response, 200)
                assert response.headers["cache-control"] == "no-store"
                assert "refresh_token" not in grant
                expires_in = datetime.fromisoformat(grant["expires_at"]) - datetime.now(UTC)
                assert timedelta(minutes=14) < expires_in <= timedelta(minutes=15)
                support = auth(grant)
                profile = checked(await client.get(BASE + "/auth/me", headers=support), 200)
                assert profile["support_mode"] is True and profile["user"]["id"] == pharmacy["user"]["id"]
                checked(await client.get(BASE + "/auth/me", headers={**support, "X-Branch-ID": other["branches"][0]["id"]}), 403)
                checked(await client.post(BASE + "/branches", headers=support, json={"name": "Forbidden"}), 403)
                checked(await client.post(BASE + "/auth/refresh", json={"refresh_token": grant["access_token"]}), 401)
                checked(await client.post(ROOT + "/auth/refresh", json={"refresh_token": grant["access_token"]}), 401)
                checked(await client.get(ROOT + "/dashboard", headers=support), 401)
                logs = checked(await client.get(BASE + "/audit-logs?action=super_admin.impersonate", headers=support), 200)
                assert len(logs["items"]) == 1
                logged = logs["items"][0]
                async with sessions() as session:
                    operator_id = await session.scalar(select(PlatformAdmin.id).where(PlatformAdmin.email == operator_email))
                assert logged["platform_admin_id"] == str(operator_id) and logged["actor_type"] == "platform_admin"
                assert logged["new_values"]["reason"] == body["reason"]
                assert logged["new_values"]["owner_user_id"] == pharmacy["user"]["id"]
                checked(await client.post(BASE + "/auth/support/exit", headers=support), 204)
                checked(await client.get(BASE + "/auth/me", headers=support), 401)
                second = checked(await client.post(route, headers=platform, json=body), 200)
                checked(await client.post(ROOT + "/auth/logout", headers=platform), 204)
                checked(await client.get(BASE + "/auth/me", headers=auth(second)), 401)
            finally:
                await remove_operator(sessions, operator_email)

    asyncio.run(verify())
