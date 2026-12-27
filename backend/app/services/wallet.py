"""The main wallet's money movements. Every movement locks the wallet row first (and then the
account, always in that order), checks the money is there, and posts one balanced entry."""

from __future__ import annotations

import uuid
import logging
from decimal import ROUND_DOWN, ROUND_UP, Decimal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError
from app.finance.money import USC_PER_USD, ZERO
from app.models import JournalEntry, JournalLine, LedgerAccount, TradingAccount, Wallet
from app.models.enums import AccountStatus, Currency, JournalEntryType, LedgerKind, LedgerPurpose
from app.services import ledger

log = logging.getLogger(__name__)


async def ensure_wallet(s: AsyncSession, user_id: uuid.UUID) -> Wallet:
    """The user's wallet, made on first need (safe when two requests race)."""
    wallet = await s.scalar(select(Wallet).where(Wallet.user_id == user_id))
    if wallet is None:
        await s.execute(insert(Wallet).values(user_id=user_id).on_conflict_do_nothing(index_elements=["user_id"]))
        wallet = await s.scalar(select(Wallet).where(Wallet.user_id == user_id))
    have = set((await s.scalars(select(LedgerAccount.purpose).where(
        LedgerAccount.wallet_number == wallet.number))).all())
    for purpose, code, name in ((LedgerPurpose.CLIENT_WALLET, f"WALLET:{wallet.number}", f"Main wallet {wallet.number}"),
                                (LedgerPurpose.WALLET_CREDIT, f"WALLETCREDIT:{wallet.number}",
                                 f"Wallet credit {wallet.number}")):
        if purpose not in have:
            await s.execute(insert(LedgerAccount).values(
                code=code, name=name, kind=LedgerKind.LIABILITY, purpose=purpose, currency=Currency.USD,
                wallet_number=wallet.number).on_conflict_do_nothing(index_elements=["code"]))
    return wallet


async def lock_wallet(s: AsyncSession, user_id: uuid.UUID) -> Wallet:
    wallet = await ensure_wallet(s, user_id)
    return await s.scalar(select(Wallet).where(Wallet.number == wallet.number).with_for_update())


async def wallet_ledger(s: AsyncSession, number: int,
                        purpose: LedgerPurpose = LedgerPurpose.CLIENT_WALLET) -> LedgerAccount:
    return await s.scalar(select(LedgerAccount).where(LedgerAccount.wallet_number == number,
                                                      LedgerAccount.purpose == purpose))


async def balance(s: AsyncSession, number: int, purpose: LedgerPurpose = LedgerPurpose.CLIENT_WALLET) -> Decimal:
    """The wallet's real money (withdrawable); pass WALLET_CREDIT for its bonus credit."""
    total = await s.scalar(
        select(func.sum(JournalLine.credit - JournalLine.debit))
        .join(LedgerAccount, LedgerAccount.id == JournalLine.ledger_account_id)
        .where(LedgerAccount.wallet_number == number, LedgerAccount.purpose == purpose))
    return (total or ZERO).quantize(Decimal("0.01"))


async def credit_balance(s: AsyncSession, number: int) -> Decimal:
    return await balance(s, number, LedgerPurpose.WALLET_CREDIT)


async def credit_change(s: AsyncSession, *, user_id: uuid.UUID, amount_usd: Decimal | str, add: bool,
                        idempotency_key: str, created_by: uuid.UUID, description: str) -> tuple[JournalEntry, bool]:
    """Staff adds credit to a wallet, or takes it back (only what is still sitting in the wallet)."""
    usd = ledger._amount(amount_usd)
    wallet = await lock_wallet(s, user_id)
    facility = await ledger.house_ledger(s, LedgerPurpose.HOUSE_CREDIT_FACILITY, Currency.USD)
    mine = await wallet_ledger(s, wallet.number, LedgerPurpose.WALLET_CREDIT)
    legs = ledger._move(facility, mine, usd) if add else ledger._move(mine, facility, usd)
    kind = JournalEntryType.CREDIT_IN if add else JournalEntryType.CREDIT_OUT
    replay = await ledger.find_replay(s, idempotency_key=idempotency_key, entry_type=kind, login=None, legs=legs)
    if replay is not None:
        return replay, False
    if not add and usd > await credit_balance(s, wallet.number):
        raise ApiError(409, "INSUFFICIENT_CREDIT", "that is more than the credit now in the wallet "
                       "(credit being used by an open trade comes back when the trade is closed)")
    return await ledger.post(s, entry_type=kind, legs=legs, login=None, idempotency_key=idempotency_key,
                             reference=("WALLET", str(wallet.number)), created_by=created_by, description=description)


async def _need(s: AsyncSession, wallet: Wallet, usd: Decimal) -> None:
    have = await balance(s, wallet.number)
    if usd > have:
        raise ApiError(409, "INSUFFICIENT_WALLET_FUNDS", f"the main wallet has {have * 100:.2f} INR")


