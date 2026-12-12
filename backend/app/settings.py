from typing import Annotated

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings
from sqlalchemy import URL


class Settings(BaseSettings):
    postgres_host: str = "postgres"
    postgres_port: int = 5432
    postgres_db: str = "pharmacy"
    postgres_user: str = "pharmacy"
    postgres_password: SecretStr
    redis_url: str = "redis://redis:6379/0"
    typesense_url: str = "http://typesense:8108"
    typesense_api_key: SecretStr
    jwt_secret: Annotated[SecretStr, Field(min_length=32)]

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+asyncpg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )
