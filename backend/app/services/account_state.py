"""Live account state (balance, equity, margin, free margin, margin level) from
the DB's open positions and current prices. Used by the terminal's summary bar,
withdrawals, and (Phase G) the risk engine."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.finance.calc import AccountState, InstrumentSpec, PositionView, account_state
from app.finance.fx import RateSource
from app.models import AccountGroup, Instrument, Position, TradingAccount
from app.models.enums import PositionStatus

# symbol -> (bid, ask) in the account's group pricing, or None if not usable
QuoteFn = Callable[[str], tuple[Decimal, Decimal] | None]


def spec_of(i: Instrument, lot_multiplier: Decimal) -> InstrumentSpec:
    """The contract as one account group trades it: `lot_multiplier` scales what one lot is worth."""
    return InstrumentSpec(
        instrument_id=i.id, symbol=i.symbol, digits=i.digits, contract_size=i.contract_size * lot_multiplier,
        margin_calc_mode=i.margin_calc_mode, margin_rate=i.margin_rate, margin_currency=i.margin_currency,
        profit_currency=i.profit_currency, volume_min=i.volume_min, volume_max=i.volume_max,
        volume_step=i.volume_step,
    )


async def open_positions(s: AsyncSession, login: int) -> list[tuple[PositionView, InstrumentSpec]]:
    rows = await s.execute(
        select(Position, Instrument, AccountGroup.lot_multiplier)
        .join(Instrument, Instrument.id == Position.instrument_id)
        .join(TradingAccount, TradingAccount.login == Position.account_login)
        .join(AccountGroup, AccountGroup.id == TradingAccount.group_id)
        .where(Position.account_login == login, Position.status == PositionStatus.OPEN)
        .order_by(Position.ticket))
    return [(PositionView(ticket=p.ticket, symbol=i.symbol, side=p.side, volume=p.volume,
                          price_open=p.price_open, margin=p.margin, swap=p.swap), spec_of(i, m))
            for p, i, m in rows.all()]


async def compute(s: AsyncSession, acct: TradingAccount, quote: QuoteFn, rates: RateSource) -> AccountState:
    positions = await open_positions(s, acct.login)
    return account_state(currency=acct.currency.value, balance=acct.balance, credit=acct.credit,
                         positions=((p, spec, quote(p.symbol)) for p, spec in positions), rates=rates)


async def load_fx_pairs(sm: async_sessionmaker) -> dict[tuple[str, str], str]:
    """(base, quote) -> symbol for every active instrument, for LiveRates."""
    async with sm() as s:
        rows = (await s.execute(select(Instrument.base_currency, Instrument.profit_currency, Instrument.symbol)
                                .where(Instrument.is_active.is_(True)))).all()
    return {(b, q): sym for b, q, sym in rows}
