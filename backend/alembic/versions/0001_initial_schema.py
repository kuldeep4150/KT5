"""initial schema: users, accounts, instruments, market data, orders/deals/positions, ledger, risk

Revision ID: 0001
Revises:
Create Date: 2026-11-28

Table DDL rendered from app.models by scripts/render_initial_schema.py.
Trigger SQL (ledger and append-only invariants) is hand-written below.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APPEND_ONLY_TABLES = (
    "journal_entries",
    "journal_lines",
    "deals",
    "position_events",
    "risk_events",
    "audit_log",
)

TRIGGERS_SQL = r"""
-- ------------------------------------------------------------------------
-- 1. Append-only tables: UPDATE / DELETE / TRUNCATE are forbidden.
-- ------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION kt5_forbid_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'KT5: % on % is forbidden (append-only table)', TG_OP, TG_TABLE_NAME
        USING ERRCODE = 'restrict_violation';
END $$;

-- ------------------------------------------------------------------------
-- 2. Journal line currency must match its ledger account currency.
-- ------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION kt5_ledger_check_line() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_currency varchar;
BEGIN
    SELECT currency INTO v_currency FROM ledger_accounts WHERE id = NEW.ledger_account_id;
    IF v_currency IS DISTINCT FROM NEW.currency THEN
        RAISE EXCEPTION 'KT5: journal line currency % does not match ledger account % currency %',
            NEW.currency, NEW.ledger_account_id, v_currency
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_journal_lines_check
    BEFORE INSERT ON journal_lines
    FOR EACH ROW EXECUTE FUNCTION kt5_ledger_check_line();

-- ------------------------------------------------------------------------
-- 3. Posting: project CLIENT_BALANCE / CLIENT_CREDIT lines onto
--    trading_accounts.balance / credit (liability: credit - debit).
-- ------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION kt5_ledger_apply_line() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_purpose varchar;
    v_login   bigint;
    v_delta   numeric(18, 2);
BEGIN
    SELECT purpose, trading_account_login INTO v_purpose, v_login
      FROM ledger_accounts WHERE id = NEW.ledger_account_id;
    IF v_login IS NULL THEN
        RETURN NULL;  -- house account: balance derived by view
    END IF;
    v_delta := NEW.credit - NEW.debit;
    IF v_purpose = 'CLIENT_BALANCE' THEN
        UPDATE trading_accounts SET balance = balance + v_delta, version = version + 1
         WHERE login = v_login;
    ELSIF v_purpose = 'CLIENT_CREDIT' THEN
        UPDATE trading_accounts SET credit = credit + v_delta, version = version + 1
         WHERE login = v_login;
    END IF;
    RETURN NULL;
END $$;

CREATE TRIGGER trg_journal_lines_apply
    AFTER INSERT ON journal_lines
    FOR EACH ROW EXECUTE FUNCTION kt5_ledger_apply_line();

-- ------------------------------------------------------------------------
-- 4. Every journal entry has >= 2 lines and balances per currency.
--    Deferred to COMMIT so lines can be inserted one by one.
-- ------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION kt5_ledger_check_entry_balanced() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_entry bigint;
    v_lines int;
    v_bad   record;
BEGIN
    IF TG_TABLE_NAME = 'journal_entries' THEN
        v_entry := NEW.id;
    ELSE
        v_entry := NEW.entry_id;
    END IF;

    SELECT count(*) INTO v_lines FROM journal_lines WHERE entry_id = v_entry;
    IF v_lines < 2 THEN
        RAISE EXCEPTION 'KT5: journal entry % has % line(s); at least 2 required', v_entry, v_lines
            USING ERRCODE = 'check_violation';
    END IF;

    SELECT currency, sum(debit) AS d, sum(credit) AS c INTO v_bad
      FROM journal_lines WHERE entry_id = v_entry
     GROUP BY currency HAVING sum(debit) <> sum(credit) LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION 'KT5: journal entry % unbalanced in %: debit % <> credit %',
            v_entry, v_bad.currency, v_bad.d, v_bad.c
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER trg_journal_entries_balanced
    AFTER INSERT ON journal_entries
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION kt5_ledger_check_entry_balanced();

CREATE CONSTRAINT TRIGGER trg_journal_lines_balanced
    AFTER INSERT ON journal_lines
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION kt5_ledger_check_entry_balanced();

-- ------------------------------------------------------------------------
-- 5. trading_accounts.balance / credit: never written directly.
--    Allowed only when nested inside the posting trigger (depth >= 2).
-- ------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION kt5_guard_account_projection() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.balance <> 0 OR NEW.credit <> 0 THEN
            RAISE EXCEPTION 'KT5: new trading account % must start with zero balance/credit; post a journal entry',
                NEW.login USING ERRCODE = 'restrict_violation';
        END IF;
    ELSIF (NEW.balance IS DISTINCT FROM OLD.balance OR NEW.credit IS DISTINCT FROM OLD.credit)
          AND pg_trigger_depth() < 2 THEN
        RAISE EXCEPTION 'KT5: trading_accounts.balance/credit of % may only change via journal postings',
            NEW.login USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_trading_accounts_guard
    BEFORE INSERT OR UPDATE ON trading_accounts
    FOR EACH ROW EXECUTE FUNCTION kt5_guard_account_projection();

-- ------------------------------------------------------------------------
-- 6. Views: ledger balances and projection reconciliation.
-- ------------------------------------------------------------------------
CREATE VIEW v_ledger_account_balances AS
SELECT la.id,
       la.code,
       la.kind,
       la.purpose,
       la.currency,
       la.trading_account_login,
       COALESCE(SUM(CASE WHEN la.kind IN ('ASSET', 'EXPENSE')
                         THEN jl.debit - jl.credit
                         ELSE jl.credit - jl.debit END), 0)::numeric(18, 2) AS balance
  FROM ledger_accounts la
  LEFT JOIN journal_lines jl ON jl.ledger_account_id = la.id
 GROUP BY la.id;

