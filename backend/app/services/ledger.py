"""Double-entry ledger service: the ONLY way money moves (docs/architecture.md section 5).

Every operation:
* locks the trading account row (SELECT ... FOR UPDATE), so operations on one
  account are serialized and checks like "enough free margin?" can't race;
* writes ONE balanced journal entry, which the database also enforces
  (balanced per currency, line currency = ledger currency, append-only);
* is idempotent: a repeated `idempotency_key` returns the original entry and
  posts nothing (safe client/worker retries);
* never edits a posted entry; a correction is a REVERSAL entry.
trading_accounts.balance/credit then change via the posting trigger only.

Amounts entered by people (deposits, withdrawals, credit, adjustments) must
have at most 2 decimals and are never rounded. Cent accounts receive USD:
the entry passes through the FX_CONVERSION pair (1 USD = 100 USC).
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError
from app.finance.calc import AccountState
from app.finance.money import USC_PER_USD, ZERO, MoneyError, parse_amount, q_money
from app.models import AccountGroup, JournalEntry, JournalLine, LedgerAccount, Position, TradingAccount
from app.models.enums import Currency, JournalEntryType, LedgerPurpose, PositionStatus


@dataclass(frozen=True, slots=True)
class Leg:
    account: LedgerAccount
    debit: Decimal = ZERO
    credit: Decimal = ZERO


@dataclass(frozen=True, slots=True)
class PostResult:
    entry_id: int
    created: bool  # False = idempotent replay, nothing new was posted
    balance: Decimal
    credit: Decimal


StateFn = Callable[[TradingAccount], Awaitable[AccountState]]


# ------------------------------------------------------------------ lookups
async def lock_account(s: AsyncSession, login: int) -> TradingAccount:
    acct = await s.scalar(select(TradingAccount).where(TradingAccount.login == login).with_for_update())
    if acct is None:
        raise ApiError(404, "ACCOUNT_NOT_FOUND", "no such account")
    return acct


async def client_ledger(s: AsyncSession, login: int, purpose: LedgerPurpose) -> LedgerAccount:
    la = await s.scalar(select(LedgerAccount).where(LedgerAccount.trading_account_login == login,
                                                    LedgerAccount.purpose == purpose))
    if la is None:
        raise RuntimeError(f"account {login} has no {purpose.value} ledger")  # opened without ledger rows
    return la


async def house_ledger(s: AsyncSession, purpose: LedgerPurpose, currency: Currency) -> LedgerAccount:
    la = await s.scalar(select(LedgerAccount).where(LedgerAccount.trading_account_login.is_(None),
                                                    LedgerAccount.purpose == purpose,
                                                    LedgerAccount.currency == currency))
    if la is None:
        raise RuntimeError(f"house ledger {purpose.value}/{currency.value} missing (migration 0002)")
    return la


def _move(dr: LedgerAccount, cr: LedgerAccount, amount: Decimal) -> list[Leg]:
    return [Leg(dr, debit=amount), Leg(cr, credit=amount)]


def _amount(value: Decimal | str) -> Decimal:
    try:
        return parse_amount(value)
    except MoneyError as exc:
        raise ApiError(422, "INVALID_AMOUNT", str(exc)) from None


def _to_account_ccy(acct: TradingAccount, usd: Decimal) -> Decimal:
    return usd * USC_PER_USD if acct.currency == Currency.USC else usd


# ------------------------------------------------------------------ posting core
def _fingerprint(pairs: list[tuple[int, Decimal, Decimal]]) -> list[tuple[int, Decimal, Decimal]]:
    return sorted(pairs)


async def find_replay(s: AsyncSession, *, idempotency_key: str, entry_type: JournalEntryType, login: int | None,
                      legs: list[Leg]) -> JournalEntry | None:
    """The entry already posted under this key, if the request is a TRUE replay.

    A key reused for a different operation, account or amount must not be
    "replayed": the caller would think its request succeeded while nothing was
    posted (e.g. a withdrawal from account B answered with account A's deposit).
    """
    existing = await s.scalar(select(JournalEntry).where(JournalEntry.idempotency_key == idempotency_key))
    if existing is None:
        return None
    lines = (await s.scalars(select(JournalLine).where(JournalLine.entry_id == existing.id))).all()
    same = (existing.entry_type == entry_type and existing.trading_account_login == login and
            _fingerprint([(ln.ledger_account_id, ln.debit, ln.credit) for ln in lines]) ==
            _fingerprint([(leg.account.id, leg.debit, leg.credit) for leg in legs]))
    if not same:
        raise ApiError(409, "IDEMPOTENCY_CONFLICT",
                       "this idempotency key was already used for a different operation")
    return existing


async def post(s: AsyncSession, *, entry_type: JournalEntryType, legs: list[Leg], idempotency_key: str,
               login: int | None, reference: tuple[str, str] | None = None, description: str = "",
               created_by: uuid.UUID | None = None, reverses_entry_id: int | None = None) -> tuple[JournalEntry, bool]:
    existing = await find_replay(s, idempotency_key=idempotency_key, entry_type=entry_type, login=login, legs=legs)
    if existing is not None:
        return existing, False
    if len(legs) < 2:
        raise ValueError("an entry needs at least two legs")
    totals: dict[Currency, list[Decimal]] = {}
    for leg in legs:
        if (leg.debit > 0) == (leg.credit > 0) or leg.debit < 0 or leg.credit < 0:
            raise ValueError("each leg is exactly one positive side")
        for v in (leg.debit, leg.credit):
            if v != q_money(v):
                raise ValueError(f"unquantized amount {v}")
        t = totals.setdefault(leg.account.currency, [ZERO, ZERO])
        t[0] += leg.debit
        t[1] += leg.credit
    unbalanced = {c.value: (d, cr) for c, (d, cr) in totals.items() if d != cr}
    if unbalanced:
        raise ValueError(f"unbalanced entry: {unbalanced}")  # a bug in the caller, not user input

    entry = JournalEntry(entry_type=entry_type, trading_account_login=login,
                         reference_type=reference[0] if reference else None,
                         reference_id=reference[1] if reference else None,
                         idempotency_key=idempotency_key, description=description[:255],
                         created_by_user_id=created_by, reverses_entry_id=reverses_entry_id)
    s.add(entry)
    await s.flush()
    s.add_all([JournalLine(entry_id=entry.id, ledger_account_id=leg.account.id, currency=leg.account.currency,
                           debit=leg.debit, credit=leg.credit) for leg in legs])
    await s.flush()
    return entry, True


async def _done(s: AsyncSession, acct: TradingAccount, entry: JournalEntry, created: bool) -> PostResult:
    await s.refresh(acct, ["balance", "credit", "version"])  # changed by the posting trigger
    return PostResult(entry.id, created, acct.balance, acct.credit)


async def _open_positions(s: AsyncSession, login: int) -> int:
    rows = await s.scalars(select(Position.ticket).where(Position.account_login == login,
                                                         Position.status == PositionStatus.OPEN))
    return len(rows.all())


# ------------------------------------------------------------------ operations
async def deposit(s: AsyncSession, *, login: int, amount_usd: Decimal | str, idempotency_key: str,
                  reference: tuple[str, str] | None = None, created_by: uuid.UUID | None = None,
                  description: str = "Deposit") -> PostResult:
    usd = _amount(amount_usd)
    acct = await lock_account(s, login)
    cash = await house_ledger(s, LedgerPurpose.HOUSE_CASH, Currency.USD)
    client = await client_ledger(s, login, LedgerPurpose.CLIENT_BALANCE)
    if acct.currency == Currency.USD:
        legs = _move(cash, client, usd)
    else:  # cash arrives in USD; the client is credited in USC through the FX pair
        fx_usd = await house_ledger(s, LedgerPurpose.FX_CONVERSION, Currency.USD)
        fx_usc = await house_ledger(s, LedgerPurpose.FX_CONVERSION, Currency.USC)
        legs = _move(cash, fx_usd, usd) + _move(fx_usc, client, usd * USC_PER_USD)
    entry, created = await post(s, entry_type=JournalEntryType.DEPOSIT, legs=legs, login=login,
                                idempotency_key=idempotency_key, reference=reference, created_by=created_by,
                                description=description)
    return await _done(s, acct, entry, created)


async def withdraw(s: AsyncSession, *, login: int, amount_usd: Decimal | str, idempotency_key: str,
                   state: StateFn, reference: tuple[str, str] | None = None,
                   created_by: uuid.UUID | None = None, description: str = "Withdrawal") -> PostResult:
    usd = _amount(amount_usd)
    acct = await lock_account(s, login)
    amount = _to_account_ccy(acct, usd)
    cash = await house_ledger(s, LedgerPurpose.HOUSE_CASH, Currency.USD)
    client = await client_ledger(s, login, LedgerPurpose.CLIENT_BALANCE)
    if acct.currency == Currency.USD:
        legs = _move(client, cash, usd)
    else:
        fx_usd = await house_ledger(s, LedgerPurpose.FX_CONVERSION, Currency.USD)
        fx_usc = await house_ledger(s, LedgerPurpose.FX_CONVERSION, Currency.USC)
        legs = _move(client, fx_usc, amount) + _move(fx_usd, cash, usd)
    replay = await find_replay(s, idempotency_key=idempotency_key, entry_type=JournalEntryType.WITHDRAWAL,
                               login=login, legs=legs)
    if replay is not None:  # true replay: don't re-check funds against the post-withdrawal balance
        return await _done(s, acct, replay, False)
    await ensure_free(s, acct, amount, state)
    entry, created = await post(s, entry_type=JournalEntryType.WITHDRAWAL, legs=legs, login=login,
                                idempotency_key=idempotency_key, reference=reference, created_by=created_by,
                                description=description)
    return await _done(s, acct, entry, created)


async def ensure_free(s: AsyncSession, acct: TradingAccount, amount: Decimal, state: StateFn) -> None:
    """May `amount` (account currency) leave this LOCKED account? Only real, unused money."""
    if amount > acct.balance:  # credit (bonus) is never withdrawable
        raise ApiError(409, "INSUFFICIENT_FUNDS", "amount exceeds the account balance")
    if await _open_positions(s, acct.login):
        st = await state(acct)
        if not st.complete:
            raise ApiError(409, "PRICE_UNAVAILABLE", f"can't value open positions: {', '.join(st.unpriced)}")
        if amount > st.free_margin:
            raise ApiError(409, "INSUFFICIENT_FREE_MARGIN", "amount exceeds free margin")
        group = await s.get(AccountGroup, acct.group_id)
        if group is not None and st.margin > 0 and \
                (st.equity - amount) / st.margin * 100 < group.margin_call_level:
            raise ApiError(409, "MARGIN_CALL_RISK", "this would put the account into margin call")


async def credit_in(s: AsyncSession, *, login: int, amount: Decimal | str, idempotency_key: str,
                    created_by: uuid.UUID | None = None, description: str = "Credit") -> PostResult:
    """Bonus/credit in ACCOUNT currency. Counts in equity, never withdrawable."""
    amt = _amount(amount)
    acct = await lock_account(s, login)
    facility = await house_ledger(s, LedgerPurpose.HOUSE_CREDIT_FACILITY, acct.currency)
    client = await client_ledger(s, login, LedgerPurpose.CLIENT_CREDIT)
    entry, created = await post(s, entry_type=JournalEntryType.CREDIT_IN, legs=_move(facility, client, amt),
                                login=login, idempotency_key=idempotency_key, created_by=created_by,
                                description=description)
    return await _done(s, acct, entry, created)


async def credit_out(s: AsyncSession, *, login: int, amount: Decimal | str, idempotency_key: str,
                     created_by: uuid.UUID | None = None, description: str = "Credit removed") -> PostResult:
    amt = _amount(amount)
    acct = await lock_account(s, login)
    facility = await house_ledger(s, LedgerPurpose.HOUSE_CREDIT_FACILITY, acct.currency)
    client = await client_ledger(s, login, LedgerPurpose.CLIENT_CREDIT)
    legs = _move(client, facility, amt)
    replay = await find_replay(s, idempotency_key=idempotency_key, entry_type=JournalEntryType.CREDIT_OUT,
                               login=login, legs=legs)
    if replay is not None:
        return await _done(s, acct, replay, False)
    if amt > acct.credit:
        raise ApiError(409, "INSUFFICIENT_CREDIT", "amount exceeds the account's credit")
    entry, created = await post(s, entry_type=JournalEntryType.CREDIT_OUT, legs=legs,
                                login=login, idempotency_key=idempotency_key, created_by=created_by,
                                description=description)
    return await _done(s, acct, entry, created)


async def post_trade_result(s: AsyncSession, *, login: int, deal_ticket: int, profit: Decimal,
                            commission: Decimal = ZERO, swap: Decimal = ZERO) -> PostResult | None:
    """Book a deal's money in ACCOUNT currency (Phase F engine, which already holds the
    account lock in the same transaction). profit/swap are signed from the client's
    view; commission is a charge (>= 0). Returns None when there is nothing to book."""
    for name, v in (("profit", profit), ("commission", commission), ("swap", swap)):
        if v != q_money(v):
            raise ValueError(f"{name} must be quantized to 2 dp, got {v}")
    if commission < 0:
        raise ValueError("commission is a charge and can't be negative")
    acct = await lock_account(s, login)  # re-entrant within the engine's transaction
    client = await client_ledger(s, login, LedgerPurpose.CLIENT_BALANCE)
    legs: list[Leg] = []
    for amount, purpose in ((profit, LedgerPurpose.HOUSE_TRADING_PNL), (swap, LedgerPurpose.HOUSE_SWAP)):
        if amount == 0:
            continue
        house = await house_ledger(s, purpose, acct.currency)
        legs += _move(house, client, amount) if amount > 0 else _move(client, house, -amount)
    if commission > 0:
        legs += _move(client, await house_ledger(s, LedgerPurpose.HOUSE_COMMISSION, acct.currency), commission)
    if not legs:
        return None
    entry, created = await post(s, entry_type=JournalEntryType.TRADE_PNL, legs=legs, login=login,
                                idempotency_key=f"deal:{deal_ticket}", reference=("DEAL", str(deal_ticket)),
                                description=f"Deal {deal_ticket}")
    return await _done(s, acct, entry, created)


async def reset_negative_balance(s: AsyncSession, *, login: int) -> PostResult | None:
    """Negative balance protection: after a stop-out leaves balance < 0 and nothing is
    open, the house absorbs the loss. No-op if the group doesn't offer NBP."""
    acct = await lock_account(s, login)
    if acct.balance >= 0 or await _open_positions(s, login):
        return None
    group = await s.get(AccountGroup, acct.group_id)
    if group is None or not group.negative_balance_protection:
        return None
    nbp = await house_ledger(s, LedgerPurpose.HOUSE_NEGATIVE_BALANCE, acct.currency)
    client = await client_ledger(s, login, LedgerPurpose.CLIENT_BALANCE)
    # keyed on the account version: the same negative state can only be reset once
    entry, created = await post(s, entry_type=JournalEntryType.NEGATIVE_BALANCE_RESET,
                                legs=_move(nbp, client, -acct.balance), login=login,
                                idempotency_key=f"nbp:{login}:{acct.version}",
                                description="Negative balance protection")
    return await _done(s, acct, entry, created)


