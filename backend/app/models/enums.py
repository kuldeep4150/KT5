"""Domain enumerations.

Stored as VARCHAR + CHECK constraints (not native PG enums) so that adding a
value is a cheap, transactional Alembic migration.
"""

from enum import StrEnum


# ---------------------------------------------------------------- users / auth
class UserRole(StrEnum):
    CLIENT = "CLIENT"
    DEALER = "DEALER"
    RISK_MANAGER = "RISK_MANAGER"
    ADMIN = "ADMIN"
    SUPERADMIN = "SUPERADMIN"


class UserStatus(StrEnum):
    PENDING = "PENDING"
    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"
    CLOSED = "CLOSED"


class KycStatus(StrEnum):
    NONE = "NONE"
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


# ------------------------------------------------------------------- accounts
class AccountType(StrEnum):
    STANDARD = "STANDARD"  # base currency USD
    CENT = "CENT"  # base currency USC (100 USC = 1 USD)


class Currency(StrEnum):
    USD = "USD"
    USC = "USC"


class AccountStatus(StrEnum):
    ACTIVE = "ACTIVE"
    READ_ONLY = "READ_ONLY"  # can log in, cannot trade
    DISABLED = "DISABLED"
    CLOSED = "CLOSED"


# ---------------------------------------------------------------- instruments
class AssetClass(StrEnum):
    FOREX = "FOREX"
    METAL = "METAL"
    INDEX = "INDEX"
    COMMODITY = "COMMODITY"
    CRYPTO = "CRYPTO"
    STOCK = "STOCK"
    OPTION = "OPTION"


class MarginCalcMode(StrEnum):
    # FOREX: margin = lots * contract_size / leverage           (in margin currency)
    # CFD:   margin = lots * contract_size * price / leverage   (in margin currency)
    FOREX = "FOREX"
    CFD = "CFD"


class SwapMode(StrEnum):
    POINTS = "POINTS"
    MONEY_PER_LOT = "MONEY_PER_LOT"
    DISABLED = "DISABLED"


class SymbolTradeMode(StrEnum):
    FULL = "FULL"
    LONG_ONLY = "LONG_ONLY"  # clients may open BUY positions only (options); closing is always allowed
    CLOSE_ONLY = "CLOSE_ONLY"
    DISABLED = "DISABLED"


class Timeframe(StrEnum):
    M1 = "M1"
    M5 = "M5"
    M15 = "M15"
    M30 = "M30"
    H1 = "H1"
    H4 = "H4"
    D1 = "D1"
    W1 = "W1"
    MN = "MN"


# -------------------------------------------------------------------- trading
class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(StrEnum):
    BUY = "BUY"  # market
    SELL = "SELL"  # market
    BUY_LIMIT = "BUY_LIMIT"
    SELL_LIMIT = "SELL_LIMIT"
    BUY_STOP = "BUY_STOP"
    SELL_STOP = "SELL_STOP"


PENDING_ORDER_TYPES = frozenset(
    {OrderType.BUY_LIMIT, OrderType.SELL_LIMIT, OrderType.BUY_STOP, OrderType.SELL_STOP}
)


class OrderAction(StrEnum):
    OPEN = "OPEN"  # opens a new position (hedging: always a new ticket)
    CLOSE = "CLOSE"  # closes (fully/partially) the position in orders.position_ticket


class OrderState(StrEnum):
    STARTED = "STARTED"  # accepted, being validated
    PLACED = "PLACED"  # pending order resting on server
    FILLED = "FILLED"
    PARTIAL = "PARTIAL"
    CANCELED = "CANCELED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


class OrderTimeInForce(StrEnum):
    GTC = "GTC"
    DAY = "DAY"
    SPECIFIED = "SPECIFIED"  # until orders.expiration_at


class TradeReason(StrEnum):
    CLIENT = "CLIENT"
    MOBILE = "MOBILE"
    SL = "SL"
    TP = "TP"
    STOP_OUT = "STOP_OUT"
    ADMIN = "ADMIN"
    EXPIRATION = "EXPIRATION"


class DealEntry(StrEnum):
    IN = "IN"
    OUT = "OUT"
    INOUT = "INOUT"  # reserved (netting only; not used in hedging mode)
    OUT_BY = "OUT_BY"  # close-by (reserved)


class PositionStatus(StrEnum):
    OPEN = "OPEN"
    CLOSED = "CLOSED"


class PositionEventType(StrEnum):
    OPENED = "OPENED"
    SLTP_MODIFIED = "SLTP_MODIFIED"
    PARTIAL_CLOSE = "PARTIAL_CLOSE"
    CLOSED = "CLOSED"
    SWAP_CHARGED = "SWAP_CHARGED"


