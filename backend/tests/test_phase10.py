import asyncio
import hmac
import json
import os
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from app.models import AuditLog, CustomerFamilyMember, Sale, TenantWhatsAppConfig
from app.repository import TenantRepository
from app.search import TypesenseClient
from app.settings import Settings
from app.whatsapp_queue import QUEUE
from app.whatsapp_worker import handle_job
from test_phase2 import BASE, api, auth, checked, signup
from test_phase3 import SearchTransport
from test_phase4 import create_master, purchase_data, rows, stock
from test_platform_admin import ROOT, platform_session

LIVE = os.getenv("PHARMACY_LIVE_TESTS") == "1"
pytestmark = pytest.mark.skipif(
    not LIVE and os.getenv("PHARMACY_AUTH_TESTS") != "1",
    reason="requires PostgreSQL and Redis",
)
APP_SECRET = "phase10-test-app-secret"
VERIFY_TOKEN = "phase10-test-verify-token"
WEBHOOK = BASE + "/webhooks/whatsapp"


class Graph:
    def __init__(self):
        self.sent = []
        self.media = []

    def __call__(self, request):
        assert request.headers["Authorization"].startswith("Bearer phase10-test-access-")
        if request.url.path.endswith("/media"):
            assert b"%PDF-" in request.content and b"application/pdf" in request.content
            self.media.append(request.url.path)
            return httpx.Response(200, json={"id": f"media-{len(self.media)}"})
        assert request.url.path.endswith("/messages")
        body = json.loads(request.content)
        self.sent.append((request.url.path, body))
        return httpx.Response(200, json={"messages": [{"id": f"wamid.sent.{len(self.sent)}"}]})


def config_payload(phone, waba, **fields):
    return {
        "phone_number_id": phone, "waba_id": waba, "access_token": "phase10-test-access-" + phone,
        "verify_token": VERIFY_TOKEN + phone, "is_enabled": True, **fields,
    }


def event(phone, waba, message_id, *, text, sender="919876543222"):
    return {
        "object": "whatsapp_business_account",
        "entry": [{"id": waba, "changes": [{"field": "messages", "value": {
            "metadata": {"phone_number_id": phone},
            "contacts": [{"wa_id": sender, "profile": {"name": "Webhook Patient"}}],
            "messages": [{"id": message_id, "from": sender, "type": "text", "text": {"body": text}}],
        }}]}],
    }


async def post_event(client, payload, *, signed=True):
    raw = json.dumps(payload).encode()
    signature = hmac.digest(APP_SECRET.encode(), raw, "sha256").hex() if signed else "bad"
    return await client.post(WEBHOOK, content=raw, headers={"X-Hub-Signature-256": "sha256=" + signature})


async def prepare_stock(client, headers, brand, invoice):
    item = await create_master(client, headers, "items", {"brand_name": brand})
    supplier = await create_master(client, headers, "suppliers", {"name": "WhatsApp Supplier"})
    purchase = await create_master(client, headers, "purchases", purchase_data(item, supplier, invoice, qty=8))
    return purchase["lines"][0]["batch_id"]


def setup(settings):
    settings.encryption_key = SecretStr(Fernet.generate_key().decode())
    settings.whatsapp_app_secret = SecretStr(APP_SECRET)


