import asyncio
import logging
from contextlib import AsyncExitStack, asynccontextmanager

import httpx
from fastapi import FastAPI, Request, Response
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.search import TypesenseClient
from app.settings import Settings

logger = logging.getLogger(__name__)


async def postgres_healthy(engine) -> bool:
    async with engine.connect() as connection:
        return await connection.scalar(text("SELECT 1")) == 1


async def check_service(name, probe) -> str:
    try:
        async with asyncio.timeout(3):
            if await probe():
                return "healthy"
    except Exception as error:
        logger.warning("%s health check failed (%s)", name, type(error).__name__)
    return "unhealthy"


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        config = settings or Settings()
        async with AsyncExitStack() as stack:
            engine = create_async_engine(config.database_url, pool_pre_ping=True)
            stack.push_async_callback(engine.dispose)
            redis = Redis.from_url(config.redis_url, socket_timeout=2)
            stack.push_async_callback(redis.aclose)
            http = await stack.enter_async_context(
                httpx.AsyncClient(
                    base_url=config.typesense_url,
                    headers={"X-TYPESENSE-API-KEY": config.typesense_api_key.get_secret_value()},
                    timeout=2,
                )
            )
            typesense = TypesenseClient(http)
            await typesense.initialize()
            app.state.engine = engine
            app.state.redis = redis
            app.state.typesense = typesense
            yield

    app = FastAPI(title="Pharmacy Cloud", lifespan=lifespan)

    @app.get("/api/v1/health")
    async def health(request: Request, response: Response):
        state = request.app.state
        postgres, redis, typesense = await asyncio.gather(
            check_service("postgres", lambda: postgres_healthy(state.engine)),
            check_service("redis", state.redis.ping),
            check_service("typesense", state.typesense.healthy),
        )
        services = {"postgres": postgres, "redis": redis, "typesense": typesense}
        healthy = all(status == "healthy" for status in services.values())
        response.status_code = 200 if healthy else 503
        return {"status": "healthy" if healthy else "unhealthy", "services": services}

    return app