-- Rows here mean the projection drifted from the ledger: alert on any row.
CREATE VIEW v_account_balance_drift AS
SELECT ta.login,
       ta.balance AS projected_balance,
       COALESCE(b.balance, 0) AS ledger_balance,
       ta.credit  AS projected_credit,
       COALESCE(c.balance, 0) AS ledger_credit
  FROM trading_accounts ta
  LEFT JOIN v_ledger_account_balances b
         ON b.trading_account_login = ta.login AND b.purpose = 'CLIENT_BALANCE'
  LEFT JOIN v_ledger_account_balances c
         ON c.trading_account_login = ta.login AND c.purpose = 'CLIENT_CREDIT'
 WHERE ta.balance <> COALESCE(b.balance, 0) OR ta.credit <> COALESCE(c.balance, 0);
"""

DROP_TRIGGERS_SQL = r"""
DROP VIEW IF EXISTS v_account_balance_drift;
DROP VIEW IF EXISTS v_ledger_account_balances;
DROP TRIGGER IF EXISTS trg_trading_accounts_guard ON trading_accounts;
DROP TRIGGER IF EXISTS trg_journal_lines_balanced ON journal_lines;
DROP TRIGGER IF EXISTS trg_journal_entries_balanced ON journal_entries;
DROP TRIGGER IF EXISTS trg_journal_lines_apply ON journal_lines;
DROP TRIGGER IF EXISTS trg_journal_lines_check ON journal_lines;
"""


def _statements(sql: str) -> list[str]:
    """Split a SQL script into single statements, keeping $$...$$ bodies intact.

    asyncpg runs each op.execute() as one prepared statement, which Postgres
    refuses when it holds more than one command, so scripts must be split.
    """
    out: list[str] = []
    buf: list[str] = []
    in_dollar = False
    i = 0
    while i < len(sql):
        if sql.startswith("$$", i):
            in_dollar = not in_dollar
            buf.append("$$")
            i += 2
            continue
        ch = sql[i]
        if ch == "-" and not in_dollar and sql.startswith("--", i):  # line comment
            j = sql.find("\n", i)
            i = len(sql) if j < 0 else j
            continue
        if ch == ";" and not in_dollar:
            stmt = "".join(buf).strip()
            if stmt:
                out.append(stmt)
            buf = []
        else:
            buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        out.append(tail)
    return out


def _execute_script(sql: str) -> None:
    for stmt in _statements(sql):
        op.execute(stmt)


def _append_only_sql(table: str) -> str:
    return (
        f"CREATE TRIGGER trg_{table}_no_update_delete BEFORE UPDATE OR DELETE ON {table} "
        f"FOR EACH ROW EXECUTE FUNCTION kt5_forbid_mutation();\n"
        f"CREATE TRIGGER trg_{table}_no_truncate BEFORE TRUNCATE ON {table} "
        f"FOR EACH STATEMENT EXECUTE FUNCTION kt5_forbid_mutation();"
    )


def upgrade() -> None:
    op.create_table('account_groups',
    sa.Column('id', sa.Integer(), sa.Identity(always=False), nullable=False),
    sa.Column('name', sa.String(length=64), nullable=False),
    sa.Column('account_type', sa.Enum('STANDARD', 'CENT', name='accounttype', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('currency', sa.Enum('USD', 'USC', name='currency', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('default_leverage', sa.Integer(), nullable=False),
    sa.Column('max_leverage', sa.Integer(), nullable=False),
    sa.Column('margin_call_level', sa.Numeric(precision=10, scale=4), nullable=False),
    sa.Column('stop_out_level', sa.Numeric(precision=10, scale=4), nullable=False),
    sa.Column('commission_per_lot', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('negative_balance_protection', sa.Boolean(), nullable=False),
    sa.Column('is_active', sa.Boolean(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("(account_type = 'STANDARD' AND currency = 'USD') OR (account_type = 'CENT' AND currency = 'USC')", name=op.f('ck_account_groups_type_currency')),
    sa.CheckConstraint('commission_per_lot >= 0', name=op.f('ck_account_groups_commission_nonneg')),
    sa.CheckConstraint('default_leverage BETWEEN 1 AND max_leverage', name=op.f('ck_account_groups_default_leverage')),
    sa.CheckConstraint('max_leverage BETWEEN 1 AND 3000', name=op.f('ck_account_groups_max_leverage')),
    sa.CheckConstraint('stop_out_level >= 0 AND stop_out_level < margin_call_level', name=op.f('ck_account_groups_margin_levels')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_account_groups')),
    sa.UniqueConstraint('name', name=op.f('uq_account_groups_name'))
    )
    op.create_table('bridge_sources',
    sa.Column('id', sa.Integer(), sa.Identity(always=False), nullable=False),
    sa.Column('name', sa.String(length=64), nullable=False),
    sa.Column('api_key_hash', sa.String(length=255), nullable=False),
    sa.Column('allowed_cidr', postgresql.CIDR(), nullable=True),
    sa.Column('status', sa.Enum('CONNECTED', 'DEGRADED', 'DISCONNECTED', name='bridgestatus', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('connected_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_heartbeat_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_tick_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_sequence', sa.BigInteger(), nullable=True),
    sa.Column('terminal_info', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_bridge_sources')),
    sa.UniqueConstraint('name', name=op.f('uq_bridge_sources_name'))
    )
    op.create_table('instruments',
    sa.Column('id', sa.Integer(), sa.Identity(always=False), nullable=False),
    sa.Column('symbol', sa.String(length=32), nullable=False),
    sa.Column('source_symbol', sa.String(length=64), nullable=False),
    sa.Column('description', sa.String(length=128), nullable=False),
    sa.Column('asset_class', sa.Enum('FOREX', 'METAL', 'INDEX', 'COMMODITY', 'CRYPTO', name='assetclass', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('base_currency', sa.CHAR(length=3), nullable=False),
    sa.Column('profit_currency', sa.CHAR(length=3), nullable=False),
    sa.Column('margin_currency', sa.CHAR(length=3), nullable=False),
    sa.Column('digits', sa.SmallInteger(), nullable=False),
    sa.Column('point', sa.Numeric(precision=18, scale=8), nullable=False),
    sa.Column('tick_size', sa.Numeric(precision=18, scale=8), nullable=False),
    sa.Column('contract_size', sa.Numeric(precision=18, scale=8), nullable=False),
    sa.Column('volume_min', sa.Numeric(precision=14, scale=4), nullable=False),
    sa.Column('volume_max', sa.Numeric(precision=14, scale=4), nullable=False),
    sa.Column('volume_step', sa.Numeric(precision=14, scale=4), nullable=False),
    sa.Column('margin_calc_mode', sa.Enum('FOREX', 'CFD', name='margincalcmode', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('margin_rate', sa.Numeric(precision=10, scale=4), nullable=False),
    sa.Column('spread_markup_points', sa.Integer(), nullable=False),
    sa.Column('min_spread_points', sa.Integer(), nullable=False),
    sa.Column('stops_level_points', sa.Integer(), nullable=False),
    sa.Column('freeze_level_points', sa.Integer(), nullable=False),
    sa.Column('max_deviation_points', sa.Integer(), nullable=False),
    sa.Column('swap_mode', sa.Enum('POINTS', 'MONEY_PER_LOT', 'DISABLED', name='swapmode', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('swap_long', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('swap_short', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('triple_swap_day', sa.SmallInteger(), nullable=False),
    sa.Column('trade_mode', sa.Enum('FULL', 'CLOSE_ONLY', 'DISABLED', name='symboltrademode', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('stale_after_ms', sa.Integer(), nullable=False),
    sa.Column('sort_order', sa.Integer(), nullable=False),
    sa.Column('is_active', sa.Boolean(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('digits BETWEEN 0 AND 8', name=op.f('ck_instruments_digits_range')),
    sa.CheckConstraint('margin_rate > 0', name=op.f('ck_instruments_margin_rate_pos')),
    sa.CheckConstraint('point > 0 AND tick_size > 0 AND contract_size > 0', name=op.f('ck_instruments_spec_positive')),
    sa.CheckConstraint('spread_markup_points >= 0 AND min_spread_points >= 0 AND stops_level_points >= 0 AND freeze_level_points >= 0 AND max_deviation_points >= 0', name=op.f('ck_instruments_points_nonneg')),
    sa.CheckConstraint('stale_after_ms > 0', name=op.f('ck_instruments_stale_pos')),
    sa.CheckConstraint('triple_swap_day BETWEEN 1 AND 7', name=op.f('ck_instruments_triple_swap_day')),
    sa.CheckConstraint('volume_min > 0 AND volume_step > 0 AND volume_max >= volume_min', name=op.f('ck_instruments_volume_range')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_instruments')),
    sa.UniqueConstraint('source_symbol', name=op.f('uq_instruments_source_symbol')),
    sa.UniqueConstraint('symbol', name=op.f('uq_instruments_symbol'))
    )
    op.create_table('users',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('email', sa.String(length=320), nullable=False),
    sa.Column('password_hash', sa.String(length=255), nullable=False),
    sa.Column('full_name', sa.String(length=200), nullable=False),
    sa.Column('phone', sa.String(length=32), nullable=True),
    sa.Column('country', sa.CHAR(length=2), nullable=True),
    sa.Column('role', sa.Enum('CLIENT', 'DEALER', 'RISK_MANAGER', 'ADMIN', 'SUPERADMIN', name='userrole', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('status', sa.Enum('PENDING', 'ACTIVE', 'SUSPENDED', 'CLOSED', name='userstatus', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('kyc_status', sa.Enum('NONE', 'PENDING', 'APPROVED', 'REJECTED', name='kycstatus', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('mfa_secret_enc', sa.String(length=255), nullable=True),
    sa.Column('last_login_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_users'))
    )
    op.create_index('uq_users_email_lower', 'users', [sa.literal_column('lower(email)')], unique=True)
    op.create_table('audit_log',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('actor_type', sa.Enum('USER', 'ADMIN', 'SYSTEM', name='actortype', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('actor_user_id', sa.UUID(), nullable=True),
    sa.Column('action', sa.String(length=64), nullable=False),
    sa.Column('entity_type', sa.String(length=48), nullable=False),
    sa.Column('entity_id', sa.String(length=64), nullable=True),
    sa.Column('before', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('after', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('ip_address', postgresql.INET(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], name=op.f('fk_audit_log_actor_user_id_users')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_audit_log'))
    )
    op.create_index('ix_audit_log_actor_created', 'audit_log', ['actor_user_id', 'created_at'], unique=False)
    op.create_index('ix_audit_log_entity', 'audit_log', ['entity_type', 'entity_id'], unique=False)
    op.create_table('bars',
    sa.Column('instrument_id', sa.Integer(), nullable=False),
    sa.Column('timeframe', sa.Enum('M1', 'M5', 'M15', 'M30', 'H1', 'H4', 'D1', 'W1', 'MN', name='timeframe', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('open_time', sa.DateTime(timezone=True), nullable=False),
    sa.Column('open', sa.Numeric(precision=18, scale=8), nullable=False),
    sa.Column('high', sa.Numeric(precision=18, scale=8), nullable=False),
    sa.Column('low', sa.Numeric(precision=18, scale=8), nullable=False),
    sa.Column('close', sa.Numeric(precision=18, scale=8), nullable=False),
    sa.Column('tick_volume', sa.BigInteger(), nullable=False),
    sa.Column('spread_points', sa.Integer(), nullable=False),
    sa.CheckConstraint('high >= low AND high >= open AND high >= close AND low <= open AND low <= close', name=op.f('ck_bars_ohlc')),
    sa.ForeignKeyConstraint(['instrument_id'], ['instruments.id'], name=op.f('fk_bars_instrument_id_instruments'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('instrument_id', 'timeframe', 'open_time', name=op.f('pk_bars'))
    )
    op.create_table('bridge_events',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('source_id', sa.Integer(), nullable=False),
    sa.Column('event_type', sa.Enum('CONNECT', 'DISCONNECT', 'HEARTBEAT_TIMEOUT', 'SEQUENCE_GAP', 'INVALID_TICK', 'AUTH_FAILED', 'SYMBOL_SPEC', 'STALE', 'RECOVERED', name='bridgeeventtype', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('instrument_id', sa.Integer(), nullable=True),
    sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['instrument_id'], ['instruments.id'], name=op.f('fk_bridge_events_instrument_id_instruments')),
    sa.ForeignKeyConstraint(['source_id'], ['bridge_sources.id'], name=op.f('fk_bridge_events_source_id_bridge_sources'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_bridge_events'))
    )
    op.create_index('ix_bridge_events_source_created', 'bridge_events', ['source_id', 'created_at'], unique=False)
    op.create_table('exposure_limits',
    sa.Column('id', sa.Integer(), sa.Identity(always=False), nullable=False),
    sa.Column('group_id', sa.Integer(), nullable=True),
    sa.Column('instrument_id', sa.Integer(), nullable=True),
    sa.Column('max_position_lots', sa.Numeric(precision=14, scale=4), nullable=True),
    sa.Column('max_account_gross_lots', sa.Numeric(precision=14, scale=4), nullable=True),
    sa.Column('max_open_positions', sa.Integer(), nullable=True),
    sa.Column('max_house_net_lots', sa.Numeric(precision=14, scale=4), nullable=True),
    sa.Column('is_active', sa.Boolean(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('COALESCE(max_position_lots, 1) > 0 AND COALESCE(max_account_gross_lots, 1) > 0 AND COALESCE(max_open_positions, 1) > 0 AND COALESCE(max_house_net_lots, 1) > 0', name=op.f('ck_exposure_limits_positive_limits')),
    sa.ForeignKeyConstraint(['group_id'], ['account_groups.id'], name=op.f('fk_exposure_limits_group_id_account_groups'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['instrument_id'], ['instruments.id'], name=op.f('fk_exposure_limits_instrument_id_instruments'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_exposure_limits')),
    sa.UniqueConstraint('group_id', 'instrument_id', name=op.f('uq_exposure_limits_group_id_instrument_id'), postgresql_nulls_not_distinct=True)
    )
    op.create_table('group_symbols',
    sa.Column('group_id', sa.Integer(), nullable=False),
    sa.Column('instrument_id', sa.Integer(), nullable=False),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('spread_markup_points', sa.Integer(), nullable=True),
    sa.Column('commission_per_lot', sa.Numeric(precision=18, scale=2), nullable=True),
    sa.Column('swap_long', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('swap_short', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('margin_rate', sa.Numeric(precision=10, scale=4), nullable=True),
    sa.ForeignKeyConstraint(['group_id'], ['account_groups.id'], name=op.f('fk_group_symbols_group_id_account_groups'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['instrument_id'], ['instruments.id'], name=op.f('fk_group_symbols_instrument_id_instruments'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('group_id', 'instrument_id', name=op.f('pk_group_symbols'))
    )
    op.create_table('instrument_sessions',
    sa.Column('id', sa.Integer(), sa.Identity(always=False), nullable=False),
    sa.Column('instrument_id', sa.Integer(), nullable=False),
    sa.Column('day_of_week', sa.SmallInteger(), nullable=False),
    sa.Column('open_time', sa.Time(), nullable=False),
    sa.Column('close_time', sa.Time(), nullable=False),
    sa.CheckConstraint('close_time > open_time', name=op.f('ck_instrument_sessions_window')),
    sa.CheckConstraint('day_of_week BETWEEN 1 AND 7', name=op.f('ck_instrument_sessions_dow')),
    sa.ForeignKeyConstraint(['instrument_id'], ['instruments.id'], name=op.f('fk_instrument_sessions_instrument_id_instruments'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_instrument_sessions')),
    sa.UniqueConstraint('instrument_id', 'day_of_week', 'open_time', name=op.f('uq_instrument_sessions_instrument_id_day_of_week_open_time'))
    )
    op.create_table('leverage_tiers',
    sa.Column('id', sa.Integer(), sa.Identity(always=False), nullable=False),
    sa.Column('group_id', sa.Integer(), nullable=False),
    sa.Column('instrument_id', sa.Integer(), nullable=True),
    sa.Column('notional_from_usd', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('max_leverage', sa.Integer(), nullable=False),
    sa.CheckConstraint('max_leverage >= 1', name=op.f('ck_leverage_tiers_leverage_pos')),
    sa.CheckConstraint('notional_from_usd >= 0', name=op.f('ck_leverage_tiers_notional_nonneg')),
    sa.ForeignKeyConstraint(['group_id'], ['account_groups.id'], name=op.f('fk_leverage_tiers_group_id_account_groups'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['instrument_id'], ['instruments.id'], name=op.f('fk_leverage_tiers_instrument_id_instruments'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_leverage_tiers')),
    sa.UniqueConstraint('group_id', 'instrument_id', 'notional_from_usd', name=op.f('uq_leverage_tiers_group_id_instrument_id_notional_from_usd'), postgresql_nulls_not_distinct=True)
    )
    op.create_table('refresh_tokens',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('user_id', sa.UUID(), nullable=False),
    sa.Column('family_id', sa.UUID(), nullable=False),
    sa.Column('token_hash', sa.CHAR(length=64), nullable=False),
    sa.Column('issued_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('replaced_by_id', sa.UUID(), nullable=True),
    sa.Column('user_agent', sa.String(length=512), nullable=True),
    sa.Column('ip_address', postgresql.INET(), nullable=True),
    sa.ForeignKeyConstraint(['replaced_by_id'], ['refresh_tokens.id'], name=op.f('fk_refresh_tokens_replaced_by_id_refresh_tokens'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_refresh_tokens_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_refresh_tokens')),
    sa.UniqueConstraint('token_hash', name=op.f('uq_refresh_tokens_token_hash'))
    )
    op.create_index(op.f('ix_refresh_tokens_family_id'), 'refresh_tokens', ['family_id'], unique=False)
    op.create_index(op.f('ix_refresh_tokens_user_id'), 'refresh_tokens', ['user_id'], unique=False)
    op.create_table('ticks',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('instrument_id', sa.Integer(), nullable=False),
    sa.Column('source_id', sa.Integer(), nullable=False),
    sa.Column('sequence', sa.BigInteger(), nullable=False),
    sa.Column('bid', sa.Numeric(precision=18, scale=8), nullable=False),
    sa.Column('ask', sa.Numeric(precision=18, scale=8), nullable=False),
    sa.Column('source_ts', sa.DateTime(timezone=True), nullable=False),
    sa.Column('received_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint('bid > 0 AND ask >= bid', name=op.f('ck_ticks_bid_ask')),
    sa.ForeignKeyConstraint(['instrument_id'], ['instruments.id'], name=op.f('fk_ticks_instrument_id_instruments')),
    sa.ForeignKeyConstraint(['source_id'], ['bridge_sources.id'], name=op.f('fk_ticks_source_id_bridge_sources')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_ticks'))
    )
    op.create_index('ix_ticks_instrument_source_ts', 'ticks', ['instrument_id', 'source_ts'], unique=False)
    op.create_table('trading_accounts',
    sa.Column('login', sa.BigInteger(), sa.Identity(always=False, start=1000001), nullable=False),
    sa.Column('user_id', sa.UUID(), nullable=False),
    sa.Column('group_id', sa.Integer(), nullable=False),
    sa.Column('account_type', sa.Enum('STANDARD', 'CENT', name='accounttype', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('currency', sa.Enum('USD', 'USC', name='currency', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('leverage', sa.Integer(), nullable=False),
    sa.Column('status', sa.Enum('ACTIVE', 'READ_ONLY', 'DISABLED', 'CLOSED', name='accountstatus', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('trade_allowed', sa.Boolean(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), nullable=False),
    sa.Column('balance', sa.Numeric(precision=18, scale=2), server_default=sa.text('0'), nullable=False),
    sa.Column('credit', sa.Numeric(precision=18, scale=2), server_default=sa.text('0'), nullable=False),
    sa.Column('version', sa.BigInteger(), nullable=False),
    sa.Column('margin_call_active', sa.Boolean(), nullable=False),
    sa.Column('digits_display', sa.SmallInteger(), nullable=False),
    sa.Column('comment', sa.String(length=255), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("(account_type = 'STANDARD' AND currency = 'USD') OR (account_type = 'CENT' AND currency = 'USC')", name=op.f('ck_trading_accounts_type_currency')),
    sa.CheckConstraint('credit >= 0', name=op.f('ck_trading_accounts_credit_nonneg')),
    sa.CheckConstraint('leverage BETWEEN 1 AND 3000', name=op.f('ck_trading_accounts_leverage_range')),
    sa.ForeignKeyConstraint(['group_id'], ['account_groups.id'], name=op.f('fk_trading_accounts_group_id_account_groups'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_trading_accounts_user_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('login', name=op.f('pk_trading_accounts'))
    )
    op.create_index('ix_trading_accounts_status', 'trading_accounts', ['status'], unique=False)
    op.create_index(op.f('ix_trading_accounts_user_id'), 'trading_accounts', ['user_id'], unique=False)
    op.create_table('journal_entries',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('entry_type', sa.Enum('DEPOSIT', 'WITHDRAWAL', 'CREDIT_IN', 'CREDIT_OUT', 'TRADE_PNL', 'COMMISSION', 'SWAP', 'NEGATIVE_BALANCE_RESET', 'ADJUSTMENT', 'TRANSFER', 'REVERSAL', name='journalentrytype', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('trading_account_login', sa.BigInteger(), nullable=True),
    sa.Column('reference_type', sa.String(length=32), nullable=True),
    sa.Column('reference_id', sa.String(length=64), nullable=True),
    sa.Column('idempotency_key', sa.String(length=128), nullable=False),
    sa.Column('description', sa.String(length=255), nullable=False),
    sa.Column('reverses_entry_id', sa.BigInteger(), nullable=True),
    sa.Column('created_by_user_id', sa.UUID(), nullable=True),
    sa.Column('posted_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'], name=op.f('fk_journal_entries_created_by_user_id_users')),
    sa.ForeignKeyConstraint(['reverses_entry_id'], ['journal_entries.id'], name=op.f('fk_journal_entries_reverses_entry_id_journal_entries'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['trading_account_login'], ['trading_accounts.login'], name=op.f('fk_journal_entries_trading_account_login_trading_accounts'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_journal_entries')),
    sa.UniqueConstraint('idempotency_key', name=op.f('uq_journal_entries_idempotency_key')),
    sa.UniqueConstraint('reverses_entry_id', name=op.f('uq_journal_entries_reverses_entry_id'))
    )
    op.create_index('ix_journal_entries_account_posted', 'journal_entries', ['trading_account_login', 'posted_at'], unique=False)
    op.create_index('ix_journal_entries_reference', 'journal_entries', ['reference_type', 'reference_id'], unique=False)
    op.create_table('ledger_accounts',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('code', sa.String(length=64), nullable=False),
    sa.Column('name', sa.String(length=128), nullable=False),
    sa.Column('kind', sa.Enum('ASSET', 'LIABILITY', 'EQUITY', 'INCOME', 'EXPENSE', name='ledgerkind', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('purpose', sa.Enum('CLIENT_BALANCE', 'CLIENT_CREDIT', 'HOUSE_CASH', 'HOUSE_CREDIT_FACILITY', 'HOUSE_TRADING_PNL', 'HOUSE_COMMISSION', 'HOUSE_SWAP', 'HOUSE_NEGATIVE_BALANCE', 'HOUSE_ADJUSTMENT', 'FX_CONVERSION', name='ledgerpurpose', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('currency', sa.Enum('USD', 'USC', name='currency', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('trading_account_login', sa.BigInteger(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("(purpose IN ('CLIENT_BALANCE','CLIENT_CREDIT')) = (trading_account_login IS NOT NULL)", name=op.f('ck_ledger_accounts_client_accounts_linked')),
    sa.ForeignKeyConstraint(['trading_account_login'], ['trading_accounts.login'], name=op.f('fk_ledger_accounts_trading_account_login_trading_accounts'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_ledger_accounts')),
    sa.UniqueConstraint('code', name=op.f('uq_ledger_accounts_code'))
    )
    op.create_index('uq_ledger_accounts_client_purpose', 'ledger_accounts', ['trading_account_login', 'purpose'], unique=True, postgresql_where=sa.text('trading_account_login IS NOT NULL'))
    op.create_index('uq_ledger_accounts_house_purpose_currency', 'ledger_accounts', ['purpose', 'currency'], unique=True, postgresql_where=sa.text('trading_account_login IS NULL'))
    op.create_table('orders',
    sa.Column('ticket', sa.BigInteger(), sa.Identity(always=False, start=50000001), nullable=False),
    sa.Column('account_login', sa.BigInteger(), nullable=False),
    sa.Column('instrument_id', sa.Integer(), nullable=False),
    sa.Column('order_type', sa.Enum('BUY', 'SELL', 'BUY_LIMIT', 'SELL_LIMIT', 'BUY_STOP', 'SELL_STOP', name='ordertype', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('action', sa.Enum('OPEN', 'CLOSE', name='orderaction', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('state', sa.Enum('STARTED', 'PLACED', 'FILLED', 'PARTIAL', 'CANCELED', 'REJECTED', 'EXPIRED', name='orderstate', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('reason', sa.Enum('CLIENT', 'MOBILE', 'SL', 'TP', 'STOP_OUT', 'ADMIN', 'EXPIRATION', name='tradereason', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('time_in_force', sa.Enum('GTC', 'DAY', 'SPECIFIED', name='ordertimeinforce', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('expiration_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('volume_initial', sa.Numeric(precision=14, scale=4), nullable=False),
    sa.Column('volume_current', sa.Numeric(precision=14, scale=4), nullable=False),
    sa.Column('price_trigger', sa.Numeric(precision=18, scale=8), nullable=True),
    sa.Column('price_requested', sa.Numeric(precision=18, scale=8), nullable=True),
    sa.Column('price_fill', sa.Numeric(precision=18, scale=8), nullable=True),
    sa.Column('deviation_points', sa.Integer(), nullable=True),
    sa.Column('sl', sa.Numeric(precision=18, scale=8), nullable=True),
    sa.Column('tp', sa.Numeric(precision=18, scale=8), nullable=True),
    sa.Column('position_ticket', sa.BigInteger(), nullable=True),
    sa.Column('client_request_id', sa.String(length=64), nullable=True),
    sa.Column('reject_code', sa.String(length=48), nullable=True),
    sa.Column('reject_message', sa.String(length=255), nullable=True),
    sa.Column('comment', sa.String(length=64), nullable=True),
    sa.Column('created_by_user_id', sa.UUID(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('triggered_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('done_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("(action = 'CLOSE') = (position_ticket IS NOT NULL)", name=op.f('ck_orders_close_targets_position')),
    sa.CheckConstraint("(order_type IN ('BUY_LIMIT','SELL_LIMIT','BUY_STOP','SELL_STOP')) = (price_trigger IS NOT NULL)", name=op.f('ck_orders_pending_trigger')),
    sa.CheckConstraint("order_type NOT IN ('BUY_LIMIT','SELL_LIMIT','BUY_STOP','SELL_STOP') OR action = 'OPEN'", name=op.f('ck_orders_pending_opens_only')),
    sa.CheckConstraint("time_in_force <> 'SPECIFIED' OR expiration_at IS NOT NULL", name=op.f('ck_orders_expiration_required')),
    sa.CheckConstraint('price_trigger IS NULL OR price_trigger > 0', name=op.f('ck_orders_trigger_pos')),
    sa.CheckConstraint('sl IS NULL OR sl > 0', name=op.f('ck_orders_sl_pos')),
    sa.CheckConstraint('tp IS NULL OR tp > 0', name=op.f('ck_orders_tp_pos')),
    sa.CheckConstraint('volume_current >= 0 AND volume_current <= volume_initial', name=op.f('ck_orders_volume_current')),
    sa.CheckConstraint('volume_initial > 0', name=op.f('ck_orders_volume_initial_pos')),
    sa.ForeignKeyConstraint(['account_login'], ['trading_accounts.login'], name=op.f('fk_orders_account_login_trading_accounts'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'], name=op.f('fk_orders_created_by_user_id_users')),
    sa.ForeignKeyConstraint(['instrument_id'], ['instruments.id'], name=op.f('fk_orders_instrument_id_instruments')),
    sa.ForeignKeyConstraint(['position_ticket'], ['positions.ticket'], name='fk_orders_position_ticket_positions', ondelete='RESTRICT', use_alter=True),
    sa.PrimaryKeyConstraint('ticket', name=op.f('pk_orders')),
    sa.UniqueConstraint('account_login', 'client_request_id', name=op.f('uq_orders_account_login_client_request_id'))
    )
    op.create_index('ix_orders_account_created', 'orders', ['account_login', 'created_at'], unique=False)
    op.create_index('ix_orders_active_pending', 'orders', ['instrument_id', 'order_type', 'price_trigger'], unique=False, postgresql_where=sa.text("state = 'PLACED'"))
    op.create_table('journal_lines',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('entry_id', sa.BigInteger(), nullable=False),
    sa.Column('ledger_account_id', sa.BigInteger(), nullable=False),
    sa.Column('currency', sa.Enum('USD', 'USC', name='currency', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('debit', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('credit', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.CheckConstraint('debit >= 0 AND credit >= 0 AND ((debit > 0) <> (credit > 0))', name=op.f('ck_journal_lines_one_sided_positive')),
    sa.ForeignKeyConstraint(['entry_id'], ['journal_entries.id'], name=op.f('fk_journal_lines_entry_id_journal_entries'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['ledger_account_id'], ['ledger_accounts.id'], name=op.f('fk_journal_lines_ledger_account_id_ledger_accounts'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_journal_lines'))
    )
    op.create_index(op.f('ix_journal_lines_entry_id'), 'journal_lines', ['entry_id'], unique=False)
    op.create_index('ix_journal_lines_ledger_account', 'journal_lines', ['ledger_account_id', 'id'], unique=False)
    op.create_table('positions',
    sa.Column('ticket', sa.BigInteger(), sa.Identity(always=False, start=80000001), nullable=False),
    sa.Column('account_login', sa.BigInteger(), nullable=False),
    sa.Column('instrument_id', sa.Integer(), nullable=False),
    sa.Column('side', sa.Enum('BUY', 'SELL', name='side', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('status', sa.Enum('OPEN', 'CLOSED', name='positionstatus', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('volume_initial', sa.Numeric(precision=14, scale=4), nullable=False),
    sa.Column('volume', sa.Numeric(precision=14, scale=4), nullable=False),
    sa.Column('price_open', sa.Numeric(precision=18, scale=8), nullable=False),
    sa.Column('sl', sa.Numeric(precision=18, scale=8), nullable=True),
    sa.Column('tp', sa.Numeric(precision=18, scale=8), nullable=True),
    sa.Column('margin', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('commission', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('swap', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('realized_profit', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('price_close', sa.Numeric(precision=18, scale=8), nullable=True),
    sa.Column('opening_order_ticket', sa.BigInteger(), nullable=False),
    sa.Column('close_reason', sa.Enum('CLIENT', 'MOBILE', 'SL', 'TP', 'STOP_OUT', 'ADMIN', 'EXPIRATION', name='close_reason', native_enum=False, create_constraint=True, length=32), nullable=True),
    sa.Column('comment', sa.String(length=64), nullable=True),
    sa.Column('version', sa.BigInteger(), nullable=False),
    sa.Column('opened_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("(status = 'CLOSED') = (closed_at IS NOT NULL)", name=op.f('ck_positions_closed_at')),
    sa.CheckConstraint("(status = 'OPEN') = (volume > 0)", name=op.f('ck_positions_open_has_volume')),
    sa.CheckConstraint('margin >= 0', name=op.f('ck_positions_margin_nonneg')),
    sa.CheckConstraint('price_open > 0', name=op.f('ck_positions_price_open_pos')),
    sa.CheckConstraint('sl IS NULL OR sl > 0', name=op.f('ck_positions_sl_pos')),
    sa.CheckConstraint('tp IS NULL OR tp > 0', name=op.f('ck_positions_tp_pos')),
    sa.CheckConstraint('volume >= 0 AND volume <= volume_initial', name=op.f('ck_positions_volume_range')),
    sa.CheckConstraint('volume_initial > 0', name=op.f('ck_positions_volume_initial_pos')),
    sa.ForeignKeyConstraint(['account_login'], ['trading_accounts.login'], name=op.f('fk_positions_account_login_trading_accounts'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['instrument_id'], ['instruments.id'], name=op.f('fk_positions_instrument_id_instruments')),
    sa.ForeignKeyConstraint(['opening_order_ticket'], ['orders.ticket'], name=op.f('fk_positions_opening_order_ticket_orders'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('ticket', name=op.f('pk_positions')),
    sa.UniqueConstraint('opening_order_ticket', name=op.f('uq_positions_opening_order_ticket'))
    )
    op.create_index('ix_positions_account_closed_at', 'positions', ['account_login', 'closed_at'], unique=False)
    op.create_index('ix_positions_account_status', 'positions', ['account_login', 'status'], unique=False)
    op.create_index('ix_positions_open_by_instrument', 'positions', ['instrument_id'], unique=False, postgresql_where=sa.text("status = 'OPEN'"))
    op.create_table('deals',
    sa.Column('ticket', sa.BigInteger(), sa.Identity(always=False, start=30000001), nullable=False),
    sa.Column('order_ticket', sa.BigInteger(), nullable=False),
    sa.Column('position_ticket', sa.BigInteger(), nullable=False),
    sa.Column('account_login', sa.BigInteger(), nullable=False),
    sa.Column('instrument_id', sa.Integer(), nullable=False),
    sa.Column('side', sa.Enum('BUY', 'SELL', name='side', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('entry', sa.Enum('IN', 'OUT', 'INOUT', 'OUT_BY', name='dealentry', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('reason', sa.Enum('CLIENT', 'MOBILE', 'SL', 'TP', 'STOP_OUT', 'ADMIN', 'EXPIRATION', name='tradereason', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('volume', sa.Numeric(precision=14, scale=4), nullable=False),
    sa.Column('price', sa.Numeric(precision=18, scale=8), nullable=False),
    sa.Column('price_requested', sa.Numeric(precision=18, scale=8), nullable=True),
    sa.Column('slippage_points', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('quote_bid', sa.Numeric(precision=18, scale=8), nullable=False),
    sa.Column('quote_ask', sa.Numeric(precision=18, scale=8), nullable=False),
    sa.Column('quote_sequence', sa.BigInteger(), nullable=False),
    sa.Column('quote_source_ts', sa.DateTime(timezone=True), nullable=False),
    sa.Column('profit', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('commission', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('swap', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('conversion_rate', sa.Numeric(precision=18, scale=8), nullable=False),
    sa.Column('journal_entry_id', sa.BigInteger(), nullable=True),
    sa.Column('comment', sa.String(length=64), nullable=True),
    sa.Column('executed_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("entry <> 'IN' OR profit = 0", name=op.f('ck_deals_in_has_no_profit')),
    sa.CheckConstraint('conversion_rate > 0', name=op.f('ck_deals_conversion_rate_pos')),
    sa.CheckConstraint('price > 0', name=op.f('ck_deals_price_pos')),
    sa.CheckConstraint('quote_bid > 0 AND quote_ask >= quote_bid', name=op.f('ck_deals_quote')),
    sa.CheckConstraint('volume > 0', name=op.f('ck_deals_volume_pos')),
    sa.ForeignKeyConstraint(['account_login'], ['trading_accounts.login'], name=op.f('fk_deals_account_login_trading_accounts'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['instrument_id'], ['instruments.id'], name=op.f('fk_deals_instrument_id_instruments')),
    sa.ForeignKeyConstraint(['journal_entry_id'], ['journal_entries.id'], name=op.f('fk_deals_journal_entry_id_journal_entries')),
    sa.ForeignKeyConstraint(['order_ticket'], ['orders.ticket'], name=op.f('fk_deals_order_ticket_orders'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['position_ticket'], ['positions.ticket'], name=op.f('fk_deals_position_ticket_positions'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('ticket', name=op.f('pk_deals'))
    )
    op.create_index('ix_deals_account_executed', 'deals', ['account_login', 'executed_at'], unique=False)
    op.create_index('ix_deals_order', 'deals', ['order_ticket'], unique=False)
    op.create_index('ix_deals_position', 'deals', ['position_ticket'], unique=False)
    op.create_table('risk_events',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('account_login', sa.BigInteger(), nullable=False),
    sa.Column('event_type', sa.Enum('MARGIN_CALL', 'MARGIN_CALL_CLEARED', 'STOP_OUT', 'LIQUIDATION', 'NEGATIVE_BALANCE_RESET', 'EXPOSURE_LIMIT_BREACH', name='riskeventtype', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('position_ticket', sa.BigInteger(), nullable=True),
    sa.Column('balance', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('credit', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('equity', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('margin', sa.Numeric(precision=18, scale=2), nullable=False),
    sa.Column('margin_level', sa.Numeric(precision=20, scale=4), nullable=True),
    sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['account_login'], ['trading_accounts.login'], name=op.f('fk_risk_events_account_login_trading_accounts'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['position_ticket'], ['positions.ticket'], name=op.f('fk_risk_events_position_ticket_positions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_risk_events'))
    )
    op.create_index('ix_risk_events_account_created', 'risk_events', ['account_login', 'created_at'], unique=False)
    op.create_table('position_events',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('position_ticket', sa.BigInteger(), nullable=False),
    sa.Column('event_type', sa.Enum('OPENED', 'SLTP_MODIFIED', 'PARTIAL_CLOSE', 'CLOSED', 'SWAP_CHARGED', name='positioneventtype', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('deal_ticket', sa.BigInteger(), nullable=True),
    sa.Column('old_values', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('new_values', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('reason', sa.Enum('CLIENT', 'MOBILE', 'SL', 'TP', 'STOP_OUT', 'ADMIN', 'EXPIRATION', name='tradereason', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['deal_ticket'], ['deals.ticket'], name=op.f('fk_position_events_deal_ticket_deals')),
    sa.ForeignKeyConstraint(['position_ticket'], ['positions.ticket'], name=op.f('fk_position_events_position_ticket_positions'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_position_events'))
    )
    op.create_index('ix_position_events_position', 'position_events', ['position_ticket', 'created_at'], unique=False)
    op.create_foreign_key('fk_orders_position_ticket_positions', 'orders', 'positions', ['position_ticket'], ['ticket'], ondelete='RESTRICT', use_alter=True)

    _execute_script(TRIGGERS_SQL)
    for table in APPEND_ONLY_TABLES:
        _execute_script(_append_only_sql(table))


def downgrade() -> None:
    for table in APPEND_ONLY_TABLES:
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_no_update_delete ON {table}")
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_no_truncate ON {table}")
    _execute_script(DROP_TRIGGERS_SQL)
    op.drop_constraint('fk_orders_position_ticket_positions', 'orders', type_='foreignkey')
    op.drop_table('position_events')
    op.drop_table('risk_events')
    op.drop_table('deals')
    op.drop_table('positions')
    op.drop_table('journal_lines')
    op.drop_table('orders')
    op.drop_table('ledger_accounts')
    op.drop_table('journal_entries')
    op.drop_table('trading_accounts')
    op.drop_table('ticks')
    op.drop_table('refresh_tokens')
    op.drop_table('leverage_tiers')
    op.drop_table('instrument_sessions')
    op.drop_table('group_symbols')
    op.drop_table('exposure_limits')
    op.drop_table('bridge_events')
    op.drop_table('bars')
    op.drop_table('audit_log')
    op.drop_table('users')
    op.drop_table('instruments')
    op.drop_table('bridge_sources')
    op.drop_table('account_groups')
    for fn in (
        "kt5_guard_account_projection",
        "kt5_ledger_check_entry_balanced",
        "kt5_ledger_apply_line",
        "kt5_ledger_check_line",
        "kt5_forbid_mutation",
    ):
        op.execute(f"DROP FUNCTION IF EXISTS {fn}()")
