"""The support chat: the help bot's answers, handing over to the team, and who may see what."""

from __future__ import annotations

import pytest

from app.models.enums import UserRole
from app.services import support_bot
from tests.test_deposits_db import DSN, _client, _staff, api  # noqa: F401  (fixtures)
from tests.test_engine_db import env  # noqa: F401  (fixture)


@pytest.mark.parametrize("question,expected", [
    ("How do I add funds?", "Add funds (USDT)"),
    ("how to WITHDRAW my usdt", "To withdraw"),
    ("What is a Cent account?", "100 USC = 1 USD"),
    ("What charges apply?", "spread"),
    ("How do I set a stop loss?", "Stop Loss"),
    ("How do I withdraw?", "minimum is 10 USDT"),
    ("how to move money to my wallet", "main wallet"),
    ("Should I buy gold today?", "can't give trading or investment advice"),
    ("hi", "Hello!"),
    ("what is the high of gold", "Market Watch"),  # "hi" must not match "high"
])
def test_common_questions_are_answered(question, expected):
    reply = support_bot.answer(question)
    assert expected in reply.text and not reply.to_staff


@pytest.mark.parametrize("question", [
    "I want to talk to a human", "my deposit is not added", "I didn't receive my withdrawal", "I forgot my password",
    "I can't sign in", "this is a scam", "sent USDT on the wrong network", "qwerty zzz", "मेरा पैसा",
])
def test_problems_and_unknown_questions_go_to_the_team(question):
    reply = support_bot.answer(question)
    assert reply.to_staff and reply.text == support_bot.HANDOVER


async def _say(api, auth, body):  # noqa: F811
    return await api.post("/api/v1/support/messages", headers=auth, json={"body": body})


@pytest.mark.db
@pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")
async def test_the_bot_answers_then_hands_over_and_staff_reply(env, api):  # noqa: F811
    _, staff, _ = await _staff(env, UserRole.ADMIN)
    _, user, auth = await _client(env)
    empty = (await api.get("/api/v1/support", headers=auth)).json()
    assert empty["messages"] == [] and not empty["with_staff"] and empty["questions"]

    first = (await _say(api, auth, "How do I withdraw?")).json()
    assert [m["sender"] for m in first["messages"]] == ["CLIENT", "BOT"] and not first["waiting"]
    second = (await _say(api, auth, "my deposit is missing")).json()
    assert second["with_staff"] and second["waiting"]
    third = (await _say(api, auth, "How do I withdraw?")).json()  # the bot stays silent now
    assert [m["sender"] for m in third["messages"]][-1] == "CLIENT" and len(third["messages"]) == 5

    url = f"/api/v1/admin/support/{user.id}"
    listed = (await api.get("/api/v1/admin/support?waiting=true&limit=500", headers=staff)).json()
    assert str(user.id) in [t["user_id"] for t in listed["threads"]] and listed["waiting"] >= 1
    assert (await api.post(f"{url}/reply", headers=staff, json={"body": "We are checking."})).status_code == 204
    seen = (await api.get("/api/v1/support", headers=auth)).json()
    assert seen["unread"] == 1 and not seen["waiting"] and seen["messages"][-1]["sender"] == "STAFF"
    assert "author_id" not in seen["messages"][-1]
    await api.post("/api/v1/support/read", headers=auth, json={"id": seen["messages"][-1]["id"]})
    assert (await api.get("/api/v1/support", headers=auth)).json()["unread"] == 0

    assert (await api.post(f"{url}/close", headers=staff)).status_code == 204
    closed = (await api.get(url, headers=staff)).json()
    assert not closed["with_staff"] and "closed" in closed["messages"][-1]["body"]
    assert (await _say(api, auth, "How do I withdraw?")).json()["messages"][-1]["sender"] == "BOT"


@pytest.mark.db
@pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")
async def test_each_client_sees_only_their_own_and_only_staff_reply(env, api):  # noqa: F811
    _, dealer, _ = await _staff(env, UserRole.DEALER)
    _, user, auth = await _client(env)
    _, _, other = await _client(env)
    assert (await api.post("/api/v1/support/human", headers=auth)).json()["waiting"]
    again = (await api.post("/api/v1/support/human", headers=auth)).json()
    assert len(again["messages"]) == 1
    assert (await api.get("/api/v1/support", headers=other)).json()["messages"] == []
    url = f"/api/v1/admin/support/{user.id}"
    assert (await api.get("/api/v1/admin/support", headers=other)).status_code == 403
    assert (await api.get(url, headers=other)).status_code == 403
    assert (await api.post(f"{url}/reply", headers=auth, json={"body": "fake"})).status_code == 403
    assert (await api.get(url, headers=dealer)).status_code == 200
    assert (await api.post(f"{url}/reply", headers=dealer, json={"body": "read only"})).status_code == 403
    assert (await api.get("/api/v1/support")).status_code == 401
    assert (await _say(api, auth, "   ")).status_code == 422
    assert (await _say(api, auth, "x" * 1001)).status_code == 422


@pytest.mark.db
@pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")
async def test_messages_are_limited(env, api):  # noqa: F811
    _, _, auth = await _client(env)
    codes = [(await _say(api, auth, "hi")).status_code for _ in range(21)]
    assert codes == [201] * 20 + [429]


@pytest.mark.db
@pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")
async def test_clearing_empties_the_clients_view_but_keeps_the_record(env, api):  # noqa: F811
    _, staff, _ = await _staff(env, UserRole.ADMIN)
    _, user, auth = await _client(env)
    _, _, other = await _client(env)
    url = f"/api/v1/admin/support/{user.id}"
    assert (await api.post("/api/v1/support/clear", headers=auth)).json()["messages"] == []  # nothing yet
    await _say(api, auth, "hi")
    await _say(api, other, "hi")
    cleared = (await api.post("/api/v1/support/clear", headers=auth)).json()
    assert cleared["messages"] == [] and not cleared["with_staff"]
    assert len((await api.get(url, headers=staff)).json()["messages"]) == 2
    assert len((await api.get("/api/v1/support", headers=other)).json()["messages"]) == 2

    # a request still waiting stays open, and the team's answer shows up
    await api.post("/api/v1/support/human", headers=auth)
    waiting = (await api.post("/api/v1/support/clear", headers=auth)).json()
    assert waiting["messages"] == [] and waiting["waiting"] and waiting["with_staff"]
    await api.post(f"{url}/reply", headers=staff, json={"body": "Here we are."})
    seen = (await api.get("/api/v1/support", headers=auth)).json()
    assert [m["body"] for m in seen["messages"]] == ["Here we are."] and seen["unread"] == 1
    # once answered, clearing goes back to the assistant
    done = (await api.post("/api/v1/support/clear", headers=auth)).json()
    assert done["unread"] == 0 and not done["with_staff"]
    assert (await _say(api, auth, "hi")).json()["messages"][-1]["sender"] == "BOT"
