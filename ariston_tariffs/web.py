"""Small web page and JSON API for daily consumption by tariff (aiohttp).

    python -m ariston_tariffs serve

Then open http://127.0.0.1:8080 (the port is in config.toml).

    /                                         table of the last 30 days (?days=60 for more)
    /api/days?from=2026-12-01&to=2026-12-31   JSON per day
    /healthz                                  JSON status for the Docker HEALTHCHECK
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import html
import json
from pathlib import Path
from typing import AsyncIterator, Optional

from aiohttp import web

from . import db, scheduler
from .config import DEFAULT_PATH, Config, load
from .tariff import DayTotal, daily_totals

CONFIG_KEY = web.AppKey("config", Config)
STARTED_KEY = web.AppKey("started", dt.datetime)
COLLECTOR_KEY = web.AppKey("run_collector", bool)
SCHEDULER_TASK_KEY: web.AppKey[asyncio.Task] = web.AppKey("scheduler_task")

DEFAULT_DAYS = 30
MAX_DAYS = 366
STALE_AFTER = dt.timedelta(hours=3)
STARTING_GRACE = dt.timedelta(minutes=15)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _fetch_state(cfg: Config) -> tuple[Optional[db.FetchRecord], Optional[db.FetchRecord]]:
    conn = db.connect(cfg.database)
    try:
        return db.last_success(conn), db.last_fetch(conn)
    finally:
        conn.close()


def _totals(cfg: Config, start_day: dt.date, end_day: dt.date) -> list[DayTotal]:
    zone = cfg.tariff.zone
    start = dt.datetime.combine(start_day, dt.time(0), tzinfo=zone) - dt.timedelta(hours=cfg.block_hours)
    end = dt.datetime.combine(end_day + dt.timedelta(days=1), dt.time(0), tzinfo=zone)
    conn = db.connect(cfg.database)
    try:
        blocks = db.load_blocks(conn, start, end)
    finally:
        conn.close()
    totals = daily_totals(blocks, cfg.tariff, kinds=cfg.kinds, phase=cfg.block_phase)
    return [t for t in totals if start_day <= t.day <= end_day]


def _num(value) -> str:
    return "" if value is None else f"{value:.2f}"


def _ago(moment: dt.datetime, now: dt.datetime) -> str:
    minutes = max(0, int((now - moment).total_seconds() // 60))
    if minutes < 60:
        return f"{minutes} min ago"
    hours, rest = divmod(minutes, 60)
    if hours < 48:
        return f"{hours} h {rest} min ago"
    return f"{hours // 24} days ago"


def render_status(
    cfg: Config,
    last_success: Optional[db.FetchRecord],
    last: Optional[db.FetchRecord],
    now: dt.datetime,
) -> str:
    if last_success is None:
        text = "Last successful fetch: never."
    else:
        when = last_success.finished_at.astimezone(cfg.tariff.zone)
        text = f"Last successful fetch: {when:%a %d.%m. %H:%M} ({_ago(last_success.finished_at, now)})."
    out = f"<p><small>{html.escape(text)}</small></p>"
    if last is not None and not last.ok:
        when = last.finished_at.astimezone(cfg.tariff.zone)
        warning = f"Last fetch failed at {when:%a %d.%m. %H:%M}: {last.error or 'unknown error'}"
        out += f"<p class=warn><b>Warning:</b> {html.escape(warning)}</p>"
    return out


def render_page(
    cfg: Config,
    totals: list[DayTotal],
    last_success: Optional[db.FetchRecord] = None,
    last: Optional[db.FetchRecord] = None,
    now: Optional[dt.datetime] = None,
) -> str:
    tariff = cfg.tariff
    has_price = tariff.price_cheap is not None and tariff.price_expensive is not None
    biggest = max((t.total for t in totals), default=0) or 1
    rows = []
    for t in reversed(totals):
        cheap_w = 100 * t.cheap / biggest
        exp_w = 100 * t.expensive / biggest
        note = "" if t.complete else f" (incomplete: {t.blocks_seen}/{t.blocks_expected} blocks)"
        rows.append(
            f"<tr><td>{t.day:%a %d.%m.}{html.escape(note)}</td>"
            f"<td class=n>{t.cheap:.2f}</td><td class=n>{t.expensive:.2f}</td>"
            f"<td class=n><b>{t.total:.2f}</b></td>"
            f"<td class=n>{(100 * t.cheap / t.total if t.total else 0):.0f}%</td>"
            + (f"<td class=n>{_num(t.cost(tariff))}</td>" if has_price else "")
            + f"<td class=bar><span class=c style='width:{cheap_w:.1f}%'></span>"
            f"<span class=e style='width:{exp_w:.1f}%'></span></td></tr>"
        )
    cheap_sum = sum(t.cheap for t in totals)
    exp_sum = sum(t.expensive for t in totals)
    est_sum = sum(t.estimated for t in totals)
    windows = ", ".join(f"{a:%H:%M} to {b:%H:%M}" for a, b in tariff.cheap_windows)
    price_head = "<th>Cost</th>" if has_price else ""
    price_total = (
        f"<td class=n>{cheap_sum * tariff.price_cheap + exp_sum * tariff.price_expensive:.2f}</td>"
        if has_price
        else ""
    )
    status = render_status(cfg, last_success, last, now or _now())
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Heat pump consumption by tariff</title>
<style>
body {{ font-family: system-ui, sans-serif; margin: 1rem; max-width: 900px; }}
table {{ border-collapse: collapse; width: 100%; }}
th, td {{ padding: .3rem .5rem; border-bottom: 1px solid #ddd; text-align: left; }}
td.n {{ text-align: right; font-variant-numeric: tabular-nums; }}
td.bar {{ width: 30%; }}
td.bar span {{ display: inline-block; height: .8rem; }}
.c {{ background: #2e9e5b; }} .e {{ background: #d9534f; }}
small {{ color: #666; }}
.warn {{ background: #fff3cd; border: 1px solid #e0c36a; padding: .5rem; }}
</style></head><body>
<h1>Heat pump consumption by tariff</h1>
{status}
<p><small>Cheap tariff: {html.escape(windows)}. Data from Ariston NET, in {cfg.block_hours}-hour blocks.
Blocks that cross a tariff change are split by time (estimated: {est_sum:.2f} kWh in this period).</small></p>
<table>
<tr><th>Day</th><th>Cheap kWh</th><th>Expensive kWh</th><th>Total</th><th>Cheap %</th>{price_head}<th></th></tr>
{''.join(rows)}
<tr><td><b>Sum</b></td><td class=n>{cheap_sum:.2f}</td><td class=n>{exp_sum:.2f}</td>
<td class=n><b>{cheap_sum + exp_sum:.2f}</b></td><td></td>{price_total}<td></td></tr>
</table>
<p><small>JSON: <a href="/api/days">/api/days</a></small></p>
</body></html>"""


