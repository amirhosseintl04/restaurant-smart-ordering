"""Graceful shutdown for the long-running worker processes (relay, consumer runner).

SIGTERM (what `docker stop` sends) and SIGINT set an `asyncio.Event`; the worker finishes
its current batch or message and exits. On Windows, where the event loop cannot install
signal handlers, the standard `signal` module is used instead.
"""

import asyncio
import contextlib
import signal


def install_shutdown_handlers(stop: asyncio.Event) -> None:
    """Set `stop` on SIGTERM or SIGINT. Call from inside the running event loop."""
    loop = asyncio.get_running_loop()
    for name in ("SIGTERM", "SIGINT"):
        number = getattr(signal, name, None)
        if number is None:
            continue
        try:
            loop.add_signal_handler(number, stop.set)
        except NotImplementedError:  # Windows event loops
            with contextlib.suppress(ValueError):  # not the main thread
                signal.signal(number, lambda *_: loop.call_soon_threadsafe(stop.set))


async def wait_or_stop(stop: asyncio.Event, seconds: float) -> None:
    """Sleep for `seconds`, returning early when `stop` is set."""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)