async def deposit(s: AsyncSession, *, user_id: uuid.UUID, amount_usd: Decimal | str, idempotency_key: str,
                  reference: tuple[str, str] | None = None, created_by: uuid.UUID | None = None,
                  description: str = "Deposit") -> JournalEntry:
    usd = ledger._amount(amount_usd)
    wallet = await lock_wallet(s, user_id)
    cash = await ledger.house_ledger(s, LedgerPurpose.HOUSE_CASH, Currency.USD)
    mine = await wallet_ledger(s, wallet.number)
    entry, _ = await ledger.post(s, entry_type=JournalEntryType.DEPOSIT, legs=ledger._move(cash, mine, usd),
                                 login=None, idempotency_key=idempotency_key, reference=reference,
                                 created_by=created_by, description=description)
    return entry


async def withdraw(s: AsyncSession, *, user_id: uuid.UUID, amount_usd: Decimal | str, idempotency_key: str,
                   reference: tuple[str, str] | None = None, description: str = "Withdrawal") -> JournalEntry:
    usd = ledger._amount(amount_usd)
    wallet = await lock_wallet(s, user_id)
    cash = await ledger.house_ledger(s, LedgerPurpose.HOUSE_CASH, Currency.USD)
    mine = await wallet_ledger(s, wallet.number)
    legs = ledger._move(mine, cash, usd)
    replay = await ledger.find_replay(s, idempotency_key=idempotency_key, entry_type=JournalEntryType.WITHDRAWAL,
                                      login=None, legs=legs)
    if replay is not None:
        return replay
    await _need(s, wallet, usd)
    entry, _ = await ledger.post(s, entry_type=JournalEntryType.WITHDRAWAL, legs=legs, login=None,
                                 idempotency_key=idempotency_key, reference=reference, created_by=user_id,
                                 description=description)
    return entry


async def refund(s: AsyncSession, *, user_id: uuid.UUID, entry_id: int, created_by: uuid.UUID,
                 reason: str) -> JournalEntry:
    """Undo a wallet withdrawal: the mirror image of its entry, once."""
    wallet = await lock_wallet(s, user_id)
    key = f"reversal:{entry_id}"
    done = await s.scalar(select(JournalEntry).where(JournalEntry.idempotency_key == key))
    if done is not None:
        return done
    mine = await wallet_ledger(s, wallet.number)
    cash = await ledger.house_ledger(s, LedgerPurpose.HOUSE_CASH, Currency.USD)
    taken = await s.scalar(select(JournalLine.debit).where(JournalLine.entry_id == entry_id,
                                                           JournalLine.ledger_account_id == mine.id))
    if not taken:
        raise ApiError(409, "NOT_REVERSIBLE", "that entry did not take money from this wallet")
    entry, _ = await ledger.post(
        s, entry_type=JournalEntryType.REVERSAL, legs=ledger._move(cash, mine, taken), login=None,
        idempotency_key=key, reference=("ENTRY", str(entry_id)), created_by=created_by,
        description=f"Reversal of #{entry_id}: {reason}", reverses_entry_id=entry_id)
    return entry


async def transfer(s: AsyncSession, *, user_id: uuid.UUID, login: int, amount_usd: Decimal | str, to_account: bool,
                   idempotency_key: str, state: ledger.StateFn) -> tuple[JournalEntry, bool]:
    """Move USD between the user's wallet and one of their own accounts (a Cent account holds
    100 USC for each USD). Returns the entry and whether this call made it."""
    usd = ledger._amount(amount_usd)
    wallet = await lock_wallet(s, user_id)
    acct: TradingAccount = await ledger.lock_account(s, login)
    if acct.user_id != user_id:
        raise ApiError(404, "ACCOUNT_NOT_FOUND", "no such account")
    amount = usd if acct.currency == Currency.USD else usd * USC_PER_USD
    mine = await wallet_ledger(s, wallet.number)
    client = await ledger.client_ledger(s, login, LedgerPurpose.CLIENT_BALANCE)
    if acct.currency == Currency.USD:
        legs = ledger._move(mine, client, usd) if to_account else ledger._move(client, mine, usd)
    else:
        fx_usd = await ledger.house_ledger(s, LedgerPurpose.FX_CONVERSION, Currency.USD)
        fx_usc = await ledger.house_ledger(s, LedgerPurpose.FX_CONVERSION, Currency.USC)
        legs = (ledger._move(mine, fx_usd, usd) + ledger._move(fx_usc, client, amount)) if to_account else (
            ledger._move(client, fx_usc, amount) + ledger._move(fx_usd, mine, usd))
    replay = await ledger.find_replay(s, idempotency_key=idempotency_key, entry_type=JournalEntryType.TRANSFER,
                                      login=login, legs=legs)
    if replay is not None:  # a retry: don't check the money against the balance after the move
        return replay, False
    if to_account:
        if acct.status != AccountStatus.ACTIVE:
            raise ApiError(409, "ACCOUNT_NOT_ACTIVE", "this account cannot receive money")
        await _need(s, wallet, usd)
    else:
        if acct.status != AccountStatus.ACTIVE:
            raise ApiError(409, "ACCOUNT_NOT_ACTIVE", "this account cannot move money")
        await ledger.ensure_free(s, acct, amount, state)
    return await ledger.post(
        s, entry_type=JournalEntryType.TRANSFER, legs=legs, login=login, idempotency_key=idempotency_key,
        reference=("WALLET", str(wallet.number)), created_by=user_id,
        description=f"{'From' if to_account else 'To'} main wallet {wallet.number}")


