import hmac
import json

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy.dialects.postgresql import insert

from app.dependencies import Session
from app.wa_core import now, seal
from app.wa_models import Account, Event
from app.whatsapp_client import token_digest

router = APIRouter(prefix="/api/v1/webhooks/whatsapp", tags=["Central WhatsApp webhook"])


@router.get("", response_class=PlainTextResponse)
async def verify(session: Session, mode: str = Query("", alias="hub.mode"),
                 token: str = Query("", alias="hub.verify_token"), challenge: str = Query("", alias="hub.challenge")):
    account = await session.get(Account, 1)
    if (not account or mode != "subscribe" or not challenge or not token
            or not hmac.compare_digest(account.verify_token, token_digest(token))):
        raise HTTPException(403, "Webhook verification failed")
    account.verified_at = now()
    await session.commit()
    return challenge


def events(payload, account):
    if payload.get("object") != "whatsapp_business_account":
        return
    for entry in payload.get("entry", []):
        if entry.get("id") != account.waba_id:
            continue
        for change in entry.get("changes", []):
            value = change.get("value", {})
            if change.get("field") != "messages" or value.get("metadata", {}).get("phone_number_id") != account.phone_number_id:
                continue
            for group in ("messages", "statuses"):
                for row in value.get(group, []):
                    identifier = row.get("id")
                    kind = "incoming" if group == "messages" else row.get("status")
                    if not isinstance(identifier, str) or not 0 < len(identifier) <= 255:
                        continue
                    if kind not in ("incoming", "sent", "delivered", "read", "failed"):
                        continue
                    extra = "" if group == "messages" else json.dumps(row.get("pricing", {}), sort_keys=True)
                    yield identifier, kind, token_digest(f"{account.phone_number_id}:{identifier}:{kind}:{extra}"), row


@router.post("")
async def receive(request: Request, session: Session, x_hub_signature_256: str = Header("")):
    settings = request.app.state.config
    secret = settings.whatsapp_app_secret.get_secret_value()
    if not secret:
        raise HTTPException(503, "WhatsApp is not configured")
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > 1024 * 1024:
            raise HTTPException(413, "Webhook too large")
    expected = "sha256=" + hmac.digest(secret.encode(), raw, "sha256").hex()
    if not x_hub_signature_256.isascii() or not hmac.compare_digest(x_hub_signature_256, expected):
        raise HTTPException(403, "Invalid webhook signature")
    account = await session.get(Account, 1)
    if not account:
        raise HTTPException(503, "Central sender not configured")
    try:
        rows = [dict(key=key, wamid=identifier, event=kind, payload=seal(settings, json.dumps(row)))
                for identifier, kind, key, row in events(json.loads(raw), account)]
    except (ValueError, TypeError, AttributeError) as error:
        raise HTTPException(400, "Invalid webhook payload") from error
    if rows:
        for start in range(0, len(rows), 500):
            await session.execute(insert(Event).values(rows[start:start + 500]).on_conflict_do_nothing(index_elements=["key"]))
        if not account.last_event or (now() - account.last_event).total_seconds() > 60:
            account.last_event = now()
        await session.commit()
    return {"status": "received"}
