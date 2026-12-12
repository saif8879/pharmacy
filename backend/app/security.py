from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

import jwt
from fastapi import HTTPException
from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError
from pydantic import BaseModel, ValidationError
from redis.asyncio import Redis
from starlette.concurrency import run_in_threadpool

from app.models import User
from app.settings import Settings

PASSWORDS = PasswordHash.recommended()
DUMMY_HASH = PASSWORDS.hash(str(uuid4()))
ISSUER = "pharmacy-cloud"
REFRESH_TTL = timedelta(days=7)
ACCESS_TTL = timedelta(minutes=15)
ROTATE_SESSION = """
if redis.call('EXISTS', KEYS[1]) == 0 then return 0 end
redis.call('SET', KEYS[2], '1', 'EX', ARGV[1])
redis.call('DEL', KEYS[1])
return 1
"""


class TokenClaims(BaseModel):
    sub: UUID
    tenant_id: UUID
    jti: UUID
    kind: Literal["access", "refresh"]


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int = int(ACCESS_TTL.total_seconds())


def unauthorized() -> HTTPException:
    return HTTPException(401, "Invalid or expired credentials", headers={"WWW-Authenticate": "Bearer"})


async def hash_password(password: str) -> str:
    return await run_in_threadpool(PASSWORDS.hash, password)


async def verify_password(password: str, password_hash: str | None) -> bool:
    try:
        valid = await run_in_threadpool(PASSWORDS.verify, password, password_hash or DUMMY_HASH)
    except UnknownHashError:
        await run_in_threadpool(PASSWORDS.verify, password, DUMMY_HASH)
        return False
    return valid and password_hash is not None


def decode_token(token: str, kind: Literal["access", "refresh"], config: Settings) -> TokenClaims:
    try:
        claims = TokenClaims.model_validate(jwt.decode(
            token, config.jwt_secret.get_secret_value(), algorithms=["HS256"], issuer=ISSUER,
            options={"require": ["exp", "iat", "iss", "sub", "jti"]},
        ))
    except (jwt.InvalidTokenError, ValidationError) as error:
        raise unauthorized() from error
    if claims.kind != kind:
        raise unauthorized()
    return claims


def session_key(tenant_id: UUID, user_id: UUID, jti: UUID) -> str:
    return f"session:{tenant_id}:{user_id}:{jti}"


async def issue_tokens(
    user: User, config: Settings, redis: Redis, *, previous: TokenClaims | None = None,
) -> TokenPair:
    now = datetime.now(UTC)
    refresh_jti = uuid4()
    key = session_key(user.tenant_id, user.id, refresh_jti)
    ttl = int(REFRESH_TTL.total_seconds())

    def encode(kind: str, jti: UUID, lifetime: timedelta) -> str:
        return jwt.encode({
            "sub": str(user.id), "tenant_id": str(user.tenant_id), "jti": str(jti),
            "kind": kind, "iat": now, "exp": now + lifetime, "iss": ISSUER,
        }, config.jwt_secret.get_secret_value(), algorithm="HS256")

    pair = TokenPair(
        access_token=encode("access", uuid4(), ACCESS_TTL),
        refresh_token=encode("refresh", refresh_jti, REFRESH_TTL),
    )
    if previous is None:
        await redis.set(key, "1", ex=ttl)
    elif not await redis.eval(
        ROTATE_SESSION, 2, session_key(previous.tenant_id, previous.sub, previous.jti), key, ttl,
    ):
        raise unauthorized()
    return pair
