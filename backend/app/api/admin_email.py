"""Back office: who the website's emails come from, whether codes are asked for, and a test."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.api.deps import (
    STAFF_READ,
    client_ip,
    limiter_of,
    require_roles,
    sessionmaker_of,
    transaction,
)
from app.core.errors import ApiError
from app.models import EmailSetting, User
from app.models.enums import ActorType, UserRole
from app.services import mailer
from app.services.audit import audit

router = APIRouter(prefix="/api/v1/admin/email", tags=["admin-email"])
BOSS = (UserRole.SUPERADMIN,)  # whoever controls the sender controls what new clients receive
TESTS_PER_HOUR = 10


class EmailSettingIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    from_email: EmailStr
    from_name: str = Field(min_length=1, max_length=80, pattern=r"^[^<>\r\n\"]+$")
    codes_on: bool


async def _view(request: Request) -> dict:
    async with sessionmaker_of(request)() as s:
        chosen = await mailer.sender(s)
        active = await mailer.codes_required(s)
    # only WHETHER there is a key, never the key
    return {"key_set": mailer.has_key(), "from_email": chosen.email, "from_name": chosen.name,
            "codes_on": chosen.codes_on, "source": chosen.source, "active": active}


@router.get("")
async def current(request: Request, _: User = Depends(require_roles(*STAFF_READ))) -> dict:
    return await _view(request)


@router.put("")
async def change(body: EmailSettingIn, request: Request, actor: User = Depends(require_roles(*BOSS))) -> dict:
    async with transaction(request) as s:
        row = await s.get(EmailSetting, 1, with_for_update=True)
        before = None if row is None else {"from_email": row.from_email, "from_name": row.from_name,
                                           "codes_on": row.codes_on}
        if row is None:
            row = EmailSetting(id=1)
            s.add(row)
        row.from_email, row.from_name, row.codes_on = body.from_email, body.from_name, body.codes_on
        row.updated_at, row.updated_by = datetime.now(UTC), actor.id
        audit(s, actor_type=ActorType.USER, actor_user_id=actor.id, action="email.settings",
              entity_type="email_settings", entity_id="1", before=before, after=body.model_dump(),
              ip=client_ip(request))
    return await _view(request)


@router.post("/test")
async def test_message(request: Request, actor: User = Depends(require_roles(*BOSS))) -> dict:
    """Send a test to the administrator's own address, and say why if it cannot be sent."""
    lim = limiter_of(request)
    if lim is not None and (wait := await lim.consume("email-test", str(actor.id), TESTS_PER_HOUR, 3600)) is not None:
        raise ApiError(429, "TOO_MANY_REQUESTS", "too many tests; try again later",
                       headers={"Retry-After": str(wait)})
    async with sessionmaker_of(request)() as s:
        chosen = await mailer.sender(s)
    problem = await mailer.deliver(actor.email, "Pred X test email",
                                   "This is a test from the Pred X back office. Email sending works.", chosen)
    if problem:
        raise ApiError(502, "EMAIL_SEND_FAILED", problem)
    return {"sent_to": actor.email}
