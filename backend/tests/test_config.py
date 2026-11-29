import pytest
from pydantic import ValidationError

from app.core.config import Settings

STRONG = "x" * 48
ORIGINS = ["https://terminal.example"]


def test_default_jwt_secret_rejected_outside_dev():
    with pytest.raises(ValidationError, match="KT5_JWT_SECRET"):
        Settings(env="prod", gateway_allow_plaintext=True, allowed_origins=ORIGINS)


def test_strong_secret_accepted_outside_dev():
    assert Settings(env="prod", jwt_secret=STRONG, gateway_allow_plaintext=True,
                    allowed_origins=ORIGINS).env == "prod"


def test_dev_allows_default_secret_and_plaintext():
    s = Settings(env="dev")
    assert s.gateway_host == "127.0.0.1" and not s.gateway_tls_enabled


def test_plaintext_gateway_rejected_outside_dev():
    with pytest.raises(ValidationError, match="gateway TLS required"):
        Settings(env="prod", jwt_secret=STRONG, allowed_origins=ORIGINS)


def test_tls_or_explicit_plaintext_opt_in_accepted_outside_dev():
    assert Settings(env="prod", jwt_secret=STRONG, gateway_tls_cert="c.pem",
                    gateway_tls_key="k.pem", allowed_origins=ORIGINS).gateway_tls_enabled
    assert Settings(env="prod", jwt_secret=STRONG, gateway_allow_plaintext=True,
                    allowed_origins=ORIGINS).env == "prod"


def test_origins_required_outside_dev():
    with pytest.raises(ValidationError, match="KT5_ALLOWED_ORIGINS"):
        Settings(env="prod", jwt_secret=STRONG, gateway_allow_plaintext=True)
