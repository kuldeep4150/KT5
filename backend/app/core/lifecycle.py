"""Run a long-lived process so that `docker stop` shuts it down cleanly.

A process running as PID 1 ignores SIGTERM unless it installs a handler; Docker would
wait its grace period and then kill it, skipping every cleanup step.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from collections.abc import Callable, Coroutine
from typing import Any

log = logging.getLogger(__name__)


def run_service(main: Callable[[], Coroutine[Any, Any, int | None]]) -> int:
    """Run `main()` until it returns, SIGTERM or Ctrl+C. SIGTERM cancels it once, so its
    `finally` blocks run. Returns the exit code (0 after a requested stop); errors propagate."""

    async def runner() -> int:
        loop = asyncio.get_running_loop()
        task = asyncio.current_task()
        assert task is not None
        stopping = False

        def stop() -> None:
            nonlocal stopping
            if not stopping:  # a second signal must not interrupt the cleanup
                stopping = True
                log.info("SIGTERM received: stopping")
                task.cancel()

        previous = signal.signal(signal.SIGTERM, lambda *_: loop.call_soon_threadsafe(stop))
        try:
            return await main() or 0
        except asyncio.CancelledError:
            if not stopping:
                raise
            return 0
        finally:
            signal.signal(signal.SIGTERM, previous)

    with contextlib.suppress(KeyboardInterrupt):
        return asyncio.run(runner())
    return 0