async def available_usd(s: AsyncSession, user_id: uuid.UUID) -> Decimal:
    """Deposit + credit in the user's wallet, read-only (never creates the wallet)."""
    number = await s.scalar(select(Wallet.number).where(Wallet.user_id == user_id))
    if number is None:
        return ZERO
    return await balance(s, number) + await credit_balance(s, number)


def _no_state(_acct: TradingAccount):  # an account with no open positions never needs its state valued
    raise ApiError(409, "STATE_NOT_NEEDED", "no open positions to value")


async def _credit_transfer(s: AsyncSession, *, acct: TradingAccount, usd: Decimal, to_account: bool,
                           key: str) -> None:
    """Bonus credit between the wallet and one of the user's accounts (a Cent account holds 100 USC per USD)."""
    wallet = await lock_wallet(s, acct.user_id)
    mine = await wallet_ledger(s, wallet.number, LedgerPurpose.WALLET_CREDIT)
    client = await ledger.client_ledger(s, acct.login, LedgerPurpose.CLIENT_CREDIT)
    amount = usd if acct.currency == Currency.USD else usd * USC_PER_USD
    if acct.currency == Currency.USD:
        legs = ledger._move(mine, client, usd) if to_account else ledger._move(client, mine, usd)
    else:
        fx_usd = await ledger.house_ledger(s, LedgerPurpose.FX_CONVERSION, Currency.USD)
        fx_usc = await ledger.house_ledger(s, LedgerPurpose.FX_CONVERSION, Currency.USC)
        legs = (ledger._move(mine, fx_usd, usd) + ledger._move(fx_usc, client, amount)) if to_account else (
            ledger._move(client, fx_usc, amount) + ledger._move(fx_usd, mine, usd))
    await ledger.post(s, entry_type=JournalEntryType.TRANSFER, legs=legs, login=acct.login, idempotency_key=key,
                      reference=("WALLET", str(wallet.number)), created_by=acct.user_id,
                      description=f"{'Credit from' if to_account else 'Credit to'} main wallet {wallet.number}")


async def auto_fund(s: AsyncSession, acct: TradingAccount, shortfall: Decimal, *, key: str) -> bool:
    """The wallet is the client's one balance (deposits first, then credit): when a new trade needs more
    money than the account holds, the shortfall (account currency) moves in from the wallet.
    Returns True if anything was moved."""
    if shortfall <= 0:
        return False
    need = shortfall if acct.currency == Currency.USD else shortfall / USC_PER_USD
    need = need.quantize(Decimal("0.01"), rounding=ROUND_UP)
    wallet = await lock_wallet(s, acct.user_id)
    real = min(need, await balance(s, wallet.number))
    bonus = min(need - real, await credit_balance(s, wallet.number))
    if real > 0:
        await transfer(s, user_id=acct.user_id, login=acct.login, amount_usd=real, to_account=True,
                       idempotency_key=key, state=_no_state)
    if bonus > 0:
        await _credit_transfer(s, acct=acct, usd=bonus, to_account=True, key=f"{key}:credit")
    return real > 0 or bonus > 0


async def sweep_to_wallet(s: AsyncSession, acct: TradingAccount, *, key: str) -> bool:
    """When an account has nothing open, its money and credit go back to the wallet, ready for any other
    account. Never raises: a failed sweep just leaves the money where it is."""
    try:
        await s.refresh(acct, ["balance", "credit"])
        if acct.status != AccountStatus.ACTIVE:
            return False
        moved = False
        if acct.balance > 0:
            usd = acct.balance if acct.currency == Currency.USD else acct.balance / USC_PER_USD
            usd = usd.quantize(Decimal("0.01"), rounding=ROUND_DOWN)
            if usd > 0:
                async with s.begin_nested():
                    await transfer(s, user_id=acct.user_id, login=acct.login, amount_usd=usd, to_account=False,
                                   idempotency_key=key, state=_no_state)
                moved = True
        # credit stays put while the balance is negative: a stop-out write-off uses it first
        if acct.credit > 0 and acct.balance >= 0:
            usd = acct.credit if acct.currency == Currency.USD else acct.credit / USC_PER_USD
            usd = usd.quantize(Decimal("0.01"), rounding=ROUND_DOWN)
            if usd > 0:
                async with s.begin_nested():
                    await _credit_transfer(s, acct=acct, usd=usd, to_account=False, key=f"{key}:credit")
                moved = True
        return moved
    except ApiError as exc:
        log.warning("sweep to wallet skipped for %s: %s", acct.login, exc.message)
        return False
