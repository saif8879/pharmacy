import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL, make_url
from sqlalchemy.exc import ArgumentError


class Settings(BaseSettings):
    model_config = SettingsConfigDict(hide_input_in_errors=True)

    app_env: Literal["development", "production"] = "development"
    allowed_origins: list[str] | None = None
    sentry_dsn: SecretStr = SecretStr("")
    platform_admin_email: str = ""
    platform_admin_password_hash: SecretStr = SecretStr("")
    encryption_key: SecretStr = SecretStr("")
    whatsapp_app_secret: SecretStr = SecretStr("")
    whatsapp_graph_version: str = Field(default="v27.0", pattern=r"^v[0-9]+\.[0-9]+$")
    rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    rate_limit_api: int = Field(default=240, ge=1)
    rate_limit_login: int = Field(default=12, ge=1)
    rate_limit_signup: int = Field(default=5, ge=1)
    postgres_host: str = "postgres"
    postgres_port: int = 5432
    postgres_db: str = "pharmacy"
    postgres_user: str = "pharmacy"
    postgres_password: SecretStr = SecretStr("")
    database_url_override: SecretStr = Field(default=SecretStr(""), validation_alias="DATABASE_URL")
    redis_url: str = Field(default="redis://redis:6379/0", repr=False)
    typesense_url: str = "http://typesense:8108"
    typesense_api_key: SecretStr
    jwt_secret: Annotated[SecretStr, Field(min_length=32)]

    @model_validator(mode="after")
    def enforce_deployment_settings(self):
        if self.database_url_override.get_secret_value():
            _ = self.database_url
        elif not self.postgres_password:
            raise ValueError("Set DATABASE_URL or POSTGRES_PASSWORD")
        production = self.app_env == "production"
        if self.allowed_origins is None:
            if production:
                raise ValueError("Set ALLOWED_ORIGINS to explicit HTTPS origins in production")
            self.allowed_origins = [f"http://{host}:5173" for host in ("localhost", "127.0.0.1")]
        if production and not self.allowed_origins:
            raise ValueError("Set ALLOWED_ORIGINS to explicit HTTPS origins in production")
        for origin in self.allowed_origins:
            try:
                parsed = urlsplit(origin)
                port = parsed.port
            except ValueError:
                raise ValueError("ALLOWED_ORIGINS entries must have valid hosts and ports") from None
            if (parsed.scheme not in {"http", "https"} or port == 0 or parsed.username is not None
                    or not re.fullmatch(r"[a-z\d.-]+|[a-f\d:]+", parsed.hostname or "", re.ASCII)
                    or any(char.isspace() for char in origin)
                    or origin != f"{parsed.scheme}://{parsed.netloc}"):
                raise ValueError("ALLOWED_ORIGINS entries must be HTTP(S) origins without paths or wildcards")
            if production and parsed.scheme != "https":
                raise ValueError("ALLOWED_ORIGINS entries must be HTTPS origins in production")
        if production and (
            self.postgres_password.get_secret_value() == "local-postgres-password"
            or self.database_url.password == "local-postgres-password"
            or self.typesense_api_key.get_secret_value() == "local-typesense-key-change-me"
            or self.jwt_secret.get_secret_value() == "local-development-only-replace-with-a-random-secret"
        ):
            raise ValueError("Replace example secrets before starting in production")
        return self

    @property
    def database_url(self) -> URL:
        override = self.database_url_override.get_secret_value()
        if override:
            try:
                url = make_url(override)
            except (ArgumentError, ValueError):
                raise ValueError("DATABASE_URL must be a PostgreSQL URL") from None
            if url.drivername not in {"postgres", "postgresql", "postgresql+asyncpg"} or not url.database:
                raise ValueError("DATABASE_URL must specify a PostgreSQL database")
            if "sslmode" in url.query:
                mode = url.query["sslmode"]
                if "ssl" in url.query or mode not in {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}:
                    raise ValueError("DATABASE_URL has invalid or conflicting SSL settings")
                url = url.difference_update_query(["sslmode"]).update_query_dict({"ssl": mode})
            return url.set(drivername="postgresql+asyncpg")
        return URL.create(
            "postgresql+asyncpg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )
