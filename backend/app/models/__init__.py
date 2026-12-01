"""Import every model so Base.metadata is complete (Alembic relies on this)."""

from app.db.base import Base
from app.models.account import AccountGroup, LeverageTier, TradingAccount
from app.models.alert import PriceAlert
from app.models.deposit import DepositRequest, DepositWallet
from app.models.email_code import EmailCode
from app.models.email_setting import EmailSetting
from app.models.instrument import GroupSymbol, Instrument, InstrumentSession
from app.models.ledger import JournalEntry, JournalLine, LedgerAccount
from app.models.market import Bar, BridgeEvent, BridgeSource, Tick
from app.models.risk import AuditLog, ExposureLimit, RiskEvent
from app.models.support import SupportMessage, SupportThread
from app.models.trading import Deal, Order, Position, PositionEvent, SwapCharge
from app.models.user import RefreshToken, User
from app.models.wallet import Wallet
from app.models.withdrawal import WithdrawalRequest

__all__ = [
    "EmailSetting",
    "SupportMessage",
    "SupportThread",
    "EmailCode",
    "AccountGroup",
    "AuditLog",
    "Bar",
    "Base",
    "BridgeEvent",
    "BridgeSource",
    "Deal",
    "DepositRequest",
    "DepositWallet",
    "ExposureLimit",
    "GroupSymbol",
    "Instrument",
    "InstrumentSession",
    "JournalEntry",
    "JournalLine",
    "LedgerAccount",
    "LeverageTier",
    "Order",
    "Position",
    "PositionEvent",
    "PriceAlert",
    "RefreshToken",
    "RiskEvent",
    "SwapCharge",
    "Tick",
    "TradingAccount",
    "User",
    "Wallet",
    "WithdrawalRequest",
]
