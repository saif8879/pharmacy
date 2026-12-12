import asyncio
import logging
from hashlib import sha256

import httpx
from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger(__name__)
GRAPH_URL = "https://graph.facebook.com/"


class WhatsAppUnavailable(Exception):
    """Credentials or the integration are unavailable."""


class WhatsAppDeliveryError(Exception):
    def __init__(self, *, retryable: bool = False, window_closed: bool = False):
        self.retryable = retryable
        self.window_closed = window_closed


def token_digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def cipher(settings) -> Fernet:
    try:
        return Fernet(settings.encryption_key.get_secret_value())
    except (ValueError, TypeError) as error:
        raise WhatsAppUnavailable("Configure a valid WhatsApp encryption key") from error


def open_access_token(settings, config) -> str:
    try:
        return cipher(settings).decrypt(config.encrypted_access_token.encode()).decode()
    except (InvalidToken, UnicodeError) as error:
        raise WhatsAppUnavailable("WhatsApp credentials are unavailable") from error


class WhatsAppClient:
    def __init__(self, http: httpx.AsyncClient, settings, config):
        self.http = http
        self.path = f"{settings.whatsapp_graph_version}/{config.phone_number_id}"
        self.headers = {"Authorization": f"Bearer {open_access_token(settings, config)}"}
        self.tenant_id = str(config.tenant_id)

    async def _post(self, endpoint: str, **kwargs) -> dict:
        for attempt in range(3):
            try:
                response = await self.http.post(f"{self.path}/{endpoint}", headers=self.headers, **kwargs)
                try:
                    data = response.json()
                except ValueError:
                    data = {}
                if not isinstance(data, dict):
                    data = {}
                error = data.get("error")
                code = error.get("code") if isinstance(error, dict) else None
                if response.is_success:
                    logger.info("whatsapp_graph_accepted", extra={"fields": {
                        "tenant_id": self.tenant_id, "operation": endpoint, "status_code": response.status_code,
                    }})
                    return data
                # Rate limits and rejected connections can be retried without replaying an accepted message.
                retryable = response.status_code == 429 or (
                    endpoint == "media" and response.status_code >= 500
                )
                logger.warning("whatsapp_graph_rejected", extra={"fields": {
                    "tenant_id": self.tenant_id, "operation": endpoint, "status_code": response.status_code,
                    "graph_error_code": code if isinstance(code, int) else None,
                }})
                if not retryable or attempt == 2:
                    raise WhatsAppDeliveryError(retryable=retryable, window_closed=code == 131047)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as error:
                if attempt == 2:
                    raise WhatsAppDeliveryError(retryable=True) from error
            except httpx.RequestError as error:
                # A lost response can mean Meta accepted the message.
                raise WhatsAppDeliveryError() from error
            await asyncio.sleep(0.25 * 2**attempt)
        raise WhatsAppDeliveryError()

    async def message(self, to: str, message_type: str, content: dict) -> str:
        data = await self._post("messages", json={
            "messaging_product": "whatsapp", "recipient_type": "individual",
            "to": to, "type": message_type, message_type: content,
        })
        messages = data.get("messages")
        if not isinstance(messages, list) or not messages or not isinstance(messages[0], dict):
            raise WhatsAppDeliveryError()
        message_id = messages[0].get("id")
        if not isinstance(message_id, str) or not message_id:
            raise WhatsAppDeliveryError()
        return message_id

    async def template(self, to, name, language, *, components=None):
        template = {"name": name, "language": {"code": language}}
        if components:
            template["components"] = components
        return await self.message(to, "template", template)

    async def upload_pdf(self, filename, document):
        data = await self._post("media", data={"messaging_product": "whatsapp", "type": "application/pdf"},
                                files={"file": (filename, document, "application/pdf")})
        media_id = data.get("id")
        if not isinstance(media_id, str) or not media_id:
            raise WhatsAppDeliveryError()
        return media_id
