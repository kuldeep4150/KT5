"""Auth/API behavior that needs no database: token checks, throttling, CORS, validation.
Full flows against Postgres are in test_phase_d_db.py."""

import fakeredis
import httpx
import pytest

from app.core.ratelimit import RateLimiter
from app.core.security import create_access_token
from app.main import create_app


@pytest.fixture
async def client():
    redis = fakeredis.FakeAsyncRedis()
    app = create_app(redis=redis)  # no sessionmaker: any DB access answers 503
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c, redis


async def test_me_requires_bearer_token(client):
    c, _ = client
    r = await c.get("/api/v1/auth/me")
    assert r.status_code == 401 and r.json()["error"] == "NOT_AUTHENTICATED"
    assert r.headers["www-authenticate"] == "Bearer"


async def test_garbage_and_forged_tokens_rejected_before_any_db_access(client):
    c, _ = client
    for tok in ("garbage", "a.b.c"):
        r = await c.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok}"})
        assert r.status_code == 401 and r.json()["error"] == "INVALID_TOKEN"


async def test_valid_token_still_needs_the_user_to_exist(client):
    """Proves the user is loaded on every request (here: no DB -> 503, not a free pass)."""
    import uuid

    c, _ = client
    tok, _ = create_access_token(uuid.uuid4(), "SUPERADMIN")
    r = await c.get("/api/v1/admin/users", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 503 and r.json()["error"] == "DB_UNAVAILABLE"


async def test_login_throttled_per_email_with_retry_after(client):
    c, redis = client
    lim = RateLimiter(redis)
    for _ in range(10):
        await lim.consume("login-email", "victim@example.com", 10, 300)
    r = await c.post("/api/v1/auth/login", json={"email": "Victim@Example.com", "password": "whatever-123"})
    assert r.status_code == 429 and r.json()["error"] == "RATE_LIMITED"  # email normalized before keying
    assert 1 <= int(r.headers["retry-after"]) <= 300


async def test_login_throttled_per_ip(client):
    c, redis = client
    lim = RateLimiter(redis)
    for _ in range(50):
        await lim.consume("login-ip", "127.0.0.1", 50, 300)
    r = await c.post("/api/v1/auth/login", json={"email": "anyone@example.com", "password": "whatever-123"})
    assert r.status_code == 429


@pytest.mark.parametrize("body,field", [
    ({"email": "a@example.com", "password": "short", "full_name": "A"}, "password"),
    ({"email": "a@example.com", "password": "x" * 129, "full_name": "A"}, "password"),
    ({"email": "not-an-email", "password": "long-enough-pw", "full_name": "A"}, "email"),
    ({"email": "a@example.com", "password": "long-enough-pw", "full_name": "A", "role": "SUPERADMIN"}, "role"),
    ({"email": "a@example.com", "password": "long-enough-pw", "full_name": "A", "country": "USA"}, "country"),
])
async def test_register_validation(client, body, field):
    c, _ = client
    r = await c.post("/api/v1/auth/register", json=body)
    assert r.status_code == 422
    assert any(field in ".".join(map(str, e["loc"])) for e in r.json()["detail"])


async def test_cors_preflight_allows_bearer_header(client):
    c, _ = client
    r = await c.options("/api/v1/auth/me", headers={"Origin": "http://localhost:5173",
                                                    "Access-Control-Request-Method": "GET",
                                                    "Access-Control-Request-Headers": "authorization"})
    assert r.status_code == 200 and "authorization" in r.headers["access-control-allow-headers"].lower()
    assert "access-control-allow-credentials" not in r.headers  # bearer tokens, no cookies


async def test_rate_limiter_fails_open_when_redis_is_down():
    class Down:
        def pipeline(self, transaction=True):
            raise ConnectionError("down")

        async def decr(self, k):
            raise ConnectionError("down")

        async def delete(self, k):
            raise ConnectionError("down")

    lim = RateLimiter(Down())  # type: ignore[arg-type]
    assert await lim.consume("x", "k", 1, 60) is None
    await lim.release("x", "k", 60)  # must not raise
    await lim.reset("x", "k", 60)


async def test_consume_is_atomic_under_concurrency():
    """The old check-then-count design let all parallel requests through."""
    import asyncio

    lim = RateLimiter(fakeredis.FakeAsyncRedis())
    results = await asyncio.gather(*[lim.consume("login-email", "v@example.com", 5, 300) for _ in range(20)])
    assert results.count(None) == 5  # exactly `limit` attempts get through


async def test_release_and_reset_give_attempts_back():
    lim = RateLimiter(fakeredis.FakeAsyncRedis())
    for _ in range(3):
        assert await lim.consume("n", "k", 3, 300) is None
    assert await lim.consume("n", "k", 3, 300) is not None  # 4th blocked
    await lim.reset("n", "k", 300)
    assert await lim.consume("n", "k", 3, 300) is None
    await lim.release("n", "k", 300)
    for _ in range(3):
        assert await lim.consume("n", "k", 3, 300) is None
