from functools import lru_cache

from pydantic import Field, PostgresDsn, RedisDsn, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEV_JWT_SECRET = "dev-only-insecure-jwt-secret-never-use-in-prod"  # >= 32 bytes for HS256
_DEV_MFA_KEY = "dev-only-insecure-mfa-key-never-use-in-prod"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="KT5_", extra="ignore")

    env: str = "dev"
    database_url: PostgresDsn = Field(
        default="postgresql+asyncpg://kt5:kt5@localhost:5432/kt5"  # type: ignore[arg-type]
    )
    redis_url: RedisDsn = Field(default="redis://localhost:6379/0")  # type: ignore[arg-type]

    # PEM certificate of a hosted database: verify the server, not only encrypt (app/db/tls.py)
    database_ca_file: str | None = None
    # built web terminal for the API to serve itself (app/web.py); unset when Nginx does it
    web_dir: str | None = None
    # run the stop-loss/take-profit, pending order and stop-out workers inside the API process: next to the
    # database they act at once (for hosting without background workers). One API process only.
    run_workers: bool = False
    # how many proxies in front of the API append to X-Forwarded-For; 0 = ignore the header
    trusted_proxy_hops: int = Field(default=0, ge=0, le=5)

    db_pool_size: int = 20  # per process; the sum over all processes must fit PostgreSQL max_connections
    db_max_overflow: int = 10

    # ---- maintenance process (Phase J) --------------------------------------
    maintenance_interval_s: int = 3600
    tick_retention_days: int = 90  # raw ticks older than this are deleted; 0 = keep forever

    jwt_secret: str = _DEV_JWT_SECRET
    jwt_access_ttl_seconds: int = 900
    jwt_refresh_ttl_seconds: int = 60 * 60 * 24 * 30
    jwt_issuer: str = "kt5"
    # encrypts authenticator keys in the database: random, >= 32 chars, never change it
    # (changing it locks out everyone who uses two-step sign-in until they are reset)
    mfa_key: str | None = None

    # ---- auth / accounts (Phase D) -----------------------------------------
    login_max_failures_per_email: int = 10  # per window
    login_max_failures_per_ip: int = 50
    login_window_s: int = 300
    password_hash_workers: int = 4  # Argon2 thread pool per API process

    # ---- confirmation codes by email (app/services/mailer.py) ---------------
    # a Brevo API key and the sender address verified there; without both, new users are not asked for a code
    email_api_key: SecretStr | None = None
    email_from: str | None = None
    email_from_name: str = "KT5"
    # development only: no email is sent, the message is written to the log
    email_log_codes: bool = False

    # ---- risk engine (Phase G) ----------------------------------------------
    risk_interval_ms: int = 500  # margin call / stop-out pass
    margin_recalc_interval_s: int = 60  # re-price held margin at current rates
    swap_rollover_hour_utc: int = 22  # daily rollover (00:00 EET in winter)
    register_max_per_ip: int = 10  # per window
    max_accounts_per_user: int = 10
    standard_group: str = "STANDARD-USD"  # group a new STANDARD account joins
    cent_group: str = "CENT-USC"
    # browser origins allowed for REST (CORS) and the WebSocket; empty = any (dev only)
    allowed_origins: list[str] = Field(default_factory=list)

    # ---- market gateway (bridge ingestion) --------------------------------
    # loopback by default; bind a routable address only together with TLS (or a
    # TLS-terminating proxy) because the feed carries the API key and the prices
    gateway_host: str = "127.0.0.1"
    gateway_port: int = 7400
    gateway_tls_cert: str | None = None  # PEM; enables TLS when set with key
    gateway_tls_key: str | None = None
    # outside dev the gateway refuses to start without TLS unless this is set,
    # e.g. when nginx `stream` terminates TLS in front of it
    gateway_allow_plaintext: bool = False
    gateway_max_pending_auth_per_ip: int = 2
    gateway_max_frame_bytes: int = 65536
    gateway_auth_timeout_ms: int = 5000
    gateway_max_pending_auth: int = 16  # concurrent unauthenticated connections
    bridge_heartbeat_ms: int = 1000  # told to the EA in `welcome`
    bridge_heartbeat_timeout_ms: int = 5000
    tick_max_age_ms: int = 5000
    tick_max_future_ms: int = 1000
    spike_hold_max_ms: int = 5000  # drop an unconfirmed spike hold after this
    stale_check_interval_ms: int = 250
    persist_ticks: bool = True
    tick_flush_interval_ms: int = 250
    tick_flush_batch: int = 1000
    tick_queue_max: int = 200_000
    instrument_refresh_s: int = 30

    # ---- market data distribution (API process) -----------------------------
    ws_default_group: str = "STANDARD-USD"  # pricing for clients until Phase D auth
    ws_flush_ms: int = 100  # per-client conflation window (max ~10 updates/s/symbol)
    ws_max_symbols: int = 200
    ws_send_timeout_s: float = 10.0  # slower clients are disconnected
    ws_max_connections: int = 5000  # per API process
    quote_expiry_interval_ms: int = 250
    pricing_refresh_s: int = 5  # how quickly back-office spread changes take effect

    @model_validator(mode="after")
    def _no_default_secrets_outside_dev(self) -> "Settings":
        if self.env != "dev" and (self.jwt_secret == _DEV_JWT_SECRET or len(self.jwt_secret) < 32):
            raise ValueError("KT5_JWT_SECRET must be set to a random value of >= 32 chars outside dev")
        if (self.env != "dev" and not self.gateway_tls_enabled and not self.gateway_allow_plaintext):
            # A sniffed bridge key lets an attacker inject prices into a B-book.
            raise ValueError(
                "gateway TLS required outside dev: set KT5_GATEWAY_TLS_CERT/KT5_GATEWAY_TLS_KEY, or "
                "KT5_GATEWAY_ALLOW_PLAINTEXT=true if a TLS proxy terminates in front of the gateway"
            )
        if self.env != "dev" and not self.allowed_origins:
            raise ValueError("KT5_ALLOWED_ORIGINS must list the web terminal's origin(s) outside dev")
        return self

    @property
    def mfa_encryption_key(self) -> str | None:
        """None = two-step sign-in unavailable. Only development has a built-in key."""
        if self.mfa_key and len(self.mfa_key) >= 32:
            return self.mfa_key
        return _DEV_MFA_KEY if self.env == "dev" else None

    @property
    def email_verification(self) -> bool:
        """Whether a new user must confirm a code sent to their email address."""
        if self.email_api_key and self.email_api_key.get_secret_value() and self.email_from:
            return True
        return self.env == "dev" and self.email_log_codes

    @property
    def gateway_tls_enabled(self) -> bool:
        return bool(self.gateway_tls_cert and self.gateway_tls_key)


@lru_cache
def get_settings() -> Settings:
    return Settings()
