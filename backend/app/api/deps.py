from __future__ import annotations

import ipaddress
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.errors import ApiError
from app.core.ratelimit import RateLimiter
from app.core.security import TokenError, decode_access_token
from app.models import User
from app.models.enums import UserRole, UserStatus

_bearer = HTTPBearer(auto_error=False)


def sessionmaker_of(request: Request) -> async_sessionmaker:
    sm = getattr(request.app.state, "sessionmaker", None)
    if sm is None:
        raise ApiError(503, "DB_UNAVAILABLE", "database not configured")
    return sm


@asynccontextmanager
async def transaction(request: Request) -> AsyncIterator[AsyncSession]:
    """One DB transaction per request body. Committed BEFORE the response is built;
    rolled back on error, unless the error asks to keep its work (ApiError.commit)."""
    async with sessionmaker_of(request)() as s:
        try:
            yield s
        except ApiError as exc:
            if exc.commit:
                await s.commit()
            else:
                await s.rollback()
            raise
        except BaseException:
            await s.rollback()
            raise
        else:
            await s.commit()


def limiter_of(request: Request) -> RateLimiter | None:
    return getattr(request.app.state, "limiter", None)


def client_ip(request: Request) -> str | None:
    """The caller's address, for rate limits and the audit log.

    Behind nginx, uvicorn's --proxy-headers already puts it in `request.client`. Behind a host's
    proxy set KT5_TRUSTED_PROXY_HOPS: each proxy APPENDS the address it saw, so only the entry
    that many places from the right is trustworthy. Anything left of it is whatever the caller sent."""
    peer = request.client.host if request.client else None
    hops = get_settings().trusted_proxy_hops
    if not hops:
        return peer
    entries = [e.strip() for e in request.headers.get("x-forwarded-for", "").split(",") if e.strip()]
    if len(entries) < hops:
        return peer
    try:
        return str(ipaddress.ip_address(entries[-hops]))
    except ValueError:
        return peer


async def current_user(request: Request,
                       creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> User:
    if creds is None or creds.scheme.lower() != "bearer":
        raise ApiError(401, "NOT_AUTHENTICATED", "missing bearer token",
                       headers={"WWW-Authenticate": "Bearer"})
    try:
        claims = decode_access_token(creds.credentials)
    except TokenError:
        raise ApiError(401, "INVALID_TOKEN", "invalid or expired access token",
                       headers={"WWW-Authenticate": "Bearer"}) from None
    # Load the user every time: a suspension or role change applies immediately,
    # not when the 15-minute token expires.
    async with sessionmaker_of(request)() as s:
        user = await s.get(User, claims.user_id)
    if user is None or user.status != UserStatus.ACTIVE:
        raise ApiError(401, "INVALID_TOKEN", "user is not active")
    return user


def require_roles(*roles: UserRole) -> Callable[..., Coroutine[Any, Any, User]]:
    allowed = frozenset(roles)

    async def dep(user: User = Depends(current_user)) -> User:
        if user.role not in allowed:
            raise ApiError(403, "FORBIDDEN", "insufficient role")
        return user

    return dep


STAFF_READ = (UserRole.DEALER, UserRole.RISK_MANAGER, UserRole.ADMIN, UserRole.SUPERADMIN)
STAFF_WRITE = (UserRole.ADMIN, UserRole.SUPERADMIN)
# Company-wide screens and settings. An ADMIN is a sub-broker: they see only their own clients (api/scope.py)
# and never the company's money, prices or configuration.
GLOBAL_READ = (UserRole.DEALER, UserRole.RISK_MANAGER, UserRole.SUPERADMIN)
GLOBAL_WRITE = (UserRole.SUPERADMIN,)
