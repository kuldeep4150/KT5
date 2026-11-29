"""Database-enforced ledger invariants. Requires a migrated, disposable Postgres:

    docker compose -f ../infra/docker-compose.dev.yml up -d
    KT5_DATABASE_URL=postgresql+asyncpg://kt5:kt5@localhost:5432/kt5 alembic upgrade head
    KT5_TEST_DATABASE_URL=postgresql://kt5:kt5@localhost:5432/kt5 pytest -m db

Every test runs inside a transaction that is rolled back.
"""

import os
import uuid

import pytest

psycopg2 = pytest.importorskip("psycopg2")
DSN = os.environ.get("KT5_TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]


@pytest.fixture
def cur():
    conn = psycopg2.connect(DSN)
    conn.autocommit = False
    c = conn.cursor()
    yield c
    conn.rollback()
    conn.close()


def _account(cur, currency="USD"):
    acct_type = "STANDARD" if currency == "USD" else "CENT"
    group = "STANDARD-USD" if currency == "USD" else "CENT-USC"
    user_id = str(uuid.uuid4())
    cur.execute(
        "INSERT INTO users (id, email, password_hash, full_name, role, status, kyc_status) "
        "VALUES (%s, %s, 'x', 'Test', 'CLIENT', 'ACTIVE', 'NONE')",
        (user_id, f"{user_id}@test.local"),
    )
    cur.execute(
        "INSERT INTO trading_accounts (user_id, group_id, account_type, currency, leverage, status, "
        "trade_allowed, is_demo, version, margin_call_active, digits_display) "
        "SELECT %s, id, %s, %s, 100, 'ACTIVE', true, false, 0, false, 2 FROM account_groups WHERE name = %s "
        "RETURNING login",
        (user_id, acct_type, currency, group),
    )
    login = cur.fetchone()[0]
    for purpose in ("CLIENT_BALANCE", "CLIENT_CREDIT"):
        cur.execute(
            "INSERT INTO ledger_accounts (code, name, kind, purpose, currency, trading_account_login) "
            "VALUES (%s, %s, 'LIABILITY', %s, %s, %s)",
            (f"CLIENT:{login}:{purpose}", purpose, purpose, currency, login),
        )
    return login


def _ledger(cur, code):
    cur.execute("SELECT id FROM ledger_accounts WHERE code = %s", (code,))
    return cur.fetchone()[0]


def _post(cur, lines, currency="USD", login=None):
    cur.execute(
        "INSERT INTO journal_entries (entry_type, trading_account_login, idempotency_key, description) "
        "VALUES ('DEPOSIT', %s, %s, 'test') RETURNING id",
        (login, str(uuid.uuid4())),
    )
    entry = cur.fetchone()[0]
    for ledger_id, debit, credit in lines:
        cur.execute(
            "INSERT INTO journal_lines (entry_id, ledger_account_id, currency, debit, credit) "
            "VALUES (%s, %s, %s, %s, %s)",
            (entry, ledger_id, currency, debit, credit),
        )
    return entry


def test_deposit_projects_onto_account_balance(cur):
    login = _account(cur)
    _post(cur, [(_ledger(cur, "HOUSE:USD:CASH"), 1000, 0),
                (_ledger(cur, f"CLIENT:{login}:CLIENT_BALANCE"), 0, 1000)], login=login)
    cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
    cur.execute("SELECT balance FROM trading_accounts WHERE login = %s", (login,))
    assert cur.fetchone()[0] == 1000
    cur.execute("SELECT count(*) FROM v_account_balance_drift WHERE login = %s", (login,))
    assert cur.fetchone()[0] == 0


def test_unbalanced_entry_rejected(cur):
    login = _account(cur)
    _post(cur, [(_ledger(cur, "HOUSE:USD:CASH"), 1000, 0),
                (_ledger(cur, f"CLIENT:{login}:CLIENT_BALANCE"), 0, 999)], login=login)
    with pytest.raises(psycopg2.Error, match="unbalanced"):
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")


def test_single_line_entry_rejected(cur):
    _post(cur, [(_ledger(cur, "HOUSE:USD:CASH"), 10, 0)])
    with pytest.raises(psycopg2.Error, match="at least 2"):
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")


def test_currency_mismatch_rejected(cur):
    login = _account(cur, "USC")
    with pytest.raises(psycopg2.Error, match="does not match"):
        _post(cur, [(_ledger(cur, "HOUSE:USD:CASH"), 10, 0),
                    (_ledger(cur, f"CLIENT:{login}:CLIENT_BALANCE"), 0, 10)], currency="USD")


def test_direct_balance_update_rejected(cur):
    login = _account(cur)
    with pytest.raises(psycopg2.Error, match="only change via journal"):
        cur.execute("UPDATE trading_accounts SET balance = 1000000 WHERE login = %s", (login,))


def test_journal_lines_are_immutable(cur):
    login = _account(cur)
    entry = _post(cur, [(_ledger(cur, "HOUSE:USD:CASH"), 5, 0),
                        (_ledger(cur, f"CLIENT:{login}:CLIENT_BALANCE"), 0, 5)], login=login)
    with pytest.raises(psycopg2.Error, match="append-only"):
        cur.execute("UPDATE journal_lines SET credit = 6 WHERE entry_id = %s", (entry,))


def test_cent_deposit_via_fx_conversion_balances_per_currency(cur):
    """$10 deposit into a cent account = 1000 USC."""
    login = _account(cur, "USC")
    cur.execute(
        "INSERT INTO journal_entries (entry_type, trading_account_login, idempotency_key, description) "
        "VALUES ('DEPOSIT', %s, %s, 'cent') RETURNING id", (login, str(uuid.uuid4())))
    entry = cur.fetchone()[0]
    rows = [
        (_ledger(cur, "HOUSE:USD:CASH"), "USD", 10, 0),
        (_ledger(cur, "HOUSE:USD:FX_CONVERSION"), "USD", 0, 10),
        (_ledger(cur, "HOUSE:USC:FX_CONVERSION"), "USC", 1000, 0),
        (_ledger(cur, f"CLIENT:{login}:CLIENT_BALANCE"), "USC", 0, 1000),
    ]
    for lid, ccy, d, c in rows:
        cur.execute("INSERT INTO journal_lines (entry_id, ledger_account_id, currency, debit, credit) "
                    "VALUES (%s, %s, %s, %s, %s)", (entry, lid, ccy, d, c))
    cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
    cur.execute("SELECT balance FROM trading_accounts WHERE login = %s", (login,))
    assert cur.fetchone()[0] == 1000


def test_hedging_allows_opposite_positions_same_symbol(cur):
    login = _account(cur)
    cur.execute("SELECT id FROM instruments WHERE symbol = 'EURUSD'")
    inst = cur.fetchone()[0]
    for side in ("BUY", "SELL", "BUY"):
        cur.execute(
            "INSERT INTO orders (account_login, instrument_id, order_type, action, state, reason, "
            "time_in_force, volume_initial, volume_current) "
            "VALUES (%s, %s, %s, 'OPEN', 'FILLED', 'CLIENT', 'GTC', 0.1, 0) RETURNING ticket",
            (login, inst, side),
        )
        order = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO positions (account_login, instrument_id, side, status, volume_initial, volume, "
            "price_open, margin, commission, swap, realized_profit, opening_order_ticket, version, "
            "opened_at) "
            "VALUES (%s, %s, %s, 'OPEN', 0.1, 0.1, 1.08000, 108, 0, 0, 0, %s, 0, now())",
            (login, inst, side, order),
        )
    cur.execute("SELECT count(*) FROM positions WHERE account_login = %s AND status = 'OPEN'", (login,))
    assert cur.fetchone()[0] == 3
