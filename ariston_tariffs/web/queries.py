"""Blocking database work for the web handlers (call through asyncio.to_thread)."""

from __future__ import annotations

import datetime as dt
from typing import Optional

from .. import db
from ..config import Config
from ..tariff import DayTotal, daily_totals, expected_blocks, split_block, tariff_costs


def _window(cfg: Config, start_day: dt.date, end_day: dt.date) -> tuple[dt.datetime, dt.datetime]:
    """Local-day range as UTC-comparable bounds, widened by one block at the start."""
    zone = cfg.tariff.zone
    start = dt.datetime.combine(start_day, dt.time(0), tzinfo=zone) - dt.timedelta(hours=cfg.block_hours)
    end = dt.datetime.combine(end_day + dt.timedelta(days=1), dt.time(0), tzinfo=zone)
    return start, end


def totals(cfg: Config, start_day: dt.date, end_day: dt.date) -> list[DayTotal]:
    start, end = _window(cfg, start_day, end_day)
    conn = db.connect(cfg.database)
    try:
        blocks = db.load_blocks(conn, start, end)
    finally:
        conn.close()
    found = daily_totals(blocks, cfg.tariff, kinds=cfg.kinds, phase=cfg.block_phase)
    return [t for t in found if start_day <= t.day <= end_day]


def fetch_state(cfg: Config) -> tuple[Optional[db.FetchRecord], Optional[db.FetchRecord]]:
    conn = db.connect(cfg.database)
    try:
        return db.last_success(conn), db.last_fetch(conn)
    finally:
        conn.close()


def data_cutoff(cfg: Config) -> Optional[dt.datetime]:
    """When the last successful fetch finished: blocks that ended before it are in, if they exist."""
    success, _ = fetch_state(cfg)
    return success.finished_at if success else None


def _last_block_end(cfg: Config, day: dt.date) -> dt.datetime:
    starts = expected_blocks(day, cfg.block_hours, cfg.block_phase, cfg.tariff)
    return max(starts) + dt.timedelta(hours=cfg.block_hours)


def open_from(cfg: Config, today: dt.date, cutoff: Optional[dt.datetime]) -> dt.date:
    """First day whose blocks are not all over and fetched yet; the days before it can be judged.

    Without any successful fetch on record this is today. The last block of a day can end after
    midnight (23:00 to 01:00 in winter), so yesterday stays open until a fetch after that.
    """
    if cutoff is None:
        return today
    day = min(today, cutoff.astimezone(cfg.tariff.zone).date())
    while _last_block_end(cfg, day - dt.timedelta(days=1)) > cutoff:
        day -= dt.timedelta(days=1)
    return day


def recent_fetches(cfg: Config, limit: int = 50) -> list[db.FetchRecord]:
    conn = db.connect(cfg.database)
    try:
        return db.recent_fetches(conn, limit)
    finally:
        conn.close()


def day_blocks(
    cfg: Config, day: dt.date, now: Optional[dt.datetime] = None, cutoff: Optional[dt.datetime] = None
) -> dict:
    """Every expected block that overlaps a local day, with its kWh and tariff split.

    A block without data is `missing` only if it ended before the last successful fetch
    (`cutoff`); until then it is `pending`, and `ended` says whether it is over (waiting for
    the next fetch) or not (still running or later today). Without any successful fetch on
    record, the cutoff is now.
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    if cutoff is None:
        cutoff = data_cutoff(cfg) or now
    tariff = cfg.tariff
    zone = tariff.zone
    hours = cfg.block_hours
    start, end = _window(cfg, day, day)
    conn = db.connect(cfg.database)
    try:
        loaded = db.load_blocks(conn, start, end)
    finally:
        conn.close()
    kinds = sorted(set(cfg.kinds))
    values: dict[dt.datetime, dict[int, float]] = {}
    for kind, block_start, _, kwh in loaded:
        if kind in kinds and kwh is not None:
            values.setdefault(block_start, {})[kind] = kwh

    blocks = []
    for block_start in sorted(expected_blocks(day, hours, cfg.block_phase, tariff)):
        by_kind = values.get(block_start, {})
        block_end = block_start + dt.timedelta(hours=hours)
        # Share of the block's time that falls on this day, split by tariff. A block that crosses
        # midnight (23:00 to 01:00 in winter) counts only its part on this day, like the day totals.
        shares = split_block(block_start, hours, 1.0, tariff)
        cheap_share = sum(v for d, cheap, v in shares if d == day and cheap)
        expensive_share = sum(v for d, cheap, v in shares if d == day and not cheap)
        in_day = cheap_share + expensive_share
        item = {
            "start_utc": block_start.isoformat(),
            "start_local": block_start.astimezone(zone).isoformat(),
            "end_local": block_end.astimezone(zone).isoformat(),
            "hours": hours,
            "in_day_share": round(in_day, 3),
            "by_kind_kwh": {str(k): round(v * in_day, 3) for k, v in sorted(by_kind.items())},
            "total_kwh": None,
            "block_kwh": None,
            "cheap_kwh": None,
            "expensive_kwh": None,
            "cost": None,
            "estimated": False,
            "missing": not by_kind and block_end <= cutoff,
            "pending": not by_kind and block_end > cutoff,
            "ended": block_end <= now,
        }
        if by_kind:
            block_kwh = sum(by_kind.values())
            cheap_kwh, expensive_kwh = block_kwh * cheap_share, block_kwh * expensive_share
            costs = tariff_costs(cheap_kwh, expensive_kwh, tariff)
            item["total_kwh"] = round(cheap_kwh + expensive_kwh, 3)
            item["block_kwh"] = round(block_kwh, 3)
            item["cheap_kwh"] = round(cheap_kwh, 3)
            item["expensive_kwh"] = round(expensive_kwh, 3)
            item["cost"] = round(sum(costs), 2) if costs is not None else None
            item["estimated"] = len({cheap for _, cheap, _ in shares}) > 1
        blocks.append(item)

    day_total = next((t for t in daily_totals(loaded, tariff, kinds=kinds, phase=cfg.block_phase) if t.day == day), None)
    return {
        "day": day.isoformat(),
        "blocks": blocks,
        "totals": day_total.as_dict(tariff) if day_total else None,
    }
