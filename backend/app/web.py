"""Serving the built web terminal from the API itself, for hosts without our Nginx (Render).

Enabled by KT5_WEB_DIR. Adds what Nginx does in the Compose deployment: security headers,
a request size limit, compression, long caching for hashed assets, and the single-page
fallback. TLS is the host's job.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# keep identical to infra/nginx/security-headers.conf (a test compares them)
SECURITY_HEADERS = {
    "Strict-Transport-Security": "max-age=31536000",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; "
                               "form-action 'self'; frame-ancestors 'none'",
}
MAX_BODY = 64 * 1024
_NOT_PAGES = ("api", "ws", "health")


class SecurityHeaders:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                names = {k.lower().encode() for k in SECURITY_HEADERS}
                message["headers"] = [h for h in message.get("headers", []) if h[0].lower() not in names] + \
                    [(k.lower().encode(), v.encode()) for k, v in SECURITY_HEADERS.items()]
            await send(message)

        await self.app(scope, receive, with_headers)


class BodyLimit:
    """Refuse large request bodies, whether or not the client declares a length."""

    def __init__(self, app: ASGIApp, limit: int = MAX_BODY) -> None:
        self.app, self.limit = app, limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        # read the whole (small) body first, so the answer is a clean 413 whatever the route does
        body = bytearray()
        more = True
        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > self.limit:
            return await self._refuse(scope, receive, send)
        while more:
            message = await receive()
            if message["type"] != "http.request":  # client went away
                return None
            body += message.get("body", b"")
            more = message.get("more_body", False)
            if len(body) > self.limit:
                return await self._refuse(scope, receive, send)
        sent = False

        async def replay() -> Message:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)

    async def _refuse(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = JSONResponse({"error": "REQUEST_TOO_LARGE", "message": "request body too large"}, 413)
        await response(scope, receive, send)


def serve_web(app: FastAPI, folder: str) -> None:
    """Call after every API route is registered: the catch-all route must come last."""
    root = Path(folder).resolve()
    index = root / "index.html"
    if not index.is_file():
        raise RuntimeError(f"KT5_WEB_DIR {folder!r} has no index.html: build the web terminal first")

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def page(path: str) -> FileResponse:
        first = path.split("/", 1)[0]
        if first in _NOT_PAGES:
            raise HTTPException(404)
        file = (root / path).resolve()
        if file.is_relative_to(root) and file.is_file() and file != index:
            cache = "public, max-age=31536000, immutable" if first == "assets" else "no-cache"
            return FileResponse(file, headers={"Cache-Control": cache})
        if first == "assets":  # a missing script must not come back as a web page
            raise HTTPException(404)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    app.add_middleware(BodyLimit)
    app.add_middleware(GZipMiddleware, minimum_size=1000)
    app.add_middleware(SecurityHeaders)  # added last = outermost: covers refusals too
