"""Market data API: WebSocket prices + REST symbol list / snapshot.

Anonymous clients are priced with the display group (KT5_WS_DEFAULT_GROUP).
A WebSocket client that sends {"op":"auth","token","login"} is priced with
that account's group (see `make_authorizer`).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from fastapi import APIRouter, HTTPException, Request, WebSocket
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import get_settings
from app.core.security import TokenError, decode_access_token
from app.finance.fx import RateSource
from app.market.cache import QuoteCache
from app.market.hub import Authorizer, AuthRejected, MarketDataHub
from app.market.prices import PriceService
from app.market.pricing import PricingTable
from app.models import AccountGroup, TradingAccount, User
from app.models.enums import AccountStatus, UserStatus

router = APIRouter()


@dataclass
class MarketServices:
    cache: QuoteCache
    pricing: Callable[[], PricingTable]
    prices: PriceService
    hub: MarketDataHub
    default_group: str
    rates: RateSource | None = None  # FX for margin / P&L conversion (raw mids, live quotes only)
    display_rates: RateSource | None = None  # same, but may use STALE quotes; display only

    def group_id(self) -> int:
        gid = self.pricing().group_id(self.default_group)
        if gid is None:
            raise RuntimeError(f"display group {self.default_group!r} not found")
        return gid


def _services(app: object) -> MarketServices:
    return app.state.market  # type: ignore[attr-defined]


def make_authorizer(sessionmaker: async_sessionmaker, pricing: Callable[[], PricingTable]) -> Authorizer:
    """WebSocket `auth`: the token's user must own `login`, and both must be usable."""

    async def authorize(token: str, login: int) -> tuple[int, str]:
        try:
            claims = decode_access_token(token)
        except TokenError:
            raise AuthRejected("INVALID_TOKEN", "invalid or expired access token") from None
        async with sessionmaker() as s:
            user = await s.get(User, claims.user_id)
            row = (await s.execute(select(TradingAccount, AccountGroup.name)
                                   .join(AccountGroup, AccountGroup.id == TradingAccount.group_id)
                                   .where(TradingAccount.login == login))).first()
        if user is None or user.status != UserStatus.ACTIVE:
            raise AuthRejected("INVALID_TOKEN", "user is not active")
        if row is None or row[0].user_id != user.id:
            raise AuthRejected("ACCOUNT_NOT_FOUND", "no such account")
        if row[0].status in (AccountStatus.DISABLED, AccountStatus.CLOSED):
            raise AuthRejected("ACCOUNT_DISABLED", "account is not active")
        gid = pricing().group_id(row[1])
        if gid is None:
            raise AuthRejected("GROUP_UNAVAILABLE", "account group has no pricing")
        return gid, row[1]

    return authorize


@router.websocket("/ws/quotes")
async def ws_quotes(ws: WebSocket) -> None:
    svc = _services(ws.app)
    allowed = get_settings().allowed_origins
    origin = ws.headers.get("origin")
    # browsers always send Origin: refuse other sites' pages (cross-site WebSocket hijacking)
    if allowed and origin is not None and origin not in allowed:
        await ws.close(code=1008)
        return
    await ws.accept()
    await svc.hub.serve(ws, svc.group_id(), svc.default_group)


@router.get("/api/v1/market/symbols", tags=["market"])
async def symbols(request: Request) -> list[dict[str, object]]:
    svc = _services(request.app)
    table = svc.pricing()
    return [
        {"symbol": p.symbol, "description": p.description, "digits": p.digits}
        for p in table.symbols(svc.group_id())
    ]


@router.get("/api/v1/market/quotes", tags=["market"])
async def quotes(request: Request, symbols: str | None = None) -> dict[str, object]:
    svc = _services(request.app)
    gid = svc.group_id()
    table = svc.pricing()
    wanted = symbols.split(",") if symbols else [p.symbol for p in table.symbols(gid)]
    if len(wanted) > 200:
        raise HTTPException(400, "too many symbols")
    out = []
    for s in wanted:
        q = svc.prices.display(gid, s.strip())
        if q is not None:
            out.append(q.to_client())
    return {"group": svc.default_group, "connected": svc.cache.connected, "q": out}
