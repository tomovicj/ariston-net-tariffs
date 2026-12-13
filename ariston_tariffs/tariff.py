"""Split 2-hour blocks into cheap / expensive tariff and into local days.

A block that crosses a tariff change (for example 21:00 to 23:00 when the
cheap tariff starts at 22:00) is split by time. We do not know when inside
the block the pump used the power, so this part is an estimate.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Iterable, Optional
from zoneinfo import ZoneInfo

SLICE = dt.timedelta(minutes=15)


def parse_hhmm(text: str) -> dt.time:
    hour, minute = text.strip().split(":")
    return dt.time(int(hour), int(minute))


@dataclass
class TariffConfig:
    timezone: str = "Europe/Belgrade"
    # Cheap tariff windows in local time. A window may cross midnight.
    cheap_windows: list[tuple[dt.time, dt.time]] = field(
        default_factory=lambda: [(dt.time(22, 0), dt.time(6, 0))]
    )
    price_cheap: Optional[float] = None
    price_expensive: Optional[float] = None

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def is_cheap(self, local: dt.datetime) -> bool:
        now = local.time()
        for start, end in self.cheap_windows:
            if start <= end:
                if start <= now < end:
                    return True
            elif now >= start or now < end:
                return True
        return False


@dataclass
class DayTotal:
    day: dt.date
    cheap: float = 0.0
    expensive: float = 0.0
    by_kind: dict[int, float] = field(default_factory=dict)
    estimated: float = 0.0  # kWh from blocks that crossed a tariff change
    blocks_seen: int = 0
    blocks_expected: int = 0

    @property
    def total(self) -> float:
        return self.cheap + self.expensive

    @property
    def complete(self) -> bool:
        return self.blocks_seen >= self.blocks_expected

    def costs(self, cfg: TariffConfig) -> Optional[tuple[float, float]]:
        """(cheap, expensive) cost, or None when prices are not set."""
        return tariff_costs(self.cheap, self.expensive, cfg)

    def cost(self, cfg: TariffConfig) -> Optional[float]:
        costs = self.costs(cfg)
        return None if costs is None else sum(costs)

    def as_dict(self, cfg: TariffConfig) -> dict:
        costs = self.costs(cfg)
        cost = None if costs is None else sum(costs)
        return {
            "day": self.day.isoformat(),
            "cheap_kwh": round(self.cheap, 3),
            "expensive_kwh": round(self.expensive, 3),
            "total_kwh": round(self.total, 3),
            "cheap_share": round(self.cheap / self.total, 3) if self.total else None,
            "estimated_kwh": round(self.estimated, 3),
            "by_kind_kwh": {str(k): round(v, 3) for k, v in sorted(self.by_kind.items())},
            "complete": self.complete,
            "blocks_seen": self.blocks_seen,
            "blocks_expected": self.blocks_expected,
            "cost": round(cost, 2) if cost is not None else None,
            "cost_cheap": round(costs[0], 2) if costs is not None else None,
            "cost_expensive": round(costs[1], 2) if costs is not None else None,
        }


def tariff_costs(cheap_kwh: float, expensive_kwh: float, cfg: TariffConfig) -> Optional[tuple[float, float]]:
    """Cost of cheap and expensive kWh, or None when prices are not set."""
    if cfg.price_cheap is None or cfg.price_expensive is None:
        return None
    return cheap_kwh * cfg.price_cheap, expensive_kwh * cfg.price_expensive


def split_block(
    start_utc: dt.datetime, hours: int, kwh: float, cfg: TariffConfig
) -> list[tuple[dt.date, bool, float]]:
    """Split one block into (local day, is_cheap, kWh) parts, by time."""
    zone = cfg.zone
    end = start_utc + dt.timedelta(hours=hours)
    slices = int((end - start_utc) / SLICE)
    share = kwh / slices
    parts: dict[tuple[dt.date, bool], float] = {}
    moment = start_utc
    while moment < end:
        local = moment.astimezone(zone)
        key = (local.date(), cfg.is_cheap(local))
        parts[key] = parts.get(key, 0.0) + share
        moment += SLICE
    return [(day, cheap, value) for (day, cheap), value in parts.items()]


def expected_blocks(day: dt.date, hours: int, phase: int, cfg: TariffConfig) -> set:
    """Block starts (UTC) that overlap a local day."""
    from .buckets import block_start

    zone = cfg.zone
    start = dt.datetime.combine(day, dt.time(0, 0), tzinfo=zone)
    end = dt.datetime.combine(day + dt.timedelta(days=1), dt.time(0, 0), tzinfo=zone)
    blocks = set()
    moment = block_start(start, hours, phase)
    while moment < end.astimezone(dt.timezone.utc):
        blocks.add(moment)
        moment += dt.timedelta(hours=hours)
    return blocks


def daily_totals(
    blocks: Iterable[tuple[int, dt.datetime, int, float]],
    cfg: TariffConfig,
    *,
    kinds: Iterable[int],
    phase: int = 0,
) -> list[DayTotal]:
    """Sum blocks (kind, start_utc, hours, kwh) per local day and tariff."""
    kinds = set(kinds)
    days: dict[dt.date, DayTotal] = {}
    seen: dict[dt.date, set] = {}
    hours_used = 2
    for kind, start, hours, kwh in blocks:
        if kind not in kinds or kwh is None:
            continue
        hours_used = hours
        parts = split_block(start, hours, kwh, cfg)
        mixed = len({cheap for _, cheap, _ in parts}) > 1
        for day, cheap, value in parts:
            total = days.setdefault(day, DayTotal(day))
            if cheap:
                total.cheap += value
            else:
                total.expensive += value
            total.by_kind[kind] = total.by_kind.get(kind, 0.0) + value
            if mixed:
                total.estimated += value
            seen.setdefault(day, set()).add(start)
    for day, total in days.items():
        total.blocks_expected = len(expected_blocks(day, hours_used, phase, cfg))
        total.blocks_seen = len(seen.get(day, set()))
    return [days[d] for d in sorted(days)]


GROUPS = ("day", "week", "month")


def _period(day: dt.date, group: str) -> tuple[str, dt.date, dt.date]:
    """Label and first/last calendar day of the week or month holding `day`."""
    if group == "week":
        year, week, _ = day.isocalendar()
        start = day - dt.timedelta(days=day.weekday())
        return f"{year}-W{week:02d}", start, start + dt.timedelta(days=6)
    start = day.replace(day=1)
    end = (start + dt.timedelta(days=31)).replace(day=1) - dt.timedelta(days=1)
    return f"{day.year}-{day.month:02d}", start, end


def _dates(first: dt.date, last: dt.date) -> list[dt.date]:
    return [first + dt.timedelta(days=i) for i in range((last - first).days + 1)]


def group_totals(
    totals: Iterable[DayTotal],
    group: str,
    cfg: TariffConfig,
    start: dt.date,
    end: dt.date,
    today: Optional[dt.date] = None,
    open_from: Optional[dt.date] = None,
) -> list[dict]:
    """Sum day totals per ISO week or calendar month of the range start..end.

    Every period that overlaps the range (up to today) is listed, also one without any data;
    its kWh and cost are then None. `start`/`end` are the part of the period inside the range,
    `period_start`/`period_end` the whole calendar period, and `partial` says they differ.
    `open_from` is the first day that is not over and fetched yet (default: today); days from
    it on are not judged. `missing_days` counts the days before it with no data at all, and
    `incomplete_days` those with some blocks missing. `finished_days`, `finished_kwh` and
    `finished_cost` are the days with data before it and their kWh and cost, for averages
    per day that a half-finished day does not pull down.
    """
    if group not in ("week", "month"):
        raise ValueError(f"group must be 'week' or 'month', not {group!r}")
    last = end if today is None else min(end, today)
    if open_from is None:
        open_from = today if today is not None else end + dt.timedelta(days=1)
    by_day = {t.day: t for t in totals if start <= t.day <= end}
    out = []
    day = start
    while day <= last:
        label, period_start, period_end = _period(day, group)
        lo, hi = max(period_start, start), min(period_end, end)
        days = [by_day[d] for d in _dates(lo, hi) if d in by_day]
        missing = sum(1 for d in _dates(lo, hi) if d < open_from and d not in by_day)
        out.append(_period_dict(label, lo, hi, period_start, period_end, days, missing, cfg, open_from))
        day = period_end + dt.timedelta(days=1)
    return out


def _period_dict(label, lo, hi, period_start, period_end, days, missing, cfg, open_from) -> dict:
    finished = [d for d in days if d.day < open_from]
    finished_costs = tariff_costs(sum(d.cheap for d in finished), sum(d.expensive for d in finished), cfg)
    out = {
        "period": label,
        "start": lo.isoformat(),
        "end": hi.isoformat(),
        "period_start": period_start.isoformat(),
        "period_end": period_end.isoformat(),
        "partial": (lo, hi) != (period_start, period_end),
        "days_with_data": len(days),
        "missing_days": missing,
        "incomplete_days": sum(1 for d in finished if not d.complete),
        "finished_days": len(finished),
        "finished_kwh": round(sum(d.total for d in finished), 3),
        "finished_cost": None if finished_costs is None else round(sum(finished_costs), 2),
    }
    if not days:
        return out | dict.fromkeys(
            ("cheap_kwh", "expensive_kwh", "total_kwh", "cheap_share", "estimated_kwh",
             "cost", "cost_cheap", "cost_expensive")
        ) | {"by_kind_kwh": {}}
    cheap = sum(d.cheap for d in days)
    expensive = sum(d.expensive for d in days)
    total = cheap + expensive
    by_kind: dict[int, float] = {}
    for d in days:
        for kind, value in d.by_kind.items():
            by_kind[kind] = by_kind.get(kind, 0.0) + value
    costs = tariff_costs(cheap, expensive, cfg)
    return out | {
        "cheap_kwh": round(cheap, 3),
        "expensive_kwh": round(expensive, 3),
        "total_kwh": round(total, 3),
        "cheap_share": round(cheap / total, 3) if total else None,
        "estimated_kwh": round(sum(d.estimated for d in days), 3),
        "by_kind_kwh": {str(k): round(v, 3) for k, v in sorted(by_kind.items())},
        "cost": round(sum(costs), 2) if costs is not None else None,
        "cost_cheap": round(costs[0], 2) if costs is not None else None,
        "cost_expensive": round(costs[1], 2) if costs is not None else None,
    }
