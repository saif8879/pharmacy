import json
import re
from secrets import compare_digest, token_urlsafe
from time import time
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import Depends, HTTPException, Request
from redis.exceptions import RedisError
from sqlalchemy.dialects.postgresql import insert

from app.dependencies import Bearer, Session
from app.models import PlatformAdmin
from app.security import ACCESS_TTL, REFRESH_TTL, TokenPair, decode_token, secret_digest, unauthorized

TOKEN = re.compile(r"[0-9a-f]{32}\.[A-Za-z0-9_-]{43}")
ROTATE = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[3])
return 1
"""


async def bootstrap_platform_admin(sessions, settings):
    email = settings.platform_admin_email.strip().casefold()
    password_hash = settings.platform_admin_password_hash.get_secret_value()
    if not email or not password_hash:
        return
    async with sessions.begin() as session:
        statement = insert(PlatformAdmin).values(email=email, password_hash=password_hash)
        await session.execute(statement.on_conflict_do_update(
            index_elements=[PlatformAdmin.email], set_={"password_hash": statement.excluded.password_hash},
        ))


async def read_platform_session(request, session, token: str, *, refresh=False):
    if not TOKEN.fullmatch(token):
        try:
            decode_token(token, "access", request.app.state.config)
        except HTTPException:
            raise unauthorized() from None
        raise HTTPException(403, "Super Admin access required")
    key = f"super-admin:session:{token.split('.')[0]}"
    try:
        raw = await request.app.state.redis.get(key)
    except RedisError as error:
        raise HTTPException(503, "Session service unavailable") from error
    if raw is None:
        raise unauthorized()
    stored = json.loads(raw)
    kind = "refresh" if refresh else "access"
    if not compare_digest(stored[kind], secret_digest(token)) or (not refresh and stored["expires_at"] <= time()):
        raise unauthorized()
    admin = await session.get(PlatformAdmin, UUID(stored["admin_id"]))
    if admin is None or not admin.is_active or not compare_digest(stored["credential"], secret_digest(admin.password_hash)):
        raise unauthorized()
    return admin, key, raw


async def issue_platform_session(request, admin, *, previous=None):
    sid = uuid4().hex if previous is None else previous[0].rsplit(":", 1)[-1]
    access = f"{sid}.{token_urlsafe(32)}"
    refresh = f"{sid}.{token_urlsafe(32)}"
    key = f"super-admin:session:{sid}"
    body = json.dumps({
        "admin_id": str(admin.id), "credential": secret_digest(admin.password_hash),
        "access": secret_digest(access), "refresh": secret_digest(refresh),
        "expires_at": int(time() + ACCESS_TTL.total_seconds()),
    })
    redis = request.app.state.redis
    ttl = int(REFRESH_TTL.total_seconds())
    try:
        if previous is None:
            await redis.set(key, body, ex=ttl)
        elif not await redis.eval(ROTATE, 1, key, previous[1], body, ttl):
            raise unauthorized()
    except RedisError as error:
        raise HTTPException(503, "Session service unavailable") from error
    return TokenPair(access_token=access, refresh_token=refresh)


async def require_super_admin(request: Request, credentials: Bearer, session: Session) -> PlatformAdmin:
    if credentials is None:
        raise unauthorized()
    admin, _, _ = await read_platform_session(request, session, credentials.credentials)
    request.state.user_id = str(admin.id)
    return admin


SuperAdmin = Annotated[PlatformAdmin, Depends(require_super_admin)]
