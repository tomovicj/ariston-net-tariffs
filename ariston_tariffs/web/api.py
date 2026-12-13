"""JSON API handlers and request parameter parsing."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
from typing import Optional

from aiohttp import web

from .. import db
from ..config import Config
from ..tariff import GROUPS, group_totals
from . import queries

CONFIG_KEY = web.AppKey("config", Config)
STARTED_KEY = web.AppKey("started", dt.datetime)
COLLECTOR_KEY = web.AppKey("run_collector", bool)

DEFAULT_DAYS = 30
MAX_DAYS = 366
STATUS_FETCHES = 50
STALE_AFTER = dt.timedelta(hours=3)
STARTING_GRACE = dt.timedelta(minutes=15)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _json(data, status: int = 200) -> web.Response:
    return web.json_response(
        data, status=status, dumps=lambda obj: json.dumps(obj, ensure_ascii=False, indent=2)
    )


def health(
    cfg: Config, run_collector: bool, started: dt.datetime, now: dt.datetime
) -> tuple[int, dict]:
    last_success, last = queries.fetch_state(cfg)
    body = {
        "status": "ok",
        "last_success": last_success.finished_at.isoformat() if last_success else None,
        "last_error": last.error if last is not None and not last.ok else None,
    }
    if not run_collector:
        return 200, body
    if last_success is not None and now - last_success.finished_at < STALE_AFTER:
        return 200, body
    if now - started < STARTING_GRACE:
        body["status"] = "starting"
        return 200, body
    body["status"] = "stale"
    return 503, body


def _bad_request(message: str) -> web.HTTPBadRequest:
    return web.HTTPBadRequest(text=f"Bad request: {message}", content_type="text/plain")


def _parse_date(value: str, name: str) -> dt.date:
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise _bad_request(f"{name} must be a date like 2026-12-31") from None


def _today(cfg: Config) -> dt.date:
    return dt.datetime.now(cfg.tariff.zone).date()


def _fetch_dict(record: Optional[db.FetchRecord]) -> Optional[dict]:
    if record is None:
        return None
    return {
        "started_at": record.started_at.isoformat(),
        "finished_at": record.finished_at.isoformat(),
        "duration_s": round((record.finished_at - record.started_at).total_seconds(), 1),
        "ok": record.ok,
        "error": record.error,
        "saved": {str(k): v for k, v in sorted(record.saved.items())},
    }


async def api_days(request: web.Request) -> web.Response:
    cfg = request.app[CONFIG_KEY]
    today = _today(cfg)
    start = (
        _parse_date(request.query["from"], "from")
        if "from" in request.query
        else today - dt.timedelta(days=DEFAULT_DAYS - 1)
    )
    end = _parse_date(request.query["to"], "to") if "to" in request.query else today
    group = request.query.get("group", "day")
    if group not in GROUPS:
        raise _bad_request(f"group must be one of {', '.join(GROUPS)}")
    if end < start:
        raise _bad_request("'to' is before 'from'")
    if (end - start).days >= MAX_DAYS:
        raise _bad_request(f"range is longer than {MAX_DAYS} days")
    if group == "day":
        totals = await asyncio.to_thread(queries.totals, cfg, start, end)
        return _json([t.as_dict(cfg.tariff) for t in totals])

    def work():
        return queries.totals(cfg, start, end), queries.open_from(cfg, today, queries.data_cutoff(cfg))

    totals, open_from = await asyncio.to_thread(work)
    return _json(group_totals(totals, group, cfg.tariff, start, end, today, open_from))


async def api_blocks(request: web.Request) -> web.Response:
    cfg = request.app[CONFIG_KEY]
    if "day" not in request.query:
        raise _bad_request("day is required, like 2026-12-31")
    day = _parse_date(request.query["day"], "day")
    return _json(await asyncio.to_thread(queries.day_blocks, cfg, day))


async def api_status(request: web.Request) -> web.Response:
    app = request.app
    cfg = app[CONFIG_KEY]

    def work():
        _, body = health(cfg, app[COLLECTOR_KEY], app[STARTED_KEY], _now())
        return body, queries.fetch_state(cfg), queries.recent_fetches(cfg, STATUS_FETCHES)

    body, (last_success, last), fetches = await asyncio.to_thread(work)
    return _json(
        {
            "health": body,
            "last_success": _fetch_dict(last_success),
            "last_fetch": _fetch_dict(last),
            "fetches": [_fetch_dict(f) for f in fetches],
        }
    )


async def api_config(request: web.Request) -> web.Response:
    cfg = request.app[CONFIG_KEY]
    tariff = cfg.tariff
    today = _today(cfg)
    cutoff = await asyncio.to_thread(queries.data_cutoff, cfg)
    return _json(
        {
            "timezone": tariff.timezone,
            "cheap_windows": [[f"{a:%H:%M}", f"{b:%H:%M}"] for a, b in tariff.cheap_windows],
            "has_price": tariff.price_cheap is not None and tariff.price_expensive is not None,
            "price_cheap": tariff.price_cheap,
            "price_expensive": tariff.price_expensive,
            "kinds": list(cfg.kinds),
            "block_hours": cfg.block_hours,
            "fetch_minute": cfg.fetch_minute,
            "max_days": MAX_DAYS,
            "today": today.isoformat(),
            # Days from this one on are not over and fetched yet, so not judged as incomplete.
            "open_from": queries.open_from(cfg, today, cutoff).isoformat(),
        }
    )


async def healthz(request: web.Request) -> web.Response:
    app = request.app
    try:
        status, body = await asyncio.to_thread(
            health, app[CONFIG_KEY], app[COLLECTOR_KEY], app[STARTED_KEY], _now()
        )
    except Exception as error:  # DB unreadable
        status, body = 503, {"status": "error", "last_success": None, "last_error": str(error)}
    return web.json_response(body, status=status)
