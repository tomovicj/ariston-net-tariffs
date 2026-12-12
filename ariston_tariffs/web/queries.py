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


def recent_fetches(cfg: Config, limit: int = 50) -> list[db.FetchRecord]:
    conn = db.connect(cfg.database)
    try:
        return db.recent_fetches(conn, limit)
    finally:
        conn.close()


def day_blocks(cfg: Config, day: dt.date) -> dict:
    """Every expected block that overlaps a local day, with its kWh and tariff split."""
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
        item = {
            "start_utc": block_start.isoformat(),
            "start_local": block_start.astimezone(zone).isoformat(),
            "end_local": block_end.astimezone(zone).isoformat(),
            "hours": hours,
            "by_kind_kwh": {str(k): round(v, 3) for k, v in sorted(by_kind.items())},
            "total_kwh": None,
            "cheap_kwh": None,
            "expensive_kwh": None,
            "cost": None,
            "estimated": False,
            "missing": not by_kind,
        }
        if by_kind:
            total = sum(by_kind.values())
            parts = split_block(block_start, hours, total, tariff)
            cheap_kwh = sum(v for d, cheap, v in parts if d == day and cheap)
            expensive_kwh = sum(v for d, cheap, v in parts if d == day and not cheap)
            costs = tariff_costs(cheap_kwh, expensive_kwh, tariff)
            item["total_kwh"] = round(total, 3)
            item["cheap_kwh"] = round(cheap_kwh, 3)
            item["expensive_kwh"] = round(expensive_kwh, 3)
            item["cost"] = round(sum(costs), 2) if costs is not None else None
            item["estimated"] = len({cheap for _, cheap, _ in parts}) > 1
        blocks.append(item)

    day_total = next((t for t in daily_totals(loaded, tariff, kinds=kinds, phase=cfg.block_phase) if t.day == day), None)
    return {
        "day": day.isoformat(),
        "blocks": blocks,
        "totals": day_total.as_dict(tariff) if day_total else None,
    }
