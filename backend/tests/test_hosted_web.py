"""Hosting without Nginx (Render): the API serves the built terminal itself, with the same
protections, and works out the client's address behind the host's proxy."""

from __future__ import annotations

import re
import ssl
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.api.deps import client_ip
from app.core.config import Settings, get_settings
from app.db.tls import connect_args
from app.main import create_app
from app.web import SECURITY_HEADERS

ROOT = Path(__file__).resolve().parents[2]
STRONG = {"env": "prod", "jwt_secret": "x" * 48, "allowed_origins": ["https://kt5.example"],
          "gateway_allow_plaintext": True}


@pytest.fixture
def site(tmp_path, monkeypatch):
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<!doctype html><title>terminal</title>")
    (web / "assets" / "app-1.js").write_text("console.log(1)" * 200)
    (tmp_path / "secret.txt").write_text("outside the web folder")
    monkeypatch.setenv("KT5_WEB_DIR", str(web))
    get_settings.cache_clear()
    yield create_app()
    get_settings.cache_clear()


async def _request(app, method: str, path: str, **kw) -> httpx.Response:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://kt5.example") as c:
        return await c.request(method, path, **kw)


async def test_serves_the_terminal_assets_and_client_side_routes(site):
    for path in ("/", "/index.html", "/some/page"):
        r = await _request(site, "GET", path)
        assert r.status_code == 200 and "terminal" in r.text and r.headers["cache-control"] == "no-cache", path
    r = await _request(site, "GET", "/assets/app-1.js")
    assert r.status_code == 200 and "immutable" in r.headers["cache-control"]
    assert (await _request(site, "GET", "/assets/gone.js")).status_code == 404
    assert (await _request(site, "HEAD", "/")).status_code == 200  # hosts probe with HEAD


async def test_api_paths_are_never_answered_with_the_web_page(site):
    for path in ("/api/v1/nothing", "/api", "/ws/nothing", "/health/nothing"):
        r = await _request(site, "GET", path)
        assert r.status_code == 404 and "terminal" not in r.text, path
    assert (await _request(site, "GET", "/health")).json()["status"] == "ok"


@pytest.mark.parametrize("path", ["/..%2Fsecret.txt", "/assets/..%2F..%2Fsecret.txt", "/%2e%2e/secret.txt"])
async def test_files_outside_the_web_folder_cannot_be_read(site, path):
    assert "outside the web folder" not in (await _request(site, "GET", path)).text


async def test_every_response_carries_the_same_security_headers_as_nginx(site):
    conf = (ROOT / "infra" / "nginx" / "security-headers.conf").read_text(encoding="utf-8")
    assert dict(re.findall(r'add_header (\S+) "([^"]*)"', conf)) == SECURITY_HEADERS
    for path in ("/", "/assets/app-1.js", "/health", "/api/v1/nothing"):
        r = await _request(site, "GET", path)
        for name, value in SECURITY_HEADERS.items():
            assert r.headers[name] == value, (path, name)


async def test_oversized_requests_are_refused_with_or_without_a_declared_length(site):
    body = b'{"email":"' + b"a" * 70_000 + b'"}'
    r = await _request(site, "POST", "/api/v1/auth/login", content=body)
    assert r.status_code == 413

    async def chunks():
        for _ in range(20):
            yield b"a" * 5_000

    r = await _request(site, "POST", "/api/v1/auth/login", content=chunks())
    assert r.status_code == 413


async def test_api_documentation_is_off_outside_development(monkeypatch):
    for key, value in (("KT5_ENV", "prod"), ("KT5_JWT_SECRET", "x" * 48), ("KT5_GATEWAY_ALLOW_PLAINTEXT", "true"),
                       ("KT5_ALLOWED_ORIGINS", '["https://kt5.example"]')):
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    try:
        app = create_app()
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert (await _request(app, "GET", path)).status_code == 404, path
    finally:
        get_settings.cache_clear()


def _req(peer: str, forwarded: str | None):
    headers = {} if forwarded is None else {"x-forwarded-for": forwarded}
    return SimpleNamespace(client=SimpleNamespace(host=peer), headers=headers)


@pytest.mark.parametrize(("hops", "forwarded", "expected"), [
    (0, "6.6.6.6", "10.0.0.9"),  # no proxy configured: the header is ignored
    (1, "6.6.6.6, 203.0.113.7", "203.0.113.7"),  # only what OUR proxy appended counts
    (2, "6.6.6.6, 203.0.113.7, 10.1.1.1", "203.0.113.7"),
    (1, None, "10.0.0.9"),
    (2, "203.0.113.7", "10.0.0.9"),  # fewer entries than proxies: don't trust any
    (1, "not-an-address", "10.0.0.9"),  # would break the database column
    (1, "6.6.6.6, 2001:db8::1", "2001:db8::1"),
])
def test_client_address_comes_only_from_trusted_proxies(monkeypatch, hops, forwarded, expected):
    monkeypatch.setenv("KT5_TRUSTED_PROXY_HOPS", str(hops))
    get_settings.cache_clear()
    try:
        assert client_ip(_req("10.0.0.9", forwarded)) == expected
    finally:
        get_settings.cache_clear()


def test_database_certificate_can_be_verified(tmp_path):
    assert connect_args(Settings(**STRONG)) == {}
    with pytest.raises(FileNotFoundError):  # a wrong path must stop the service, not silently skip verification
        connect_args(Settings(**STRONG, database_ca_file=str(tmp_path / "missing.crt")))
    ca = Path(ssl.get_default_verify_paths().cafile or "")
    if ca.is_file():
        ctx = connect_args(Settings(**STRONG, database_ca_file=str(ca)))["ssl"]
        assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
