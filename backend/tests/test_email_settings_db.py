"""The email sender set in the back office: who may change it, and when codes are asked for."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import delete

from app.core.config import get_settings
from app.models import EmailSetting
from app.models.enums import UserRole
from app.services import mailer
from tests.test_deposits_db import DSN, _client, _staff, api  # noqa: F401  (fixtures)
from tests.test_engine_db import env  # noqa: F401  (fixture)

pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]
URL = "/api/v1/admin/email"
GOOD = {"from_email": "codes@example.com", "from_name": "KT5", "codes_on": True}


@pytest.fixture
async def clean(env, monkeypatch):  # noqa: F811
    async def wipe():
        async with env.sm() as s, s.begin():
            await s.execute(delete(EmailSetting))

    for name in ("KT5_EMAIL_API_KEY", "KT5_EMAIL_FROM", "KT5_EMAIL_LOG_CODES"):
        monkeypatch.delenv(name, raising=False)
    await wipe()
    get_settings.cache_clear()
    yield monkeypatch
    await wipe()
    get_settings.cache_clear()


def _key(monkeypatch):
    monkeypatch.setenv("KT5_EMAIL_API_KEY", "secret-test-key-value")
    get_settings.cache_clear()


async def _register(api):  # noqa: F811
    return (await api.post("/api/v1/auth/register", json={
        "email": f"s-{uuid.uuid4().hex[:12]}@example.com", "password": "correct horse battery",
        "full_name": "New", "phone": "+919800000000"})).json()


async def test_only_a_super_administrator_changes_it(env, api, clean):  # noqa: F811
    _, boss, _ = await _staff(env, UserRole.SUPERADMIN)
    _, admin, _ = await _staff(env, UserRole.ADMIN)
    _, _, client = await _client(env)
    assert (await api.get(URL, headers=client)).status_code == 403
    assert (await api.get(URL, headers=admin)).json()["source"] == "none"
    assert (await api.put(URL, headers=admin, json=GOOD)).status_code == 403
    assert (await api.post(f"{URL}/test", headers=admin)).status_code == 403
    for bad in ({**GOOD, "from_email": "nonsense"}, {**GOOD, "from_name": "A <b@c.d>"}, {**GOOD, "from_name": " "}):
        assert (await api.put(URL, headers=boss, json=bad)).status_code == 422
    saved = (await api.put(URL, headers=boss, json=GOOD)).json()
    assert (saved["from_email"], saved["source"], saved["key_set"], saved["active"]) == (
        "codes@example.com", "back office", False, False)  # no key yet: nothing is asked


async def test_codes_follow_the_back_office_switch_once_there_is_a_key(env, api, clean, monkeypatch):  # noqa: F811
    _, boss, _ = await _staff(env, UserRole.SUPERADMIN)
    sent = []

    async def send(to, subject, text, chosen):
        sent.append((to, chosen.email, chosen.name))
        return True

    monkeypatch.setattr(mailer, "send", send)
    _key(clean)
    await api.put(URL, headers=boss, json={**GOOD, "codes_on": False})
    assert not (await _register(api))["verification_required"] and not sent
    state = await api.put(URL, headers=boss, json={**GOOD, "from_name": "KT5 Trading"})
    assert state.json()["active"] and "secret-test-key-value" not in state.text
    made = await _register(api)
    assert made["verification_required"] and sent == [(made["email"], "codes@example.com", "KT5 Trading")]


async def test_the_test_message_says_why_it_failed(env, api, clean, monkeypatch):  # noqa: F811
    _, boss, _ = await _staff(env, UserRole.SUPERADMIN)
    await api.put(URL, headers=boss, json=GOOD)
    no_key = await api.post(f"{URL}/test", headers=boss)
    assert no_key.status_code == 502 and "key is not set" in no_key.json()["message"]
    _key(clean)
    posted = []
    monkeypatch.setattr(mailer, "_post", lambda key, payload: posted.append(payload))
    ok = await api.post(f"{URL}/test", headers=boss)
    assert ok.status_code == 200 and posted[0]["to"] == [{"email": ok.json()["sent_to"]}]
    assert posted[0]["sender"] == {"email": "codes@example.com", "name": "KT5"}

    def refused(key, payload):
        import io
        import urllib.error

        raise urllib.error.HTTPError(mailer.URL, 401, "no", {}, io.BytesIO(b'{"message":"unrecognised IP address"}'))

    monkeypatch.setattr(mailer, "_post", refused)
    r = await api.post(f"{URL}/test", headers=boss)
    assert r.status_code == 502 and r.json()["message"] == "the email service answered 401: unrecognised IP address"
