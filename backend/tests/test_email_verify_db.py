"""Registration with a mobile number and an emailed confirmation code, on real PostgreSQL."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta

import fakeredis
import httpx
import pytest
from sqlalchemy import select, update

from app.core.config import get_settings
from app.main import create_app
from app.models import EmailCode, User
from app.services import mailer
from tests.test_deposits_db import DSN
from tests.test_engine_db import env  # noqa: F401  (fixture)

pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]
PW = "correct horse battery"


class Box:
    def __init__(self):
        self.sent: list[tuple[str, str]] = []
        self.works = True

    async def send(self, to, subject, text, chosen):
        if self.works:
            self.sent.append((to, re.search(r"\b(\d{6})\b", text)[1]))
        return self.works

    @property
    def code(self) -> str:
        return self.sent[-1][1]


@pytest.fixture
async def mail(env, monkeypatch):  # noqa: F811
    """The API with confirmation switched on and a mailbox in place of the email service."""
    monkeypatch.setenv("KT5_EMAIL_API_KEY", "unit-test-key")
    monkeypatch.setenv("KT5_EMAIL_FROM", "no-reply@example.com")
    get_settings.cache_clear()
    box = Box()
    monkeypatch.setattr(mailer, "send", box.send)
    app = create_app(None, sessionmaker=env.sm, redis=fakeredis.FakeAsyncRedis())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c, box
    get_settings.cache_clear()


def _email() -> str:
    return f"v-{uuid.uuid4().hex[:12]}@example.com"


async def _register(c, email, password=PW, phone="+91 98765-43210"):
    return await c.post("/api/v1/auth/register", json={"email": email, "password": password,
                                                       "full_name": "New Client", "phone": phone})


async def _login(c, email, password=PW):
    return await c.post("/api/v1/auth/login", json={"email": email, "password": password})


async def _verify(c, email, code, password=PW):
    return await c.post("/api/v1/auth/verify-email", json={"email": email, "password": password, "code": code})


async def _resend(c, email, password=PW):
    return await c.post("/api/v1/auth/verify-email/resend", json={"email": email, "password": password})


async def _later(env):  # noqa: F811  - the minute between two codes has passed
    async with env.sm() as s, s.begin():
        await s.execute(update(EmailCode).values(sent_at=datetime.now(UTC) - timedelta(minutes=2)))


def _wrong(code: str) -> str:
    return f"{(int(code) + 1) % 1_000_000:06d}"


async def test_a_new_user_signs_in_only_after_the_emailed_code(env, mail):  # noqa: F811
    c, box = mail
    email = _email()
    r = await _register(c, email)
    assert r.status_code == 201 and r.json()["verification_required"] and r.json()["email_sent"]
    assert r.json()["phone"] == "+919876543210" and "code" not in r.json() and box.sent[-1][0] == email
    assert (await _login(c, email)).json()["error"] == "EMAIL_NOT_VERIFIED"
    assert (await _login(c, email, "wrong password here")).json()["error"] == "INVALID_CREDENTIALS"
    async with env.sm() as s:
        row = (await s.scalars(select(EmailCode).join(User, User.id == EmailCode.user_id)
                               .where(User.email == email))).one()
    assert box.code not in row.code_hash
    assert (await _verify(c, email, box.code, "wrong password here")).status_code == 401
    assert (await _verify(c, email, _wrong(box.code))).json()["error"] == "CODE_INVALID"
    assert (await _verify(c, email, box.code)).status_code == 204
    assert (await _login(c, email)).status_code == 200
    assert (await _register(c, email)).json()["error"] == "EMAIL_TAKEN"
    async with env.sm() as s:
        user = await s.scalar(select(User).where(User.email == email))
    assert not user.email_pending and user.email_verified_at is not None


async def test_five_wrong_tries_end_the_code_and_a_new_one_works(env, mail):  # noqa: F811
    c, box = mail
    email = _email()
    await _register(c, email)
    first = box.code
    for _ in range(5):
        assert (await _verify(c, email, _wrong(first))).json()["error"] == "CODE_INVALID"
    assert (await _verify(c, email, first)).json()["error"] == "CODE_EXPIRED"
    soon = await _resend(c, email)
    assert soon.json()["error"] == "CODE_TOO_SOON" and int(soon.headers["Retry-After"]) <= 60
    await _later(env)
    assert (await _resend(c, email)).status_code == 204
    assert (await _verify(c, email, box.code)).status_code == 204


async def test_an_old_code_expires(env, mail):  # noqa: F811
    c, box = mail
    email = _email()
    await _register(c, email)
    async with env.sm() as s, s.begin():
        await s.execute(update(EmailCode).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    assert (await _verify(c, email, box.code)).json()["error"] == "CODE_EXPIRED"


async def test_registering_again_replaces_unconfirmed_details_and_needs_the_new_code(env, mail):  # noqa: F811
    c, box = mail
    email = _email()
    await _register(c, email, "someone else's choice")
    stale = box.code
    # straight away: refused, and nothing was replaced
    assert (await _register(c, email)).json()["error"] == "CODE_TOO_SOON"
    assert (await _login(c, email, "someone else's choice")).json()["error"] == "EMAIL_NOT_VERIFIED"
    await _later(env)
    assert (await _register(c, email)).status_code == 201
    assert (await _verify(c, email, box.code, "someone else's choice")).status_code == 401
    if stale != box.code:
        assert (await _verify(c, email, stale)).json()["error"] == "CODE_INVALID"
    assert (await _verify(c, email, box.code)).status_code == 204
    assert (await _login(c, email)).status_code == 200


async def test_a_failed_email_can_be_asked_for_again_at_once(env, mail):  # noqa: F811
    c, box = mail
    email = _email()
    box.works = False
    r = await _register(c, email)
    assert r.status_code == 201 and not r.json()["email_sent"]
    assert (await _resend(c, email)).json()["error"] == "EMAIL_SEND_FAILED"
    box.works = True
    assert (await _resend(c, email)).status_code == 204
    assert (await _verify(c, email, box.code)).status_code == 204


async def test_one_address_gets_only_a_few_codes_an_hour(env, mail):  # noqa: F811
    c, box = mail
    email = _email()
    await _register(c, email)
    for _ in range(4):
        await _later(env)
        assert (await _resend(c, email)).status_code == 204
    await _later(env)
    assert (await _resend(c, email)).status_code == 429
    assert len([1 for to, _ in box.sent if to == email]) == 5


@pytest.mark.parametrize("phone", [None, "", "9876543210", "+0123456789", "+91 abc", "+1234567"])
async def test_a_mobile_number_with_country_code_is_required(env, mail, phone):  # noqa: F811
    c, box = mail
    r = await c.post("/api/v1/auth/register", json={"email": _email(), "password": PW, "full_name": "N",
                                                    **({} if phone is None else {"phone": phone})})
    assert r.status_code == 422 and "phone" in str(r.json()["detail"]) and not box.sent


async def test_without_an_email_service_registration_works_as_before(env, monkeypatch):  # noqa: F811
    monkeypatch.delenv("KT5_EMAIL_API_KEY", raising=False)
    get_settings.cache_clear()
    app = create_app(None, sessionmaker=env.sm, redis=fakeredis.FakeAsyncRedis())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        email = _email()
        r = await _register(c, email)
        assert r.status_code == 201 and not r.json()["verification_required"]
        assert (await _login(c, email)).status_code == 200
        assert (await _resend(c, email)).json()["error"] == "VERIFICATION_OFF"
    get_settings.cache_clear()
