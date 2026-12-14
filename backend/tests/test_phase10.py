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

from app.search import TypesenseClient
from app.settings import Settings
from app.whatsapp_worker import process_event, process_send
from test_phase2 import BASE, api, auth, checked, signup
from test_phase3 import SearchTransport
from test_phase4 import create_master, purchase_data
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
        if request.url.path.endswith("/phone_numbers"):
            return httpx.Response(200, json={"data": [{"id": "123", "display_phone_number": "+91 90000 00001"}]})
        if request.url.path.endswith("/message_templates"):
            return httpx.Response(200, json={"data": [{
                "name": "support_reply", "category": "UTILITY", "language": "en_US", "status": "APPROVED",
                "components": [{"type": "BODY", "text": "Thank you for contacting us."}],
            }]})
        assert request.url.path.endswith("/messages")
        assert "/123/messages" in request.url.path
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
            "messages": [{"id": message_id, "timestamp": str(int(datetime.now(UTC).timestamp())), "from": sender, "type": "text", "text": {"body": text}}],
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



def test_central_routing_consent_staff_and_billing(monkeypatch):
    from sqlalchemy import select, text
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.models import Base
    from app.wa_models import Conversation, Message
    from test_phase2 import staff_create, PASSWORD

    async def verify():
        settings = Settings()
        schema = "wa_test_" + uuid4().hex
        engine = create_async_engine(settings.database_url, connect_args={"server_settings": {"search_path": schema}})
        try:
            async with engine.begin() as connection:
                await connection.execute(text(f"CREATE SCHEMA {schema}"))
                await connection.run_sync(Base.metadata.create_all)
            monkeypatch.setattr("test_phase2.create_async_engine", lambda *_: engine)
            graph = Graph()
            async with (
                httpx.AsyncClient(base_url="https://graph.facebook.com", transport=httpx.MockTransport(graph)) as http,
                httpx.AsyncClient(base_url="http://typesense", transport=httpx.MockTransport(SearchTransport())) as search,
                api(TypesenseClient(search), whatsapp_http=http) as (client, slugs, redis, sessions, config),
                platform_session(client, sessions) as platform,
            ):
                setup(config)
                wa = ROOT + "/whatsapp"
                url = BASE + "/whatsapp"
                owners, customers, profiles = [], [], []
                for i, name in enumerate(("matunga", "andheri")):
                    slugs[i] = name + "-" + uuid4().hex[:12]
                    tokens, profile = await signup(client, slugs[i])
                    profiles.append(profile)
                    owners.append(auth(tokens))
                    checked(await client.patch(ROOT + "/tenants/" + profile["tenant"]["id"] + "/features",
                                               headers=platform, json={"whatsapp_enabled": True}), 200)
                    customers.append(await create_master(client, owners[i], "customers",
                                                         {"name": "Rahul", "phone": "9876543222"}))
                    if i == 0:
                        first_tokens = tokens
                a, b = owners
                other = checked(await staff_create(client, first_tokens, profiles[0]["active_branch_id"], "pharmacist"), 201)
                staff = auth(checked(await client.post(BASE + "/auth/login", json={
                    "pharmcode": slugs[0], "email": other["email"], "password": PASSWORD,
                }), 200))
                payload = config_payload("123", "456", display_phone="+919000000001", policy={"per_second": 50})
                saved = checked(await client.put(wa, headers=platform, json=payload), 200)
                assert "access_token" not in saved and "verify_token" not in saved
                checked(await client.put(wa, headers=platform, json={**payload, "phone_number_id": "456"}), 409)
                checked(await client.get(wa, headers=a), 403)
                handshake = {"hub.mode": "subscribe", "hub.verify_token": VERIFY_TOKEN + "123", "hub.challenge": "check"}
                assert (await client.get(WEBHOOK, params=handshake)).text == "check"
                checked(await client.get(WEBHOOK, params={**handshake, "hub.verify_token": "wrong"}), 403)
                checked(await client.post(wa + "/sync", headers=platform), 200)
                template = checked(await client.get(wa, headers=platform), 200)["templates"][0]
                checked(await client.put(wa + "/templates/" + template["id"], headers=platform, json={"purpose": "service"}), 200)
                rate = {"market": "IN", "currency": "INR", "category": "utility", "effective": "2026-10-01",
                        "price": "0.123", "tax": 18, "source": "https://developers.facebook.com/test-rate"}
                checked(await client.post(wa + "/rates", headers=platform, json=[rate]), 200)
                checked(await post_event(client, event("123", "456", "bad", text="Hi"), signed=False), 403)
                checked(await post_event(client, event("321", "456", "wrong", text="Hi")), 200)
                assert not await process_event(sessions, config)

                async def receive(body):
                    webhook = event("123", "456", uuid4().hex, text=body)
                    for _ in range(2):
                        checked(await post_event(client, webhook), 200)
                    assert await process_event(sessions, config)
                    assert not await process_event(sessions, config)
                    while await process_send(sessions, config, http, redis):
                        pass

                async def link(index, proof=""):
                    href = url + "/customers/" + customers[index]["id"]
                    checked(await client.put(href, headers=owners[index], json={"consent": True, "service": True}), 200)
                    challenge = checked(await client.post(href + "/verify", headers=owners[index]), 200)
                    await receive(challenge["command"] + proof)
                    record = checked(await client.get(href, headers=owners[index]), 200)
                    assert record["verified"]
                    return record["person_id"], challenge["personal_key"]

                person, proof = await link(0)
                await receive("Hi")
                inbox = url + "/inbox"
                match, = checked(await client.get(inbox, headers=a), 200)["items"]
                assert match["person_id"] == person and match["name"] == "Rahul"
                path = inbox + "/" + match["id"]
                checked(await client.get(path, headers=b), 404)
                checked(await client.patch(path, headers=a, json={"action": "assign", "staff_id": other["id"]}), 200)
                reply = {"request_id": str(uuid4()), "text": "Hello, how can I help?"}
                checked(await client.post(path, headers=a, json=reply), 403)
                checked(await client.post(path, headers=staff, json={**reply, "text": "Order medication"}), 422)
                checked(await client.post(path, headers=staff, json=reply), 202)
                assert checked(await client.post(path, headers=staff, json=reply), 202)["status"] == "duplicate"
                assert await process_send(sessions, config, http, redis)
                assert graph.sent[-1][1]["text"]["body"] == reply["text"]
                assert graph.sent[-1][1]["to"] == "919876543222"
                async with sessions.begin() as session:
                    conv = await session.get(Conversation, UUID(match["id"]))
                    conv.last_in = datetime.now(UTC) - timedelta(hours=25)
                checked(await client.post(path, headers=staff, json=reply), 409)
                result = checked(await client.post(path, headers=staff, json={
                    "request_id": str(uuid4()), "template_id": template["id"],
                }), 202)
                assert await process_send(sessions, config, http, redis)
                async with sessions() as session:
                    sent = await session.get(Message, UUID(result["id"]))
                    identifier = sent.wamid
                    assert identifier and sent.estimate is None
                async def status(identifier, state, category, typ):
                    payload = event("123", "456", "test", text="")
                    value = payload["entry"][0]["changes"][0]["value"]
                    value.pop("messages")
                    value["statuses"] = [{"id": identifier, "status": state, "timestamp": str(int(datetime.now(UTC).timestamp())),
                                          "pricing": {"type": typ, "category": category}}]
                    checked(await post_event(client, payload), 200)
                    checked(await post_event(client, payload), 200)
                    assert await process_event(sessions, config)
                    assert not await process_event(sessions, config)
                await status(identifier, "delivered", "utility", "regular")
                await status(identifier, "read", "utility", "regular")
                await status("wamid.sent.1", "failed", "service", "regular")
                await status("wamid.sent.2", "delivered", "service", "free_customer_service")
                checked(await client.post(wa + "/reconcile", json=[
                    {"wamid": identifier, "invoice": "QA", "actual": "0.12", "tax": "0.0216"},
                ], headers=platform), 200)
                report = checked(await client.get(wa + "/usage", headers=platform), 200)
                assert report["total"]["delivered"] == 2 and report["total"]["failed"] == 1
                assert report["free_used"] == 1 and report["total"]["estimate"] == 0.123
                assert report["total"]["actual"] == 0.12
                assert any(group["tenant_id"] == profiles[0]["tenant"]["id"] and group["category"] == "utility"
                           and group["delivered"] == 1 for group in report["groups"])
                if os.getenv("PHARMACY_WA_BROWSER") == "1":
                    from wa_browser import browser_check
                    await receive("Hello")
                    checked(await client.patch(path, headers=a, json={"action": "close"}), 200)
                    await receive("Hello again")
                    await browser_check(client, sessions, slugs[0])
                    assert await process_send(sessions, config, http, redis)
                    assert graph.sent[-1][1]["text"]["body"] == "Hello, how can we help?"
                    checked(await client.patch(path, headers=a, json={"action": "assign", "staff_id": other["id"]}), 200)
                second, _ = await link(1, " " + proof)
                assert second == person
                await receive("Hi again")
                assert checked(await client.get(inbox, headers=b), 200)["total"] == 1
                await receive("SWITCH")
                await receive("Private unassigned question")
                assert "Private unassigned" not in (await client.get(path, headers=a)).text
                await receive("PREFER " + slugs[0])
                await receive("CONFIRM")
                await receive("Order sample x 2")
                assert checked(await client.get(BASE + "/sales/held", headers=a), 200)["total"] == 0
                assert "Order sample" in (await client.get(path, headers=a)).text
                checked(await client.post(path, headers=staff, json={"request_id": str(uuid4()), "text": "Yes available"}), 422)
                # A sale queues a static notice only after the configured purpose,
                # explicit consent and reviewed template are all present.
                payload["policy"]["purposes"] = ["service", "routing", "receipt"]
                settings_update = {k: v for k, v in payload.items() if k not in {"access_token", "verify_token"}}
                checked(await client.put(wa, headers=platform, json=settings_update), 200)
                checked(await client.put(wa + "/templates/" + template["id"], headers=platform,
                                         json={"purpose": "receipt"}), 200)
                preferences = url + "/customers/" + customers[0]["id"]
                choices = {"consent": True, "receipt": True, "service": True}
                checked(await client.put(preferences, headers=a, json=choices), 200)
                batch = await prepare_stock(client, a, "Private product", "QA-1")
                body = {"customer_id": customers[0]["id"], "lines": [{"batch_id": batch, "qty": 1}]}
                before = len(graph.sent)
                await create_master(client, a, "sales", body)
                assert len(graph.sent) == before
                assert await process_send(sessions, config, http, redis)
                assert len(graph.sent) == before + 1 and graph.sent[-1][1]["type"] == "template"
                assert "Private product" not in str(graph.sent)
                await create_master(client, a, "sales", body)
                checked(await client.put(preferences, headers=a, json={**choices, "paused": True}), 200)
                assert await process_send(sessions, config, http, redis)
                assert len(graph.sent) == before + 1
                await receive("STOP")
                checked(await client.post(path, headers=staff, json=reply), 409)
                await receive("START")
                checked(await client.post(path, headers=staff, json=reply), 409)
                async with sessions() as session:
                    stored = list(await session.scalars(select(Message)))
                    assert all("Order sample" not in str(m.content) for m in stored)
                # Approving deletion detaches only one pharmacy and redacts that thread.
                case = checked(await client.post(preferences + "/privacy", headers=a, json={"kind": "deletion"}), 200)
                checked(await client.post(wa + "/privacy/" + case["id"], headers=platform, json={"decision": "approve"}), 200)
                assert "Order sample" not in (await client.get(path, headers=a)).text
                assert checked(await client.get(preferences, headers=a), 200)["person_id"] != person
                assert checked(await client.get(url + "/customers/" + customers[1]["id"], headers=b), 200)["person_id"] == person
                # A separate family member must prove intent on every question.
                separate, separate_key = await link(0, " NEW")
                assert separate != person
                await receive("Unassigned private message")
                assert "Unassigned private message" not in (await client.get(path, headers=a)).text
                await receive(f"USE {slugs[0]} {separate_key} Separate family question")
                thread = (await client.get(path, headers=a)).text
                assert "Separate family question" in thread and separate_key not in thread
                checked(await client.patch(BASE + "/customers/" + customers[0]["id"],
                                           headers=a, json={"phone": "+919654321000"}), 200)
                assert not checked(await client.get(preferences, headers=a), 200)["verified"]
                assert "Separate family question" not in (await client.get(path, headers=a)).text
                # Exercise bulk webhook insertion, deduplication and concurrent consumers.
                bulk = event("123", "456", "bulk", text="Hi")
                value = bulk["entry"][0]["changes"][0]["value"]
                value["messages"] = [{**value["messages"][0], "id": f"bulk-{i}"} for i in range(1000)]
                checked(await post_event(client, bulk), 200)
                checked(await post_event(client, bulk), 200)
                from app.wa_models import Event
                from sqlalchemy import func
                async with sessions() as session:
                    assert await session.scalar(select(func.count()).select_from(Event).where(Event.wamid.like("bulk-%"))) == 1000
                assert all(await asyncio.gather(*(process_event(sessions, config) for _ in range(5))))
        finally:
            async with engine.begin() as connection:
                await connection.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            await engine.dispose()
    asyncio.run(verify())


def test_shared_service_threshold_and_restricted_language():
    from app.wa_core import classify, safe_template
    assert safe_template('Your receipt is ready.', 'receipt')
    assert not safe_template('Your insulin is ready.', 'receipt')
    assert not safe_template('Your receipt is ready.', 'service')
    from app.wa_pricing import service_free
    assert service_free({}, 999) and not service_free({}, 1000)
    assert not service_free({"type": "regular"}, 0)
    assert service_free({"type": "free_entry_point"}, 5000)
    for value in ("Order", "Prescription", "OTC", "Refill", "Dolo 650", "Diabetes", "Offer"):
        assert classify(value) != "service"
