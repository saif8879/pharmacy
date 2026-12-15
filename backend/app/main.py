import asyncio
import logging
from contextlib import AsyncExitStack, asynccontextmanager

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.admin import router as admin_router
from app.auth import router as auth_router
from app.barcode_labels import router as barcode_labels_router
from app.custom_fields import router as custom_fields_router
from app.customer_accounts import router as accounts_router
from app.customer_families import router as customer_families_router
from app.dashboard import router as dashboard_router
from app.exports import router as exports_router
from app.finance import router as finance_router
from app.family import router as family_router
from app.family_reports import router as family_reports_router
from app.imports import router as imports_router
from app.inventory import router as inventory_router
from app.masters import router as masters_router
from app.notifications import router as notifications_router
from app.operations import OperationalMiddleware, configure_logging, start_error_tracking
from app.purchases import router as purchases_router
from app.platform_admin import router as platform_admin_router
from app.platform_security import bootstrap_platform_admin
from app.reorder import router as reorder_router
from app.reports import router as reports_router
from app.sales import router as sales_router
from app.search import TypesenseClient
from app.search_routes import router as search_router
from app.settings import Settings
from app.wa_inbox import router as inbox_router
from app.whatsapp import counter_router, router as whatsapp_router
from app.whatsapp_client import GRAPH_URL
from app.whatsapp_delivery import router as whatsapp_delivery_router
from app.whatsapp_settings import router as whatsapp_settings_router
from app.whatsapp_settings import legacy_router as legacy_whatsapp_settings_router
from app.whatsapp_webhook import router as whatsapp_webhook_router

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
    config = settings or Settings()
    production = config.app_env == "production"

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if production:
            configure_logging()
        start_error_tracking(config)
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
            app.state.sessions = async_sessionmaker(engine, expire_on_commit=False)
            await bootstrap_platform_admin(app.state.sessions, config)
            app.state.redis = redis
            app.state.typesense = typesense
            app.state.whatsapp_http = await stack.enter_async_context(httpx.AsyncClient(base_url=GRAPH_URL, timeout=10))
            yield

    app = FastAPI(
        title="Pharmacy Cloud", lifespan=lifespan, docs_url=None if production else "/docs",
        redoc_url=None if production else "/redoc", openapi_url=None if production else "/openapi.json",
    )
    app.state.config = config
    app.add_middleware(OperationalMiddleware)
    app.add_middleware(
        CORSMiddleware, allow_origins=config.allowed_origins, allow_methods=["GET", "POST", "PATCH", "DELETE", "PUT"],
        allow_headers=["Authorization", "Content-Type", "X-Branch-ID"], expose_headers=["X-Request-ID", "Retry-After"],
    )
    app.include_router(auth_router)
    app.include_router(admin_router)
    app.include_router(platform_admin_router)
    app.include_router(custom_fields_router)
    app.include_router(accounts_router)
    app.include_router(customer_families_router)
    app.include_router(masters_router)
    app.include_router(search_router)
    app.include_router(purchases_router)
    app.include_router(inventory_router)
    app.include_router(imports_router)
    app.include_router(reorder_router)
    app.include_router(barcode_labels_router)
    app.include_router(notifications_router)
    app.include_router(sales_router)
    app.include_router(finance_router)
    app.include_router(family_router)
    app.include_router(family_reports_router)
    app.include_router(dashboard_router)
    app.include_router(reports_router)
    app.include_router(exports_router)
    app.include_router(inbox_router)
    app.include_router(counter_router)
    app.include_router(whatsapp_router)
    app.include_router(whatsapp_settings_router)
    app.include_router(legacy_whatsapp_settings_router)
    app.include_router(whatsapp_webhook_router)
    app.include_router(whatsapp_delivery_router)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
        # Validation errors can include the raw request values, including credentials.
        detail = [
            {"type": issue["type"], "loc": issue["loc"], "msg": "Invalid value" if production else issue["msg"]}
            for issue in error.errors()
        ]
        return JSONResponse(status_code=422, content={"detail": detail})

    @app.get("/api/v1/health")
    async def health():
        return {"status": "healthy"}

    @app.get("/api/v1/ready")
    async def ready(request: Request, response: Response):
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
