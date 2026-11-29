"""Opening trading accounts (Standard = USD, Cent = USC).

Each account is created together with its two client ledger accounts
(CLIENT_BALANCE, CLIENT_CREDIT) in one transaction, so an account can never
exist without the ledger rows its balance is projected from. The new account's
balance/credit are 0; money only arrives through journal postings (Phase E).
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import ApiError
from app.models import AccountGroup, LedgerAccount, TradingAccount, User
from app.models.enums import (
    AccountStatus,
    AccountType,
    ActorType,
    LedgerKind,
    LedgerPurpose,
    UserStatus,
)
from app.services.audit import audit


def group_name_for(account_type: AccountType) -> str:
    st = get_settings()
    return st.standard_group if account_type == AccountType.STANDARD else st.cent_group


async def open_account(s: AsyncSession, *, user: User, account_type: AccountType, leverage: int | None,
                       actor_user_id=None, actor_type: ActorType = ActorType.USER,
                       ip: str | None = None) -> TradingAccount:
    st = get_settings()
    # lock the user row: serializes concurrent opens, so the per-user cap holds
    locked = await s.scalar(select(User).where(User.id == user.id).with_for_update())
    if locked is None or locked.status != UserStatus.ACTIVE:
        raise ApiError(403, "ACCOUNT_DISABLED", "user is not active")
    count = await s.scalar(select(func.count()).select_from(TradingAccount)
                           .where(TradingAccount.user_id == user.id))
    if (count or 0) >= st.max_accounts_per_user:
        raise ApiError(409, "ACCOUNT_LIMIT", f"at most {st.max_accounts_per_user} accounts per user")

    group = await s.scalar(select(AccountGroup).where(AccountGroup.name == group_name_for(account_type),
                                                      AccountGroup.is_active.is_(True)))
    if group is None or group.account_type != account_type:
        raise ApiError(503, "GROUP_UNAVAILABLE", f"no active group for {account_type.value} accounts")
    lev = group.default_leverage if leverage is None else leverage
    if not 1 <= lev <= group.max_leverage:
        raise ApiError(422, "INVALID_LEVERAGE", f"leverage must be between 1 and {group.max_leverage}")

    acct = TradingAccount(user_id=user.id, group_id=group.id, account_type=account_type,
                          currency=group.currency, leverage=lev, status=AccountStatus.ACTIVE,
                          trade_allowed=True, is_demo=False)
    s.add(acct)
    await s.flush()  # assigns the login
    for purpose in (LedgerPurpose.CLIENT_BALANCE, LedgerPurpose.CLIENT_CREDIT):
        s.add(LedgerAccount(code=f"CLIENT:{acct.login}:{purpose.value}",
                            name=f"{acct.login} {purpose.value.replace('_', ' ').lower()}",
                            kind=LedgerKind.LIABILITY, purpose=purpose, currency=group.currency,
                            trading_account_login=acct.login))
    await s.flush()
    audit(s, actor_type=actor_type, actor_user_id=actor_user_id or user.id, action="account.open",
          entity_type="trading_account", entity_id=str(acct.login),
          after={"user_id": user.id, "type": account_type, "currency": group.currency,
                 "group": group.name, "leverage": lev}, ip=ip)
    return acct


async def accounts_for_user(s: AsyncSession, user_id) -> list[tuple[TradingAccount, str]]:
    rows = await s.execute(select(TradingAccount, AccountGroup.name)
                           .join(AccountGroup, AccountGroup.id == TradingAccount.group_id)
                           .where(TradingAccount.user_id == user_id)
                           .order_by(TradingAccount.login))
    return [(a, g) for a, g in rows.all()]
