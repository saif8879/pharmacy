import asyncio
import json
import logging
import os
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import ConnectionError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.main import create_app
from app.operations import JsonFormatter, scrub_error_event
from app.settings import Settings

SECRETS = {
    "jwt_secret": "an-isolated-test-secret-more-than-32-characters",
    "postgres_password": "test-postgres",
    "typesense_api_key": "test-typesense",
}


def production(**options):
    return Settings(**SECRETS, app_env="production", **options)


def test_database_url_normalizes_async_driver_and_ssl_without_leaking_credentials(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://owner:db%40secret@db.example.test/pharmacy?sslmode=require")
    config = Settings(**SECRETS)
    assert config.database_url.drivername == "postgresql+asyncpg"
    assert config.database_url.password == "db@secret"
    assert config.database_url.query == {"ssl": "require"}
    assert "db@secret" not in repr(config)

    monkeypatch.setenv("DATABASE_URL", "sqlite:///db-secret")
    with pytest.raises(ValidationError) as error:
        Settings(**SECRETS)
    assert "db-secret" not in str(error.value)


@pytest.mark.parametrize("origins", [None, [], ["*"], ["http://example.test"], ["https://example.test/path"],
                                     ["https://user:secret@example.test"]])
def test_production_origin_validation(origins):
    with pytest.raises(ValidationError) as error:
        production(allowed_origins=origins)
    assert "user:secret" not in str(error.value)


def test_cors_probes_and_sanitized_error_logging(caplog):
    async def verify():
        app = create_app(production(allowed_origins=["https://pharmacy.example.test"]))
        app.state.engine = None

        class Down:
            async def ping(self):
                raise ConnectionError("private connection string")

            async def healthy(self):
                return False

        app.state.redis = app.state.typesense = Down()

        @app.get("/test-error")
        async def broken_endpoint():
            raise RuntimeError("password=never-return-this")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="https://example.test") as client:
            allowed = "https://pharmacy.example.test"
            preflight = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "authorization"}
            for origin, status in ((allowed, 200), ("https://other.example.test", 400)):
                response = await client.options("/api/v1/auth/login", headers={**preflight, "Origin": origin})
                assert response.status_code == status
                assert response.headers.get("access-control-allow-origin") == (allowed if status == 200 else None)
            assert (await client.get("/api/v1/health")).status_code == 200
            response = await client.get("/api/v1/ready")
            assert response.status_code == 503 and response.json()["services"]["redis"] == "unhealthy"
            assert "private connection string" not in response.text
            error = await client.get("/test-error?password=never-log-this", headers={"Origin": allowed})
            assert error.status_code == 500 and error.json() == {"detail": "Internal server error"}
            assert error.headers["access-control-allow-origin"] == allowed
            assert len(error.headers["X-Request-ID"]) == 32
            assert (await client.get("/docs")).status_code == 404
            return error.headers["X-Request-ID"]

    with caplog.at_level(logging.INFO, logger="app"):
        request_id = asyncio.run(verify())
    record = next(record for record in caplog.records if record.message == "request_completed"
                  and record.fields["request_id"] == request_id)
    payload = json.loads(JsonFormatter().format(record))
    assert payload["path"] == "/test-error" and payload["status_code"] == 500
    assert payload["duration_ms"] >= 0 and payload["tenant_id"] is None and payload["user_id"] is None
    assert "never-return-this" not in caplog.text and "never-log-this" not in caplog.text
    event = scrub_error_event({"request": {"data": "secret"}, "exception": {"values": [
        {"type": "RuntimeError", "value": "secret"},
    ]}}, {})
    assert event == {"exception": {"values": [{"type": "RuntimeError"}]}}


def test_production_rate_limit_fails_closed_if_redis_is_unavailable():
    async def verify():
        app = create_app(production(allowed_origins=["https://pharmacy.example.test"]))

        class Down:
            async def eval(self, *args):
                raise ConnectionError("private connection string")

        app.state.redis = Down()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="https://example.test") as client:
            response = await client.post("/api/v1/auth/login", json={})
            assert response.status_code == 503
            assert response.headers["Retry-After"] == "5"
            assert "private connection string" not in response.text

    asyncio.run(verify())


@pytest.mark.skipif(
    os.getenv("PHARMACY_LIVE_TESTS") != "1" and os.getenv("PHARMACY_AUTH_TESTS") != "1",
    reason="requires live Redis",
)
def test_redis_sliding_windows_are_atomic_and_separate():
    async def verify():
        config = Settings(**SECRETS, rate_limit_login=2, rate_limit_signup=1, rate_limit_api=3)
        app = create_app(config)
        source = "fd09::" + uuid4().hex[:4] + ":" + uuid4().hex[:4]
        redis = Redis.from_url(config.redis_url)
        app.state.redis = redis
        app.state.sessions = async_sessionmaker()
        try:
            async with AsyncClient(transport=ASGITransport(app=app, client=(source, 1)),
                                   base_url="http://test") as client:
                replies = await asyncio.gather(*[
                    client.post("/api/v1/auth/login", json={}, headers={"X-Forwarded-For": f"192.0.2.{index}"})
                    for index in range(10)
                ])
                assert sorted(response.status_code for response in replies) == [422] * 2 + [429] * 8
                assert all(0 < int(reply.headers["Retry-After"]) <= 60 for reply in replies if reply.status_code == 429)
                assert (await client.post("/api/v1/auth/signup", json={})).status_code == 422
                assert (await client.post("/api/v1/auth/signup", json={})).status_code == 429
                for _ in range(3):
                    assert (await client.get("/api/v1/unknown")).status_code == 404
                assert (await client.get("/api/v1/unknown")).status_code == 429
                assert (await client.get("/api/v1/health")).status_code == 200
                key = f"rate-limit:v1:login:ip:{source}"
                entries = await redis.zrange(key, 0, -1, withscores=True)
                oldest, score = entries[0]
                await redis.zadd(key, {oldest: score - 61_000})
                assert (await client.post("/api/v1/auth/login", json={})).status_code == 422
                assert not await redis.zscore(key, oldest)
        finally:
            await redis.delete(*(f"rate-limit:v1:{kind}:ip:{source}" for kind in ("login", "signup", "api")))
            await redis.aclose()

    asyncio.run(verify())
