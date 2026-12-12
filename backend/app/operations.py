import json
import logging
import sys
from datetime import UTC, datetime
from time import perf_counter
from uuid import uuid4

import sentry_sdk
from fastapi import HTTPException
from redis.exceptions import RedisError
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.security import decode_token

logger = logging.getLogger(__name__)
RATE_LIMIT_SCRIPT = """
local clock = redis.call('TIME')
local now = clock[1] * 1000 + math.floor(clock[2] / 1000)
local window = tonumber(ARGV[1])
local maximum = tonumber(ARGV[2])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - window)
if redis.call('ZCARD', KEYS[1]) >= maximum then
    local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
    return math.max(1, math.ceil((oldest[2] + window - now) / 1000))
end
redis.call('ZADD', KEYS[1], now, ARGV[3])
redis.call('PEXPIRE', KEYS[1], window)
return 0
"""


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        fields = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "message": record.getMessage(),
            **getattr(record, "fields", {}),
        }
        return json.dumps(fields, ensure_ascii=True)


def configure_logging():
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    application = logging.getLogger("app")
    application.handlers[:] = [handler]
    application.setLevel(logging.INFO)
    application.propagate = False


def scrub_error_event(event, hint):
    for field in ("request", "user", "breadcrumbs", "extra", "logentry", "message"):
        event.pop(field, None)
    for exception in event.get("exception", {}).get("values", []):
        exception.pop("value", None)
    return event


def start_error_tracking(config):
    dsn = config.sentry_dsn.get_secret_value()
    if dsn:
        sentry_sdk.init(
            dsn=dsn, environment=config.app_env, send_default_pii=False, default_integrations=False,
            auto_enabling_integrations=False,
            max_request_body_size="never", include_local_variables=False, include_source_context=False,
            before_send=scrub_error_event,
        )


def limit_bucket(scope, config):
    path = scope["path"].rstrip("/")
    client = scope.get("client")
    address = client[0] if client else "unknown"
    if path == "/api/v1/super-admin/auth/login" and scope["method"] == "POST":
        return f"platform-login:ip:{address}", config.rate_limit_login
    if path in {"/api/v1/auth/login", "/api/v1/auth/signup"} and scope["method"] == "POST":
        action = path.rsplit("/", 1)[-1]
        maximum = config.rate_limit_login if action == "login" else config.rate_limit_signup
        return f"{action}:ip:{address}", maximum

    header = Headers(scope=scope).get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() == "bearer" and len(token) <= 4096:
        try:
            claims = decode_token(token, "access", config)
        except HTTPException:
            pass
        else:
            return f"api:user:{claims.tenant_id}:{claims.sub}", config.rate_limit_api
    return f"api:ip:{address}", config.rate_limit_api


async def rate_limit(scope, state, request_id):
    path = scope["path"].rstrip("/")
    if scope["method"] == "OPTIONS" or path in {"/api/v1/health", "/api/v1/ready"}:
        return None
    if not path.startswith("/api/"):
        return None
    if path == "/api/v1/webhooks/whatsapp" and scope["method"] == "POST":
        # Signed callbacks can carry bursts for many tenants from one Meta address.
        return None
    config = state.config
    bucket, maximum = limit_bucket(scope, config)
    try:
        retry = await state.redis.eval(
            RATE_LIMIT_SCRIPT, 1, f"rate-limit:v1:{bucket}", config.rate_limit_window_seconds * 1000,
            maximum, request_id,
        )
    except RedisError:
        logger.warning("rate_limit_store_unavailable", extra={"fields": {"request_id": request_id}})
        if config.app_env == "production":
            return JSONResponse({"detail": "Service temporarily unavailable"}, status_code=503,
                                headers={"Retry-After": "5", "Cache-Control": "no-store"})
        return None
    if retry:
        return JSONResponse({"detail": "Too many requests"}, status_code=429,
                            headers={"Retry-After": str(retry), "Cache-Control": "no-store"})
    return None


class OperationalMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = perf_counter()
        context = scope.setdefault("state", {})
        request_id = context["request_id"] = uuid4().hex
        status = None

        async def send_with_metadata(message: Message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
                if scope["path"].startswith("/api/"):
                    headers["Cache-Control"] = "no-store"
            await send(message)

        state = scope["app"].state
        try:
            # Endpoints and ASGI test transports share the same application state.
            rejected = await rate_limit(scope, state, request_id)
            if rejected:
                await rejected(scope, receive, send_with_metadata)
            else:
                await self.app(scope, receive, send_with_metadata)
        except Exception as error:
            logger.error("request_failed", extra={"fields": {"request_id": request_id, "error_type": type(error).__name__}})
            if state.config.sentry_dsn.get_secret_value():
                with sentry_sdk.new_scope() as error_scope:
                    error_scope.set_tag("request_id", request_id)
                    sentry_sdk.capture_exception(error)
            if status is not None:
                # HTTP status and headers have been sent. Abort the stream without logging raw exception data.
                raise RuntimeError("Response stream failed") from None
            await JSONResponse({"detail": "Internal server error"}, status_code=500)(scope, receive, send_with_metadata)
        finally:
            route = scope.get("route")
            logger.info("request_completed", extra={"fields": {
                "request_id": request_id, "tenant_id": context.get("tenant_id"), "user_id": context.get("user_id"),
                "method": scope["method"], "path": getattr(route, "path", None) or scope["path"],
                "status_code": status if status is not None else 500,
                "duration_ms": round((perf_counter() - started) * 1000, 2),
            }})