def test_webhook_signature_challenge_tenant_search_and_idempotent_order():
    async def verify():
        settings = Settings()
        filters = []

        async def capture_filter(request):
            if request.url.path.endswith("/search"):
                filters.append(request.url.params["filter_by"])

        graph = Graph()
        async with (
            httpx.AsyncClient(base_url="https://graph.facebook.com", transport=httpx.MockTransport(graph)) as graph_http,
            httpx.AsyncClient(
                base_url=settings.typesense_url, transport=None if LIVE else httpx.MockTransport(SearchTransport()),
                headers={"X-TYPESENSE-API-KEY": settings.typesense_api_key.get_secret_value()},
                event_hooks={"request": [capture_filter]},
            ) as search_http,
            api(TypesenseClient(search_http), whatsapp_http=graph_http) as (client, slugs, redis, sessions, settings),
            platform_session(client, sessions) as platform,
        ):
            setup(settings)
            owner, profile = await signup(client, slugs[0])
            outsider, other_profile = await signup(client, slugs[1])
            tenant_id = UUID(profile["tenant"]["id"])
            control = f"{ROOT}/tenants/{tenant_id}"
            other_control = f"{ROOT}/tenants/{other_profile['tenant']['id']}"
            headers = auth(owner)
            stored = checked(await client.put(control + "/whatsapp", json=config_payload("123", "456"), headers=platform), 200)
            assert stored["has_access_token"] and stored["has_verify_token"]
            assert "access_token" not in stored and "verify_token" not in stored
            row, = await rows(sessions, tenant_id, TenantWhatsAppConfig)
            assert row.encrypted_access_token != "phase10-test-access-123"
            assert Fernet(settings.encryption_key.get_secret_value()).decrypt(row.encrypted_access_token).decode() == "phase10-test-access-123"
            assert row.verify_token != VERIFY_TOKEN + "123"
            checked(await client.put(other_control + "/whatsapp", json=config_payload("321", "654"), headers=platform), 200)
            for target in (control, other_control):
                checked(await client.patch(target + "/features", json={"whatsapp_enabled": True}, headers=platform), 200)
            handshake = {"hub.mode": "subscribe", "hub.verify_token": VERIFY_TOKEN + "123",
                         "hub.challenge": "23498765"}
            response = await client.get(WEBHOOK, params=handshake)
            assert response.status_code == 200 and response.text == "23498765"
            checked(await client.get(WEBHOOK, params={**handshake, "hub.verify_token": "wrong"}), 403)

            batch = await prepare_stock(client, headers, "Shared Brand 123", "WA-A")
            await prepare_stock(client, auth(outsider), "Shared Brand 987", "WA-B")
            unique = uuid4().hex
            availability = event("123", "456", f"{unique}-search", text="Availability Shared Brand")
            checked(await post_event(client, availability, signed=False), 403)
            assert not graph.sent
            checked(await post_event(client, availability), 200)
            message = graph.sent[-1][1]["text"]["body"]
            assert "Shared Brand 123" in message and "8 in stock" in message and "15.00" in message
            assert "Shared Brand 987" not in message
            assert filters[-1] == f"tenant_id:={tenant_id}"

            family = event("123", "456", f"{unique}-family", text="Family Ray | Child")
            checked(await post_event(client, family), 200)
            member, = await rows(sessions, tenant_id, CustomerFamilyMember)
            assert member.name == "Ray"

            message_id = f"{unique}-order"
            order = event("123", "456", message_id, text="Order Shared Brand 123 x 2")
            checked(await post_event(client, order), 200)
            assert "draft H-" in graph.sent[-1][1]["text"]["body"]
            first_count = len(graph.sent)
            checked(await post_event(client, order), 200)
            assert 86390 <= await redis.ttl(f"wa:msg:{message_id}") <= 86400
            await redis.delete(f"wa:msg:{message_id}")
            checked(await post_event(client, order), 200)
            assert len(graph.sent) == first_count
            sale, = await rows(sessions, tenant_id, Sale)
            assert (sale.status, sale.source) == ("held", "whatsapp")
            assert await stock(sessions, tenant_id, batch) == 8
            audit = await rows(sessions, tenant_id, AuditLog)
            assert any(row.action == "sale.held" and row.actor_type == "whatsapp_agent" and row.entity_id == sale.id
                       for row in audit)
            checked(await client.patch(control + "/features", json={"whatsapp_enabled": False}, headers=platform), 200)
            quiet = event("123", "456", f"{unique}-disabled", text="Order Shared Brand 123 x 1")
            checked(await post_event(client, quiet), 200)
            assert len(graph.sent) == first_count
            assert len(await rows(sessions, tenant_id, Sale)) == 1
            for suffix in ("search", "family", "order"):
                await redis.delete(f"wa:msg:{unique}-{suffix}")

    asyncio.run(verify())


