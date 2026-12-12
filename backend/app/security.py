from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from secrets import compare_digest
from typing import Literal
from uuid import UUID, uuid4

import jwt
from fastapi import HTTPException, Request
from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError
from pydantic import BaseModel, ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from starlette.concurrency import run_in_threadpool

from app.models import PlatformAdmin, User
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


TokenKind = Literal["access", "refresh", "support"]


class TokenClaims(BaseModel):
    sub: UUID
    tenant_id: UUID
    jti: UUID
    kind: TokenKind
    session_version: int = 0
    platform_admin_id: UUID | None = None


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


def decode_token(token: str, kind: TokenKind, config: Settings, *, allow_support: bool = False) -> TokenClaims:
    try:
        claims = TokenClaims.model_validate(jwt.decode(
            token, config.jwt_secret.get_secret_value(), algorithms=["HS256"], issuer=ISSUER,
            options={"require": ["exp", "iat", "iss", "sub", "jti"]},
        ))
    except (jwt.InvalidTokenError, ValidationError) as error:
        raise unauthorized() from error
    if claims.kind != kind and not (allow_support and claims.kind == "support"):
        raise unauthorized()
    return claims


def secret_digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def support_key(tenant_id: UUID, jti: UUID) -> str:
    return f"support:session:{tenant_id}:{jti}"


async def issue_support_token(request: Request, tenant, owner: User, admin: PlatformAdmin, jti: UUID, platform_sid: str):
    now = datetime.now(UTC)
    expires_at = now + ACCESS_TTL
    state = request.app.state
    token = jwt.encode({
        "sub": str(owner.id), "tenant_id": str(tenant.id), "jti": str(jti), "kind": "support",
        "platform_admin_id": str(admin.id), "iat": now, "exp": expires_at, "iss": ISSUER,
        "session_version": tenant.session_version,
    }, state.config.jwt_secret.get_secret_value(), algorithm="HS256")
    try:
        await state.redis.set(support_key(tenant.id, jti), f"super-admin:session:{platform_sid}",
                              ex=int(ACCESS_TTL.total_seconds()))
    except RedisError as error:
        raise HTTPException(503, "Session service unavailable") from error
    return {"access_token": token, "token_type": "bearer", "expires_at": expires_at, "pharmcode": tenant.pharmcode}


async def verify_support_session(request: Request, session, claims: TokenClaims):
    if claims.platform_admin_id is None:
        raise unauthorized()
    try:
        redis = request.app.state.redis
        platform_key = await redis.get(support_key(claims.tenant_id, claims.jti))
        raw = await redis.get(platform_key) if platform_key else None
    except RedisError as error:
        raise HTTPException(503, "Session service unavailable") from error
    if raw is None:
        raise unauthorized()
    platform = json.loads(raw)
    admin = await session.get(PlatformAdmin, claims.platform_admin_id)
    if (admin is None or not admin.is_active or platform["admin_id"] != str(admin.id)
            or not compare_digest(platform["credential"], secret_digest(admin.password_hash))):
        raise unauthorized()


def session_key(tenant_id: UUID, user_id: UUID, jti: UUID) -> str:
    return f"session:{tenant_id}:{user_id}:{jti}"


async def issue_tokens(
    user: User, config: Settings, redis: Redis, *, session_version: int = 0, previous: TokenClaims | None = None,
) -> TokenPair:
    now = datetime.now(UTC)
    refresh_jti = uuid4()
    key = session_key(user.tenant_id, user.id, refresh_jti)
    ttl = int(REFRESH_TTL.total_seconds())

    def encode(kind: str, jti: UUID, lifetime: timedelta) -> str:
        return jwt.encode({
            "sub": str(user.id), "tenant_id": str(user.tenant_id), "jti": str(jti),
            "kind": kind, "iat": now, "exp": now + lifetime, "iss": ISSUER,
            "session_version": session_version,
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