# --------------------------------------------------------------------- ledger
class LedgerKind(StrEnum):
    ASSET = "ASSET"
    LIABILITY = "LIABILITY"
    EQUITY = "EQUITY"
    INCOME = "INCOME"
    EXPENSE = "EXPENSE"


class LedgerPurpose(StrEnum):
    # per trading account
    CLIENT_BALANCE = "CLIENT_BALANCE"  # LIABILITY: money owed to client
    CLIENT_CREDIT = "CLIENT_CREDIT"  # LIABILITY: bonus/credit (not withdrawable)
    # per user: the main wallet (USD). Deposits arrive here and withdrawals leave from here
    CLIENT_WALLET = "CLIENT_WALLET"  # LIABILITY
    WALLET_CREDIT = "WALLET_CREDIT"  # LIABILITY: bonus credit held in the wallet (tradable, never withdrawable)
    # house (one per currency)
    HOUSE_CASH = "HOUSE_CASH"  # ASSET: client money received
    HOUSE_CREDIT_FACILITY = "HOUSE_CREDIT_FACILITY"  # EXPENSE: credit granted
    HOUSE_TRADING_PNL = "HOUSE_TRADING_PNL"  # INCOME: B-book counterparty P&L
    HOUSE_COMMISSION = "HOUSE_COMMISSION"  # INCOME
    HOUSE_SWAP = "HOUSE_SWAP"  # INCOME (negative when paying swap)
    HOUSE_NEGATIVE_BALANCE = "HOUSE_NEGATIVE_BALANCE"  # EXPENSE: NBP write-offs
    HOUSE_ADJUSTMENT = "HOUSE_ADJUSTMENT"  # EQUITY: manual corrections
    FX_CONVERSION = "FX_CONVERSION"  # EQUITY: USD<->USC bridging


class JournalEntryType(StrEnum):
    DEPOSIT = "DEPOSIT"
    WITHDRAWAL = "WITHDRAWAL"
    CREDIT_IN = "CREDIT_IN"
    CREDIT_OUT = "CREDIT_OUT"
    TRADE_PNL = "TRADE_PNL"
    COMMISSION = "COMMISSION"
    SWAP = "SWAP"
    NEGATIVE_BALANCE_RESET = "NEGATIVE_BALANCE_RESET"
    ADJUSTMENT = "ADJUSTMENT"
    TRANSFER = "TRANSFER"
    REVERSAL = "REVERSAL"


# --------------------------------------------------------------- bridge/risk
class BridgeStatus(StrEnum):
    CONNECTED = "CONNECTED"
    DEGRADED = "DEGRADED"
    DISCONNECTED = "DISCONNECTED"


class BridgeEventType(StrEnum):
    CONNECT = "CONNECT"
    DISCONNECT = "DISCONNECT"
    HEARTBEAT_TIMEOUT = "HEARTBEAT_TIMEOUT"
    SEQUENCE_GAP = "SEQUENCE_GAP"
    INVALID_TICK = "INVALID_TICK"
    AUTH_FAILED = "AUTH_FAILED"
    SYMBOL_SPEC = "SYMBOL_SPEC"
    STALE = "STALE"
    RECOVERED = "RECOVERED"
    SPIKE_HELD = "SPIKE_HELD"  # suspicious jump; symbol SUSPECT until confirmed
    SPIKE_CONFIRMED = "SPIKE_CONFIRMED"  # new level confirmed by consecutive ticks
    SPIKE_REJECTED = "SPIKE_REJECTED"  # price returned: the jump was a glitch


class RiskEventType(StrEnum):
    MARGIN_CALL = "MARGIN_CALL"
    MARGIN_CALL_CLEARED = "MARGIN_CALL_CLEARED"
    STOP_OUT = "STOP_OUT"
    LIQUIDATION = "LIQUIDATION"
    NEGATIVE_BALANCE_RESET = "NEGATIVE_BALANCE_RESET"
    EXPOSURE_LIMIT_BREACH = "EXPOSURE_LIMIT_BREACH"


class AlertDirection(StrEnum):
    ABOVE = "ABOVE"  # fires when the bid reaches the price from below
    BELOW = "BELOW"


class AlertStatus(StrEnum):
    ACTIVE = "ACTIVE"
    TRIGGERED = "TRIGGERED"


class SupportSender(StrEnum):
    CLIENT = "CLIENT"
    BOT = "BOT"
    STAFF = "STAFF"


class CryptoNetwork(StrEnum):
    TRC20 = "TRC20"  # USDT on TRON
    BEP20 = "BEP20"  # USDT on BNB Smart Chain


class DepositStatus(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class WithdrawalStatus(StrEnum):
    PENDING = "PENDING"  # the money has left the account and waits to be paid
    PAID = "PAID"
    REJECTED = "REJECTED"  # the money went back


class ActorType(StrEnum):
    USER = "USER"
    ADMIN = "ADMIN"
    SYSTEM = "SYSTEM"
