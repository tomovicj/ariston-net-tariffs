"""Run the collector every hour inside the web process."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from typing import Any, Awaitable, Callable, Optional

from . import db
from .collector import LoginError, NoDataError, collect_once
from .config import Config

log = logging.getLogger("ariston_tariffs.scheduler")

RETRY_DELAYS = (
    dt.timedelta(minutes=5),
    dt.timedelta(minutes=15),
    dt.timedelta(minutes=30),
)
RECENT = dt.timedelta(hours=1)


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def next_run(now: dt.datetime, minute: int) -> dt.datetime:
    """The next HH:minute strictly after `now`."""
    slot = now.replace(minute=minute, second=0, microsecond=0)
    if slot <= now:
        slot += dt.timedelta(hours=1)
    return slot


def _last_success_time(cfg: Config) -> Optional[dt.datetime]:
    conn = db.connect(cfg.database)
    try:
        record = db.last_success(conn)
    finally:
        conn.close()
    return record.finished_at if record else None


async def _sleep_until(
    target: dt.datetime,
    clock: Callable[[], dt.datetime],
    sleep: Callable[[float], Awaitable[Any]],
    stop: asyncio.Event,
) -> bool:
    """Sleep until `target`; return True if `stop` was set meanwhile."""
    delay = max(0.0, (target - clock()).total_seconds())
    if stop.is_set():
        return True
    waiter = asyncio.ensure_future(stop.wait())
    sleeper = asyncio.ensure_future(sleep(delay))
    try:
        await asyncio.wait({waiter, sleeper}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (waiter, sleeper):
            task.cancel()
    return stop.is_set()


async def run_scheduler(
    cfg: Config,
    *,
    stop: Optional[asyncio.Event] = None,
    collect: Callable[..., Awaitable[dict[int, int]]] = collect_once,
    clock: Callable[[], dt.datetime] = utcnow,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
) -> None:
    """Collect on start if stale, then hourly. Retries transient errors. Never raises."""
    stop = stop or asyncio.Event()

    async def attempt() -> Optional[bool]:
        """True = ok, False = transient failure, None = do not retry."""
        try:
            saved = await collect(cfg)
        except (LoginError, NoDataError) as error:
            log.error("Fetch failed, not retrying: %s: %s", type(error).__name__, error)
            return None
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if error.args[:1] == (429,):
                # Retrying within minutes would only extend the block.
                log.warning("Rate limited by Ariston NET, not retrying before the next slot")
                return None
            log.warning("Fetch failed: %s: %s", type(error).__name__, error)
            return False
        log.info("Fetch ok, saved %s", saved)
        return True

    async def collect_with_retries(slot: dt.datetime) -> bool:
        """Collect, then retry until the next slot. Return True if stopped."""
        result = await attempt()
        for delay in RETRY_DELAYS:
            if result is not False:
                return False
            retry_at = clock() + delay
            if retry_at >= slot:
                log.info("Next regular fetch comes before the retry, skipping retries")
                return False
            log.info("Retrying in %d min", delay.total_seconds() // 60)
            if await _sleep_until(retry_at, clock, sleep, stop):
                return True
            result = await attempt()
        return False

    try:
        try:
            last = await asyncio.to_thread(_last_success_time, cfg)
        except Exception as error:
            log.warning("Cannot read the fetch log: %s: %s", type(error).__name__, error)
            last = None
        if stop.is_set():
            return
        if last is None or clock() - last > RECENT:
            log.info("No recent successful fetch, fetching now")
            if await collect_with_retries(next_run(clock(), cfg.fetch_minute)):
                return
        previous: Optional[dt.datetime] = None
        while not stop.is_set():
            # Count from the previous slot too: a sleep that wakes a moment
            # early must not run the same slot twice.
            now = clock()
            slot = next_run(max(now, previous) if previous else now, cfg.fetch_minute)
            log.info("Next fetch at %s", slot.isoformat())
            if await _sleep_until(slot, clock, sleep, stop):
                return
            previous = slot
            if await collect_with_retries(next_run(slot, cfg.fetch_minute)):
                return
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("Scheduler crashed")