def health(
    cfg: Config, run_collector: bool, started: dt.datetime, now: dt.datetime
) -> tuple[int, dict]:
    last_success, last = _fetch_state(cfg)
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


async def index(request: web.Request) -> web.Response:
    cfg = request.app[CONFIG_KEY]
    raw = request.query.get("days", str(DEFAULT_DAYS))
    try:
        days = min(MAX_DAYS, max(1, int(raw)))
    except ValueError:
        raise _bad_request("days must be a number") from None
    today = dt.datetime.now(cfg.tariff.zone).date()

    def work():
        totals = _totals(cfg, today - dt.timedelta(days=days - 1), today)
        return totals, *_fetch_state(cfg)

    totals, last_success, last = await asyncio.to_thread(work)
    page = render_page(cfg, totals, last_success, last)
    return web.Response(text=page, content_type="text/html")


async def api_days(request: web.Request) -> web.Response:
    cfg = request.app[CONFIG_KEY]
    today = dt.datetime.now(cfg.tariff.zone).date()
    start = (
        _parse_date(request.query["from"], "from")
        if "from" in request.query
        else today - dt.timedelta(days=DEFAULT_DAYS - 1)
    )
    end = _parse_date(request.query["to"], "to") if "to" in request.query else today
    if end < start:
        raise _bad_request("'to' is before 'from'")
    if (end - start).days >= MAX_DAYS:
        raise _bad_request(f"range is longer than {MAX_DAYS} days")
    totals = await asyncio.to_thread(_totals, cfg, start, end)
    return web.json_response(
        [t.as_dict(cfg.tariff) for t in totals],
        dumps=lambda obj: json.dumps(obj, ensure_ascii=False, indent=2),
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


async def _scheduler_ctx(app: web.Application) -> AsyncIterator[None]:
    task = asyncio.create_task(scheduler.run_scheduler(app[CONFIG_KEY]))
    app[SCHEDULER_TASK_KEY] = task
    yield
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


def create_app(cfg: Config, *, run_collector: bool = True) -> web.Application:
    app = web.Application()
    app[CONFIG_KEY] = cfg
    app[COLLECTOR_KEY] = run_collector
    app[STARTED_KEY] = _now()
    app.router.add_get("/", index)
    app.router.add_get("/api/days", api_days)
    app.router.add_get("/healthz", healthz)
    if run_collector:
        app.cleanup_ctx.append(_scheduler_ctx)
    return app


def serve(cfg: Config, *, run_collector: bool = True) -> None:
    import logging

    web.run_app(
        create_app(cfg, run_collector=run_collector),
        host=cfg.web_host,
        port=cfg.web_port,
        print=lambda text: logging.getLogger("ariston_tariffs.web").info(text),
    )


def main(argv: Optional[list[str]] = None) -> None:
    import argparse
    import logging

    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=DEFAULT_PATH)
    parser.add_argument("--no-collector", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    serve(load(args.config), run_collector=not args.no_collector)


if __name__ == "__main__":
    main()
