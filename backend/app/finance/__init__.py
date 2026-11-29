"""KT5 financial library: pure Decimal arithmetic, no IO.

Rules (docs/architecture.md section 6):
* Never float. Every input is Decimal (or int); every output is Decimal.
* Compute at full precision; quantize ONLY final money amounts (2 dp,
  ROUND_HALF_EVEN) and prices (instrument digits).
"""
