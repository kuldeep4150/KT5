"""TLS to a hosted database.

`?ssl=require` in KT5_DATABASE_URL encrypts but doesn't check who answers. Set
KT5_DATABASE_CA_FILE to the provider's certificate to verify the server too.
"""

from __future__ import annotations

import ssl
from typing import Any

from app.core.config import Settings


def connect_args(settings: Settings) -> dict[str, Any]:
    if not settings.database_ca_file:
        return {}
    return {"ssl": ssl.create_default_context(cafile=settings.database_ca_file)}
