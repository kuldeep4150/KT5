"""Money rounding and the USD/USC relationship."""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

CENT = Decimal("0.01")
ZERO = Decimal("0")
HUNDRED = Decimal("100")
MAX_AMOUNT = Decimal("1000000000000.00")  # 1e12 per operation

# Cent accounts: 100 USC = 1 USD, fixed. USC is not a market currency.
USC_PER_USD = HUNDRED


class MoneyError(ValueError):
    pass


def q_money(x: Decimal) -> Decimal:
    """Quantize a computed money amount to 2 dp, banker's rounding (unbiased over many trades)."""
    return x.quantize(CENT, rounding=ROUND_HALF_EVEN)


def q_price(x: Decimal, digits: int) -> Decimal:
    return x.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_EVEN)


def parse_amount(value: Decimal | str | int) -> Decimal:
    """Validate a user/admin-entered amount: positive, at most 2 decimals, never rounded.

    Silently rounding 10.005 would credit money nobody asked for, so it's rejected.
    """
    try:
        d = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise MoneyError(f"not a number: {value!r}") from None
    if not d.is_finite():
        raise MoneyError("amount must be finite")
    if d <= 0:
        raise MoneyError("amount must be positive")
    # money columns are NUMERIC(18, 2) (< 1e16) and cent accounts multiply by 100:
    # cap well inside that so a valid-looking amount can never overflow a column.
    # Checked BEFORE quantize, which raises on numbers beyond Decimal's precision.
    if d > MAX_AMOUNT:
        raise MoneyError(f"amount exceeds the maximum of {MAX_AMOUNT}")
    if d != d.quantize(CENT):
        raise MoneyError("amount can have at most 2 decimal places")
    return d.quantize(CENT)
