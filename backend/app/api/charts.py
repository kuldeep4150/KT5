"""Chart history and symbol specifications for the web terminal (public market data)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Query, Request
from sqlalchemy import select, text

from app.api.deps import sessionmaker_of
from app.core.errors import ApiError
from app.finance.money import q_price
from app.models import Instrument
from app.models.enums import Timeframe

router = APIRouter(prefix="/api/v1/market", tags=["market"])

_MINUTES = {Timeframe.M1: 1, Timeframe.M5: 5, Timeframe.M15: 15, Timeframe.M30: 30, Timeframe.H1: 60,
            Timeframe.H4: 240, Timeframe.D1: 1440, Timeframe.W1: 10080, Timeframe.MN: 44640}
_MAX_EPOCH = 4_102_444_800  # 2100-01-01
_MAX_M1_ROWS = 1_500_000  # about four years of trading minutes: bounds one request's work
# whitelisted SQL per timeframe (never interpolate user input)
# the origin names UTC on purpose: a bare '1970-01-01' follows the database server's time zone
# (Asia/Calcutta on this VPS), which moved every daily bar to start at 18:30 UTC
_BUCKET = {tf: f"date_bin(interval '{m} minutes', open_time, TIMESTAMPTZ '1970-01-01 00:00:00+00')"
           for tf, m in _MINUTES.items() if tf not in (Timeframe.W1, Timeframe.MN)}
_BUCKET[Timeframe.W1] = "date_trunc('week', open_time AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'"
_BUCKET[Timeframe.MN] = "date_trunc('month', open_time AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'"


def _market(request: Request):
    m = getattr(request.app.state, "market", None)
    if m is None:
        raise ApiError(503, "MARKET_UNAVAILABLE", "market data not available")
    return m


@router.get("/bars")
async def bars(request: Request, symbol: str = Query(min_length=1, max_length=32), tf: Timeframe = Timeframe.M1,
               limit: int = Query(default=500, ge=1, le=5000),
               to: int | None = Query(default=None, ge=0, le=_MAX_EPOCH)) -> dict[str, object]:
    """OHLC on BID (MT5 convention), in the display group's pricing, oldest first.
    `to` = epoch seconds (exclusive) for paging back; `t` = bar open time, epoch seconds."""
    market = _market(request)
    gid = market.group_id()
    sp = market.pricing().get(gid, symbol)
    if sp is None:
        raise ApiError(404, "UNKNOWN_SYMBOL", f"unknown symbol {symbol}")
    end = datetime.fromtimestamp(to, tz=UTC) if to is not None else datetime.now(UTC) + timedelta(minutes=1)
    shift = Decimal(sp.markup_points // 2).scaleb(-sp.digits)  # group's bid-side markup
    # Reach back by stored M1 ROWS, not wall-clock time, so weekends and holidays don't empty the
    # chart; then start at that row's bucket boundary so the oldest bar is complete.
    sql = text(f"""
        WITH cut AS (SELECT open_time FROM bars
                      WHERE instrument_id = :iid AND timeframe = 'M1' AND open_time < :end
                      ORDER BY open_time DESC OFFSET :skip LIMIT 1),
             since AS (SELECT COALESCE((SELECT {_BUCKET[tf]} FROM cut), TIMESTAMPTZ '1970-01-01') AS t)
        SELECT bucket, (array_agg(open ORDER BY open_time))[1] AS o, max(high) AS h, min(low) AS l,
               (array_agg(close ORDER BY open_time DESC))[1] AS c, sum(tick_volume) AS v
          FROM (SELECT {_BUCKET[tf]} AS bucket, open_time, open, high, low, close, tick_volume
                  FROM bars WHERE instrument_id = :iid AND timeframe = 'M1'
                   AND open_time >= (SELECT t FROM since) AND open_time < :end) x
         GROUP BY bucket ORDER BY bucket DESC LIMIT :limit""")
    async with sessionmaker_of(request)() as s:
        skip = min(_MINUTES[tf] * limit, _MAX_M1_ROWS) - 1
        rows = (await s.execute(sql, {"iid": sp.instrument_id, "end": end, "skip": skip, "limit": limit})).all()
    d = sp.digits
    return {"symbol": symbol, "tf": tf.value, "digits": d, "bars": [
        {"t": int(r.bucket.timestamp()), "o": str(q_price(r.o - shift, d)), "h": str(q_price(r.h - shift, d)),
         "l": str(q_price(r.l - shift, d)), "c": str(q_price(r.c - shift, d)), "v": int(r.v)}
        for r in reversed(rows)]}


@router.get("/specs")
async def specs(request: Request) -> list[dict[str, object]]:
    """Contract specifications for every symbol the display group can trade."""
    market = _market(request)
    tradable = {p.symbol: p for p in market.pricing().symbols(market.group_id())}
    async with sessionmaker_of(request)() as s:
        rows = (await s.scalars(select(Instrument).where(Instrument.symbol.in_(list(tradable))))).all()
    by = {i.symbol: i for i in rows}

    def num(v: Decimal) -> str:
        return format(v.normalize(), "f")

    return [{"symbol": sym, "description": i.description, "asset_class": i.asset_class.value,
             "digits": i.digits, "point": num(i.point),
             "contract_size": num(i.contract_size), "volume_min": num(i.volume_min), "volume_max": num(i.volume_max),
             "volume_step": num(i.volume_step), "stops_level_points": i.stops_level_points,
             "max_deviation_points": i.max_deviation_points,
             "base_currency": i.base_currency, "profit_currency": i.profit_currency,
             "margin_currency": i.margin_currency, "trade_mode": i.trade_mode.value,
             "spread_markup_points": tradable[sym].markup_points}
            for sym in tradable if (i := by.get(sym)) is not None]
