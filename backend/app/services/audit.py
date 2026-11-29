from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog
from app.models.enums import ActorType


def _jsonable(v: Any) -> Any:
    if isinstance(v, Enum):
        return v.value
    if isinstance(v, (Decimal, uuid.UUID)):
        return str(v)
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return v


def audit(s: AsyncSession, *, actor_type: ActorType, actor_user_id: uuid.UUID | None, action: str,
          entity_type: str, entity_id: str | None, before: dict[str, Any] | None = None,
          after: dict[str, Any] | None = None, ip: str | None = None) -> None:
    """Add an audit row to the caller's transaction (it commits or rolls back with the change)."""
    s.add(AuditLog(actor_type=actor_type, actor_user_id=actor_user_id, action=action,
                   entity_type=entity_type, entity_id=entity_id, before=_jsonable(before),
                   after=_jsonable(after), ip_address=ip))
