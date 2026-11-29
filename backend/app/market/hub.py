"""WebSocket price distribution with per-client conflation.

Client -> server (JSON text frames):
    {"op":"subscribe","symbols":["EURUSD",...]}
    {"op":"unsubscribe","symbols":[...]}
    {"op":"ping","id":<any>}
    {"op":"auth","token":"<access token>","login":1000001}   price with that account's group

Server -> client:
    {"t":"welcome","group":"STANDARD-USD","symbols":[...tradable symbols...]}
    {"t":"subscribed","symbols":[...],"rejected":[...]}
    {"t":"q","q":[{"s","b","a","h","l","sp","t","st"}, ...]}   batched, group-priced
    {"t":"pong","id":...,"ts":<server ms>}
    {"t":"authed","login":1000001,"group":"CENT-USC","symbols":[...],"dropped":[...]}
    {"t":"error","code":"...","msg":"..."}

Each client keeps only the LATEST entry per symbol until its next flush
(every `flush_ms`), so a slow client gets fresh prices rather than a growing
backlog; memory per client is bounded by its subscriptions. A client that
can't take a frame within `send_timeout_s` is disconnected.

Anonymous clients get the display group's prices. `auth` switches the session
to an account's group (verified by the app-supplied `authorizer`): current
subscriptions are re-priced at once, and symbols that group can't trade are
dropped. After 5 failed `auth` attempts the connection is closed.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

import orjson

from app.market.cache import QuoteCache
from app.market.pricing import PricingTable, RawQuote, apply_markup

MAX_AUTH_FAILURES = 5


class AuthRejected(Exception):
    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.message = message or code


# (access_token, account_login) -> (group_id, group_name); raises AuthRejected
Authorizer = Callable[[str, int], Awaitable[tuple[int, str]]]

log = logging.getLogger(__name__)


class WebSocketLike(Protocol):
    async def send_text(self, data: str) -> None: ...
    async def receive_text(self) -> str: ...
    async def close(self, code: int = 1000, reason: str | None = None) -> None: ...


class _Session:
    def __init__(self, hub: MarketDataHub, ws: WebSocketLike, group_id: int, group_name: str) -> None:
        self.hub = hub
        self.ws = ws
        self.group_id = group_id
        self.group_name = group_name
        self.subs: set[str] = set()
        self._pending: dict[str, dict[str, Any]] = {}
        self._wake = asyncio.Event()
        self._send_lock = asyncio.Lock()
        self.closed = False
        self.login: int | None = None
        self._auth_failures = 0

    def push(self, symbol: str, entry: dict[str, Any]) -> None:
        self._pending[symbol] = entry  # conflate: newest wins
        self._wake.set()

    async def send(self, obj: dict[str, Any]) -> None:
        async with self._send_lock:
            await asyncio.wait_for(self.ws.send_text(orjson.dumps(obj).decode()), self.hub.send_timeout_s)

    async def sender(self) -> None:
        while not self.closed:
            await self._wake.wait()
            self._wake.clear()
            batch, self._pending = self._pending, {}
            if batch:
                await self.send({"t": "q", "q": list(batch.values())})
            await asyncio.sleep(self.hub.flush_s)

    async def receiver(self) -> None:
        while not self.closed:
            raw = await self.ws.receive_text()
            if len(raw) > 16_384:
                await self.send({"t": "error", "code": "TOO_LARGE", "msg": "message too large"})
                continue
            try:
                msg = orjson.loads(raw)
                op = msg.get("op") if isinstance(msg, dict) else None
            except orjson.JSONDecodeError:
                op, msg = None, {}
            if op == "subscribe":
                await self._subscribe(msg.get("symbols"))
            elif op == "unsubscribe":
                for s in self._symbols_arg(msg.get("symbols")) or []:
                    self.subs.discard(s)
                    self.hub._unindex(self, s)
                    self._pending.pop(s, None)
                await self.send({"t": "unsubscribed", "symbols": sorted(self.subs)})
            elif op == "auth":
                await self._auth(msg.get("token"), msg.get("login"))
            elif op == "ping":
                await self.send({"t": "pong", "id": msg.get("id"), "ts": time.time_ns() // 1_000_000})
            else:
                await self.send({"t": "error", "code": "BAD_REQUEST", "msg": "unknown or malformed op"})

    async def _auth(self, token: Any, login: Any) -> None:
        if self.hub.authorizer is None:
            await self.send({"t": "error", "code": "AUTH_UNAVAILABLE", "msg": "authentication not enabled"})
            return
        if not isinstance(token, str) or not isinstance(login, int) or isinstance(login, bool):
            await self.send({"t": "error", "code": "BAD_REQUEST",
                             "msg": "auth needs token (str) and login (int)"})
            return
        try:
            group_id, group_name = await self.hub.authorizer(token, login)
        except AuthRejected as exc:
            self._auth_failures += 1
            await self.send({"t": "error", "code": exc.code, "msg": exc.message})
            if self._auth_failures >= MAX_AUTH_FAILURES:
                self.closed = True
                raise ConnectionError("too many failed auth attempts") from None
            return
        self.group_id, self.group_name, self.login = group_id, group_name, login
        table = self.hub.pricing()
        dropped = sorted(s for s in self.subs if not (p := table.get(group_id, s)) or not p.enabled)
        for s in dropped:
            self.subs.discard(s)
            self.hub._unindex(self, s)
        self._pending.clear()  # anything queued was priced for the previous group
        await self.send({"t": "authed", "login": login, "group": group_name,
                         "symbols": [p.symbol for p in table.symbols(group_id)], "dropped": dropped})
        for s in self.subs:  # re-price what the client already watches
            q = self.hub.cache.get(s)
            if q is not None and (entry := self.hub._entry(group_id, q)) is not None:
                self.push(s, entry)

    @staticmethod
    def _symbols_arg(v: Any) -> list[str] | None:
        if not isinstance(v, list) or not all(isinstance(s, str) and 0 < len(s) <= 32 for s in v):
            return None
        return list(dict.fromkeys(v))  # de-dup, keep order

    async def _subscribe(self, arg: Any) -> None:
        symbols = self._symbols_arg(arg)
        if symbols is None:
            await self.send({"t": "error", "code": "BAD_REQUEST", "msg": "symbols must be a list of names"})
            return
        table = self.hub.pricing()
        ok, rejected = [], []
        for s in symbols:
            p = table.get(self.group_id, s)
            if p is None or not p.enabled:
                rejected.append(s)
            elif s not in self.subs and len(self.subs) + len(ok) >= self.hub.max_symbols:
                rejected.append(s)  # count this request's additions too, not only existing subs
            else:
                ok.append(s)
        for s in ok:
            self.subs.add(s)
            self.hub._index(self, s)
        await self.send({"t": "subscribed", "symbols": sorted(self.subs), "rejected": rejected})
        for s in ok:  # snapshot: current price right away
            q = self.hub.cache.get(s)
            if q is not None:
                entry = self.hub._entry(self.group_id, q)
                if entry is not None:
                    self.push(s, entry)


class MarketDataHub:
    def __init__(self, cache: QuoteCache, pricing: Callable[[], PricingTable], *, flush_ms: int = 100,
                 max_symbols: int = 200, send_timeout_s: float = 10.0, max_connections: int = 5000,
                 authorizer: Authorizer | None = None) -> None:
        self.cache = cache
        self.pricing = pricing
        self.flush_s = flush_ms / 1000
        self.max_symbols = max_symbols
        self.send_timeout_s = send_timeout_s
        self.max_connections = max_connections
        self.authorizer = authorizer
        self._sessions: set[_Session] = set()
        self._by_symbol: dict[str, set[_Session]] = {}
        cache.add_listener(self._on_quote)

    @property
    def connections(self) -> int:
        return len(self._sessions)

    def _index(self, session: _Session, symbol: str) -> None:
        self._by_symbol.setdefault(symbol, set()).add(session)

    def _unindex(self, session: _Session, symbol: str) -> None:
        subs = self._by_symbol.get(symbol)
        if subs is not None:
            subs.discard(session)
            if not subs:
                del self._by_symbol[symbol]

    def _entry(self, group_id: int, q: RawQuote) -> dict[str, Any] | None:
        p = self.pricing().get(group_id, q.symbol)
        if p is None or not p.enabled:
            return None
        try:
            return apply_markup(q, p).to_client()
        except ValueError:
            log.exception("cannot price %s for group %s", q.symbol, group_id)
            return None

    def _on_quote(self, q: RawQuote) -> None:
        sessions = self._by_symbol.get(q.symbol)
        if not sessions:
            return
        per_group: dict[int, dict[str, Any] | None] = {}  # price once per group, not per client
        for s in sessions:
            if s.group_id not in per_group:
                per_group[s.group_id] = self._entry(s.group_id, q)
            entry = per_group[s.group_id]
            if entry is not None:
                s.push(q.symbol, entry)

    async def serve(self, ws: WebSocketLike, group_id: int, group_name: str) -> None:
        """Run one client until it disconnects. The caller has already accepted `ws`."""
        if len(self._sessions) >= self.max_connections:
            # unauthenticated endpoint (until Phase D): bound memory/CPU per process
            with contextlib.suppress(Exception):
                await ws.send_text(orjson.dumps({"t": "error", "code": "BUSY",
                                                 "msg": "too many connections"}).decode())
                await ws.close(1013)
            return
        session = _Session(self, ws, group_id, group_name)
        self._sessions.add(session)
        tasks: list[asyncio.Task[None]] = []
        try:
            await session.send({"t": "welcome", "group": group_name,
                                "symbols": [p.symbol for p in self.pricing().symbols(group_id)]})
            tasks = [asyncio.create_task(session.receiver()), asyncio.create_task(session.sender())]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                if t.exception() is not None and not isinstance(t.exception(), asyncio.CancelledError):
                    log.debug("ws session ended: %r", t.exception())
        except Exception as exc:  # disconnect during welcome, send timeout, ...
            log.debug("ws session ended early: %r", exc)
        finally:
            session.closed = True
            self._sessions.discard(session)
            for t in tasks:
                t.cancel()
            for t in tasks:
                with contextlib.suppress(BaseException):
                    await t
            for s in list(session.subs):
                self._unindex(session, s)
            with contextlib.suppress(Exception):
                await ws.close()