def test_share_pdf_opt_out_and_redis_invoice_and_payment_reminders():
    async def verify():
        graph = Graph()
        async with (
            httpx.AsyncClient(base_url="https://graph.facebook.com", transport=httpx.MockTransport(graph)) as graph_http,
            httpx.AsyncClient(base_url="http://typesense", transport=httpx.MockTransport(SearchTransport())) as search_http,
            api(TypesenseClient(search_http), whatsapp_http=graph_http) as (client, slugs, redis, sessions, settings),
            platform_session(client, sessions) as platform,
        ):
            setup(settings)
            owner, profile = await signup(client, slugs[0])
            headers = auth(owner)
            tenant_id = UUID(profile["tenant"]["id"])
            control = f"{ROOT}/tenants/{tenant_id}"
            whatsapp = control + "/whatsapp"
            payload = config_payload(
                "789", "987", auto_send_invoice=True, invoice_template="invoice_pdf", payment_due_template="due_notice",
                refill_template="refill_notice", refill_reminder_days=1,
            )
            checked(await client.put(whatsapp, json=payload, headers=platform), 200)
            assert checked(await client.get(f"{BASE}/auth/me", headers=headers), 200)["whatsapp_enabled"] is False
            checked(await client.patch(control + "/features", json={"whatsapp_enabled": True}, headers=platform), 200)
            assert checked(await client.get(f"{BASE}/auth/me", headers=headers), 200)["whatsapp_enabled"] is True
            checked(await client.post(whatsapp + "/test", json={"to": "+919876543333"}, headers=platform), 200)
            assert graph.sent[-1][1]["template"]["name"] == "hello_world"
            batch = await prepare_stock(client, headers, "Invoice Medicine", "WA-C")
            patient = await create_master(client, headers, "customers", {
                "name": "Opted-in Customer", "phone": "+919876543333", "whatsapp_opt_in": True,
            })
            sale = await create_master(client, headers, "sales", {"customer_id": patient["id"],
                                      "lines": [{"batch_id": batch, "qty": 1}]})
            path = f"{BASE}/sales/{sale['id']}/share-whatsapp"
            checked(await client.post(path, headers=headers), 200)
            sent = graph.sent[-1][1]
            assert sent["to"] == "919876543333" and sent["template"]["name"] == "invoice_pdf"
            assert sent["template"]["components"][0]["parameters"][0]["document"]["id"] == "media-1"
            jobs = [raw for raw in await redis.zrange(QUEUE, 0, -1) if json.loads(raw)["tenant_id"] == str(tenant_id)]
            raw, = jobs
            assert json.loads(raw)["kind"] == "invoice"
            await handle_job(redis, sessions, settings, graph_http, raw.decode())
            assert len(graph.media) == 2

            async with sessions() as session, session.begin():
                repo = TenantRepository(session, tenant_id)
                completion = await session.scalar(repo.select(AuditLog).where(
                    AuditLog.action == "sale.completed", AuditLog.entity_id == UUID(sale["id"]),
                ))
                completion.created_at = datetime.now(UTC) - timedelta(days=2)
            queued = checked(await client.post(whatsapp + "/reminders", headers=platform), 202)
            assert queued["queued"] == 2
            assert checked(await client.post(whatsapp + "/reminders", headers=platform), 202)["queued"] == 0
            for raw in await redis.zrange(QUEUE, 0, -1):
                if json.loads(raw)["tenant_id"] == str(tenant_id):
                    await handle_job(redis, sessions, settings, graph_http, raw.decode())
            assert {data["template"]["name"] for _, data in graph.sent[-2:]} == {"refill_notice", "due_notice"}
            checked(await client.put(whatsapp, json={**payload, "is_enabled": False}, headers=platform), 200)
            checked(await client.post(path, headers=headers), 403)
            assert checked(await client.get(f"{BASE}/auth/me", headers=headers), 200)["whatsapp_enabled"] is False
            checked(await client.put(whatsapp, json=payload, headers=platform), 200)
            checked(await client.patch(control + "/features", json={"whatsapp_enabled": False}, headers=platform), 200)
            checked(await client.post(path, headers=headers), 403)
            checked(await client.patch(control + "/features", json={"whatsapp_enabled": True}, headers=platform), 200)

            checked(await client.patch(f"{BASE}/customers/{patient['id']}", headers=headers,
                                       json={"whatsapp_opt_in": False}), 200)
            before = len(graph.sent)
            checked(await client.post(path, headers=headers), 409)
            assert len(graph.sent) == before

    asyncio.run(verify())