async def adjust(s: AsyncSession, *, login: int, amount: Decimal | str, credit_client: bool,
                 idempotency_key: str, created_by: uuid.UUID, description: str) -> PostResult:
    """Manual correction in account currency against HOUSE_ADJUSTMENT (admin, Phase I)."""
    amt = _amount(amount)
    acct = await lock_account(s, login)
    house = await house_ledger(s, LedgerPurpose.HOUSE_ADJUSTMENT, acct.currency)
    client = await client_ledger(s, login, LedgerPurpose.CLIENT_BALANCE)
    legs = _move(house, client, amt) if credit_client else _move(client, house, amt)
    replay = await find_replay(s, idempotency_key=idempotency_key, entry_type=JournalEntryType.ADJUSTMENT,
                               login=login, legs=legs)
    if replay is not None:
        return await _done(s, acct, replay, False)
    if not credit_client and amt > acct.balance:
        raise ApiError(409, "INSUFFICIENT_FUNDS", "adjustment would make the balance negative")
    entry, created = await post(s, entry_type=JournalEntryType.ADJUSTMENT, legs=legs, login=login,
                                idempotency_key=idempotency_key, created_by=created_by, description=description)
    return await _done(s, acct, entry, created)


async def reverse(s: AsyncSession, *, entry_id: int, created_by: uuid.UUID, reason: str) -> PostResult:
    """Post the mirror image of an entry. An entry can be reversed once; reversals and
    trade results can't be reversed (fix trades with an adjustment instead)."""
    original = await s.get(JournalEntry, entry_id)
    if original is None:
        raise ApiError(404, "ENTRY_NOT_FOUND", "no such journal entry")
    if original.trading_account_login is None:
        raise ApiError(409, "NOT_REVERSIBLE", "house-only entries can't be reversed here")
    if original.entry_type in (JournalEntryType.REVERSAL, JournalEntryType.TRADE_PNL):
        raise ApiError(409, "NOT_REVERSIBLE", f"{original.entry_type.value} entries can't be reversed")
    acct = await lock_account(s, original.trading_account_login)
    key = f"reversal:{entry_id}"
    replay = await s.scalar(select(JournalEntry).where(JournalEntry.idempotency_key == key))
    if replay is not None:
        return await _done(s, acct, replay, False)
    lines = (await s.scalars(select(JournalLine).where(JournalLine.entry_id == entry_id))).all()
    accounts = {la.id: la for la in (await s.scalars(
        select(LedgerAccount).where(LedgerAccount.id.in_([ln.ledger_account_id for ln in lines])))).all()}
    legs = [Leg(accounts[ln.ledger_account_id], debit=ln.credit, credit=ln.debit) for ln in lines]
    effect = sum((leg.credit - leg.debit for leg in legs
                  if leg.account.purpose == LedgerPurpose.CLIENT_BALANCE), ZERO)
    if acct.balance + effect < 0:
        raise ApiError(409, "INSUFFICIENT_FUNDS", "reversal would make the balance negative")
    credit_effect = sum((leg.credit - leg.debit for leg in legs
                         if leg.account.purpose == LedgerPurpose.CLIENT_CREDIT), ZERO)
    if acct.credit + credit_effect < 0:  # checked here so it's a clear 409, not a DB constraint error
        raise ApiError(409, "INSUFFICIENT_CREDIT", "reversal would make the credit negative")
    entry, created = await post(s, entry_type=JournalEntryType.REVERSAL, legs=legs, login=acct.login,
                                idempotency_key=key, reference=("ENTRY", str(entry_id)), created_by=created_by,
                                description=f"Reversal of #{entry_id}: {reason}", reverses_entry_id=entry_id)
    return await _done(s, acct, entry, created)
