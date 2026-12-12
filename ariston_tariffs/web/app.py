"""Web app: static single-page frontend plus a JSON API (aiohttp).

    python -m ariston_tariffs serve

Then open http://127.0.0.1:8080 (the port is in config.toml).

    /                                         the page (static/index.html)
    /static/...                               its scripts, styles and vendor files
    /api/days?from=&to=&group=day|week|month  JSON totals per day, week or month
    /api/blocks?day=2026-12-10                JSON blocks of one local day
    /api/status                               JSON health and fetch log
    /api/config                               JSON settings the page needs (no secrets)
    /healthz                                  JSON status for the Docker HEALTHCHECK
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
from pathlib import Path
from typing import AsyncIterator, Optional

from aiohttp import web

from .. import scheduler
from ..config import DEFAULT_PATH, Config, load
from . import api
from .api import COLLECTOR_KEY, CONFIG_KEY, STARTED_KEY

SCHEDULER_TASK_KEY: web.AppKey[asyncio.Task] = web.AppKey("scheduler_task")
STATIC_DIR = Path(__file__).parent / "static"


async def index(request: web.Request) -> web.FileResponse:
    return web.FileResponse(STATIC_DIR / "index.html")


@web.middleware
async def no_cache_static(request: web.Request, handler):
    """Make browsers revalidate the page and its files, so a deploy shows up at once."""
    try:
        response = await handler(request)
    except web.HTTPException as error:
        response = error
        _mark(request, response)
        raise
    _mark(request, response)
    return response


def _mark(request: web.Request, response: web.StreamResponse) -> None:
    if request.path == "/" or request.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"


async def _scheduler_ctx(app: web.Application) -> AsyncIterator[None]:
    task = asyncio.create_task(scheduler.run_scheduler(app[CONFIG_KEY]))
    app[SCHEDULER_TASK_KEY] = task
    yield
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


def create_app(cfg: Config, *, run_collector: bool = True) -> web.Application:
    app = web.Application(middlewares=[no_cache_static])
    app[CONFIG_KEY] = cfg
    app[COLLECTOR_KEY] = run_collector
    app[STARTED_KEY] = api._now()
    app.router.add_get("/", index)
    app.router.add_get("/api/days", api.api_days)
    app.router.add_get("/api/blocks", api.api_blocks)
    app.router.add_get("/api/status", api.api_status)
    app.router.add_get("/api/config", api.api_config)
    app.router.add_get("/healthz", api.healthz)
    app.router.add_static("/static", STATIC_DIR)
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
