"""Fixed-window attempt counters in Redis, shared by every API process.

`consume` RESERVES an attempt atomically (INCR) before the expensive work
runs, so parallel requests can't all slip past the check: a separate
"is it blocked? ... later count the failure" sequence would let any number of
concurrent guesses through. After success the caller gives the attempt back
(`release`) or clears the counter (`reset`), so in effect failures are counted.

If Redis is unreachable the limiter fails OPEN (logged) rather than locking
every user out; the bounded Argon2 pool still caps brute-force throughput.
"""

from __future__ import annotations

import logging
import time

from redis.asyncio import Redis

log = logging.getLogger(__name__)


class RateLimiter:
    def __init__(self, redis: Redis, prefix: str = "kt5:rl") -> None:
        self._r = redis
        self._prefix = prefix

    def _key(self, name: str, key: str, window_s: int) -> tuple[str, int]:
        now = int(time.time())
        bucket = now // window_s
        retry_after = (bucket + 1) * window_s - now
        return f"{self._prefix}:{name}:{key}:{bucket}", max(retry_after, 1)

    async def consume(self, name: str, key: str, limit: int, window_s: int) -> int | None:
        """Reserve one attempt. Returns seconds to wait if over `limit`, else None."""
        k, retry_after = self._key(name, key, window_s)
        try:
            pipe = self._r.pipeline(transaction=True)
            pipe.incr(k)
            pipe.expire(k, window_s + 5)
            count, _ = await pipe.execute()
        except Exception:
            log.exception("rate limiter unavailable (fail open)")
            return None
        return retry_after if int(count) > limit else None

    async def release(self, name: str, key: str, window_s: int) -> None:
        """Give back an attempt reserved by `consume` (e.g. it succeeded)."""
        k, _ = self._key(name, key, window_s)
        try:
            await self._r.decr(k)
        except Exception:
            log.exception("rate limiter unavailable")

    async def reset(self, name: str, key: str, window_s: int) -> None:
        k, _ = self._key(name, key, window_s)
        try:
            await self._r.delete(k)
        except Exception:
            log.exception("rate limiter unavailable")
