"""Pure trading rules (no IO): stop levels, pending-order prices, trigger conditions.

All prices here are GROUP-PRICED (what the client sees and trades at).
`stops` is the instrument's minimum distance, already converted to price.
"""

from __future__ import annotations

from decimal import Decimal

from app.models.enums import OrderType, Side, TradeReason

BUY_TYPES = frozenset({OrderType.BUY, OrderType.BUY_LIMIT, OrderType.BUY_STOP})


def side_of(order_type: OrderType) -> Side:
    return Side.BUY if order_type in BUY_TYPES else Side.SELL


def on_grid(price: Decimal, digits: int) -> bool:
    return price == price.quantize(Decimal(1).scaleb(-digits))


def check_stops(side: Side, sl: Decimal | None, tp: Decimal | None, reference: Decimal,
                stops: Decimal) -> str | None:
    """SL/TP must sit on the losing/winning side of `reference`, at least `stops` away.

    reference = the price the position would close at now (BUY: bid, SELL: ask), or
    for a pending order its trigger price (the future open price).
    """
    if side == Side.BUY:
        if sl is not None and not sl < reference - stops:
            return "INVALID_SL"
        if tp is not None and not tp > reference + stops:
            return "INVALID_TP"
    else:
        if sl is not None and not sl > reference + stops:
            return "INVALID_SL"
        if tp is not None and not tp < reference - stops:
            return "INVALID_TP"
    return None


def check_pending_price(order_type: OrderType, price: Decimal, bid: Decimal, ask: Decimal,
                        stops: Decimal) -> str | None:
    """Limits wait for a BETTER price, stops for a WORSE one (MT5 semantics)."""
    ok = {
        OrderType.BUY_LIMIT: price < ask - stops,
        OrderType.SELL_LIMIT: price > bid + stops,
        OrderType.BUY_STOP: price > ask + stops,
        OrderType.SELL_STOP: price < bid - stops,
    }.get(order_type)
    if ok is None:
        return "INVALID_ORDER_TYPE"
    return None if ok else "INVALID_PRICE"


def pending_triggered(order_type: OrderType, price: Decimal, bid: Decimal, ask: Decimal) -> bool:
    """Buys watch the ask (they'd fill there), sells the bid."""
    return {
        OrderType.BUY_LIMIT: ask <= price,
        OrderType.SELL_LIMIT: bid >= price,
        OrderType.BUY_STOP: ask >= price,
        OrderType.SELL_STOP: bid <= price,
    }.get(order_type, False)


def stop_hit(side: Side, sl: Decimal | None, tp: Decimal | None, bid: Decimal, ask: Decimal) -> TradeReason | None:
    """SL/TP of an open position: BUY is evaluated on bid, SELL on ask. SL wins a tie."""
    px = bid if side == Side.BUY else ask
    if side == Side.BUY:
        if sl is not None and px <= sl:
            return TradeReason.SL
        if tp is not None and px >= tp:
            return TradeReason.TP
    else:
        if sl is not None and px >= sl:
            return TradeReason.SL
        if tp is not None and px <= tp:
            return TradeReason.TP
    return None


def slippage_points(side: Side, requested: Decimal, filled: Decimal, digits: int) -> Decimal:
    """Signed points; POSITIVE = adverse to the client (paid more / received less)."""
    diff = filled - requested if side == Side.BUY else requested - filled
    return diff.scaleb(digits)


def within_freeze(sl_or_tp: Decimal | None, reference: Decimal, freeze: Decimal) -> bool:
    """MT5 freeze level: an existing SL/TP this close to the market can't be modified."""
    return freeze > 0 and sl_or_tp is not None and abs(reference - sl_or_tp) <= freeze
