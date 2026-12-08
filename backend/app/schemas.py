"""API request/response models. Money is serialized as strings (Decimal), never floats."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.security import PASSWORD_MAX, PASSWORD_MIN
from app.models.enums import (
    AccountStatus,
    AccountType,
    Currency,
    DealEntry,
    KycStatus,
    OrderAction,
    OrderState,
    OrderTimeInForce,
    OrderType,
    Side,
    TradeReason,
    UserRole,
    UserStatus,
)

Password = Field(min_length=PASSWORD_MIN, max_length=PASSWORD_MAX)
Country = Field(default=None, pattern=r"^[A-Za-z]{2}$")
Phone = Field(default=None, pattern=r"^\+?[0-9 ()-]{6,24}$")


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# ------------------------------------------------------------------ auth
class RegisterIn(_In):
    email: EmailStr
    password: str = Password
    full_name: str = Field(min_length=1, max_length=200)
    country: str | None = Country
    # a mobile number with its country code, kept without spaces or punctuation
    phone: str = Field(max_length=24)
    # optional: the referral code of the person who invited this user
    referral_code: str | None = Field(default=None, max_length=16, pattern=r"^[A-Za-z0-9]{4,16}$")

    @field_validator("phone")
    @classmethod
    def _mobile(cls, value: str) -> str:
        number = re.sub(r"[ ()-]", "", value)
        if not re.fullmatch(r"\+[1-9][0-9]{7,14}", number):
            raise ValueError("enter the mobile number with its country code, such as +91 98765 43210")
        return number


class VerifyEmailIn(_In):
    email: EmailStr
    password: str = Field(min_length=1, max_length=PASSWORD_MAX)
    code: str = Field(pattern=r"^[0-9]{6}$")


class ResendCodeIn(_In):
    email: EmailStr
    password: str = Field(min_length=1, max_length=PASSWORD_MAX)


class LoginIn(_In):
    # an email address, or the client ID (digits)
    email: str = Field(min_length=3, max_length=320, pattern=r"^([0-9]{4,12}|[^@\s]+@[^@\s]+)$")
    password: str = Field(min_length=1, max_length=PASSWORD_MAX)
    code: str | None = Field(default=None, max_length=32)  # second step, when it is switched on


class MfaSetupIn(_In):
    password: str = Field(min_length=1, max_length=PASSWORD_MAX)


class MfaSetupOut(BaseModel):
    secret: str
    uri: str


class MfaEnableIn(_In):
    code: str = Field(min_length=6, max_length=32)
    refresh_token: str | None = Field(default=None, max_length=200)  # the session to keep signed in


class MfaEnableOut(BaseModel):
    recovery_codes: list[str]


class MfaDisableIn(_In):
    password: str = Field(min_length=1, max_length=PASSWORD_MAX)
    code: str = Field(min_length=6, max_length=32)


class RefreshIn(_In):
    refresh_token: str = Field(min_length=10, max_length=200)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    refresh_token: str
    refresh_expires_in: int


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    email: str
    full_name: str
    country: str | None
    phone: str | None
    role: UserRole
    status: UserStatus
    kyc_status: KycStatus
    created_at: datetime
    last_login_at: datetime | None
    mfa_enabled: bool = False
    email_pending: bool = False
    referral_code: str | None = None
    client_id: int | None = None


class RegisterOut(UserOut):
    verification_required: bool = False
    email_sent: bool = False


# ------------------------------------------------------------------ accounts
class OpenAccountIn(_In):
    account_type: AccountType
    leverage: int | None = Field(default=None, ge=1, le=2000)


class AccountOut(BaseModel):
    login: int
    account_type: AccountType
    currency: Currency
    group: str
    leverage: int
    status: AccountStatus
    trade_allowed: bool
    balance: Decimal
    credit: Decimal
    created_at: datetime


class PositionValueOut(BaseModel):
    ticket: int
    price_current: Decimal | None
    profit: Decimal | None


class AccountStateOut(BaseModel):
    login: int
    currency: Currency
    balance: Decimal
    credit: Decimal
    floating: Decimal
    swap: Decimal
    equity: Decimal
    margin: Decimal
    free_margin: Decimal
    margin_level: Decimal | None  # %, null when no margin is used
    complete: bool  # false: some open position couldn't be priced; equity is partial
    margin_call: bool  # the risk engine flagged this account (margin level below the margin-call level)
    unpriced: list[str]
    min_close_seconds: int = 0  # the group's minimum holding time before a client may close a trade
    positions: list[PositionValueOut]


class LedgerLineOut(BaseModel):
    entry_id: int
    posted_at: datetime
    entry_type: str
    description: str
    reference: str | None
    ledger: str  # BALANCE | CREDIT
    amount: Decimal  # signed, client's view
    balance_after: Decimal  # running total of that ledger after this line


# ------------------------------------------------------------------ trading
class OrderIn(_In):
    symbol: str = Field(min_length=1, max_length=32)
    type: OrderType
    volume: Decimal = Field(gt=0, max_digits=14, decimal_places=4)
    price: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=8)
    sl: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=8)
    tp: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=8)
    deviation: int | None = Field(default=None, ge=0, le=100_000)
    time_in_force: OrderTimeInForce = OrderTimeInForce.GTC
    expiration: datetime | None = None
    client_request_id: str | None = Field(default=None, min_length=1, max_length=64)
    comment: str | None = Field(default=None, max_length=64)


class CloseIn(_In):
    volume: Decimal | None = Field(default=None, gt=0, max_digits=14, decimal_places=4)
    price: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=8)
    deviation: int | None = Field(default=None, ge=0, le=100_000)
    client_request_id: str | None = Field(default=None, min_length=1, max_length=64)


class StopsIn(_In):
    """Both fields are always set: null removes that level."""
    sl: Decimal | None = Field(gt=0, max_digits=18, decimal_places=8)
    tp: Decimal | None = Field(gt=0, max_digits=18, decimal_places=8)


class ModifyOrderIn(StopsIn):
    price: Decimal = Field(gt=0, max_digits=18, decimal_places=8)


class ExecResultOut(BaseModel):
    order_ticket: int
    state: OrderState
    position_ticket: int | None
    deal_ticket: int | None
    price: Decimal | None
    volume: Decimal
    slippage_points: Decimal | None
    profit: Decimal | None
    balance: Decimal
    replay: bool


class PositionOut(BaseModel):
    ticket: int
    symbol: str
    side: Side
    volume: Decimal
    price_open: Decimal
    sl: Decimal | None
    tp: Decimal | None
    margin: Decimal
    commission: Decimal
    swap: Decimal
    opened_at: datetime
    price_current: Decimal | None
    profit: Decimal | None


class OrderOut(BaseModel):
    ticket: int
    symbol: str
    type: OrderType
    action: OrderAction
    state: OrderState
    reason: TradeReason
    volume_initial: Decimal
    volume_current: Decimal
    price_trigger: Decimal | None
    price_requested: Decimal | None
    price_fill: Decimal | None
    sl: Decimal | None
    tp: Decimal | None
    time_in_force: OrderTimeInForce
    expiration_at: datetime | None
    position_ticket: int | None
    reject_code: str | None
    reject_message: str | None
    created_at: datetime
    done_at: datetime | None


class DealOut(BaseModel):
    ticket: int
    order_ticket: int
    position_ticket: int
    symbol: str
    side: Side
    entry: DealEntry
    reason: TradeReason
    volume: Decimal
    price: Decimal
    price_requested: Decimal | None
    slippage_points: Decimal | None
    profit: Decimal
    commission: Decimal
    swap: Decimal
    executed_at: datetime


# ------------------------------------------------------------------ admin
class AdminUserOut(UserOut):
    accounts: int = 0
    referred_by_email: str | None = None
    referred_by_name: str | None = None
    referred_by_code: str | None = None
    referred_count: int = 0
    owner_admin_id: uuid.UUID | None = None
    owner_email: str | None = None


class ActivateIn(_In):
    client_id: int = Field(ge=1, le=999_999_999_999)
    code: str = Field(min_length=6, max_length=16, pattern=r"^[A-Za-z0-9]+$")
    password: str = Password


class CreateClientIdIn(_In):
    full_name: str = Field(min_length=1, max_length=200)
    phone: str | None = Phone
    email: EmailStr | None = None
    owner_admin_id: uuid.UUID | None = None  # SUPERADMIN only: the sub-broker this ID belongs to


class ClientIdOut(BaseModel):
    user_id: uuid.UUID
    client_id: int
    full_name: str
    phone: str | None
    email: str | None  # none when the admin gave no address
    created_at: datetime
    created_by: str | None
    activated_at: datetime | None
    waiting: bool  # not activated yet
    code_expired: bool = False
    accounts: int = 0


class ClientIdCreated(ClientIdOut):
    activation_code: str  # shown once; only its hash is kept


class ReferralItem(BaseModel):
    name: str
    joined_at: datetime


class MyReferrals(BaseModel):
    code: str
    count: int
    items: list[ReferralItem]


class AdminUserDetail(UserOut):
    accounts: list[AccountOut] = []


class AdminUserPatch(_In):
    status: UserStatus | None = None
    role: UserRole | None = None
    kyc_status: KycStatus | None = None
    full_name: str | None = Field(default=None, min_length=1, max_length=200)
    country: str | None = Country
    phone: str | None = Phone
    owner_admin_id: uuid.UUID | None = None  # SUPERADMIN only; null = the company's own client


class AdminSetPasswordIn(_In):
    password: str = Password


class AdminAccountPatch(_In):
    status: AccountStatus | None = None
    trade_allowed: bool | None = None
    leverage: int | None = Field(default=None, ge=1, le=2000)
    # per lot opened, in account currency; null goes back to the group's
    commission_per_lot: Decimal | None = Field(default=None, ge=0, le=10_000, max_digits=9, decimal_places=2)
    comment: str | None = Field(default=None, max_length=255)


class Page[T](BaseModel):
    items: list[T]
    total: int
    limit: int
    offset: int
