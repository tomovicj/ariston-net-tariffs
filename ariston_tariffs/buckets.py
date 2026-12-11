"""Dating the consumption blocks that the Ariston NET cloud returns.

The cloud endpoint `consSequencesApi8` returns, for each consumption type `k`
and period `p`, a list `v` of values. For `p == 1` ("last day") on GALEVO
systems (boilers and heat pumps), the electricity values come in 2-hour
blocks, and the list has no timestamps. The last value is the last *finished*
block.

From the community Home Assistant integration (fustom, issues #552/#553):
  - GALEVO blocks start on even UTC hours (00:00, 02:00, ... UTC).
  - The cloud moves the list forward some minutes after a block ends
    (about 20 minutes was seen), not exactly on the hour.

So the clock alone can date the list wrong if we poll right after a block
ends but before the cloud has moved. To fix that we remember the last list
we saw ("snapshot") and its date. If the new list is the old list moved by
n blocks, the new date is the old date + n blocks.
"""

from __future__ import annotations

import datetime as dt
from typing import Iterable, Optional, Sequence

UTC = dt.timezone.utc

# Shortest overlap we trust when we compare an old and a new list.
MIN_OVERLAP = 6
# How many blocks forward we look for when we compare lists.
MAX_SHIFT = 6


def to_float(value) -> Optional[float]:
    """Cloud values can be numbers, strings or null."""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def block_start(moment: dt.datetime, hours: int = 2, phase: int = 0) -> dt.datetime:
    """UTC start of the block that holds `moment`."""
    hour = moment.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    return hour - dt.timedelta(hours=(hour.hour - phase) % hours)


def clock_latest_start(now: dt.datetime, hours: int = 2, phase: int = 0) -> dt.datetime:
    """Start of the newest finished block, judged only by the clock."""
    return block_start(now, hours, phase) - dt.timedelta(hours=hours)


def _same(a: Sequence[Optional[float]], b: Sequence[Optional[float]]) -> bool:
    return len(a) == len(b) and all(
        x is None or y is None or abs(x - y) < 1e-9 for x, y in zip(a, b)
    )


def _informative(values: Iterable[Optional[float]]) -> bool:
    """A part that is all the same number (e.g. all zeros) can match any shift."""
    known = {round(v, 6) for v in values if v is not None}
    return len(known) >= 2


def shift_from_snapshot(
    new: Sequence[Optional[float]], old: Sequence[Optional[float]]
) -> Optional[int]:
    """How many blocks `new` moved forward compared with `old`, or None.

    The last value of `old` is left out of the compare, because the cloud can
    still change the newest block on the next fetch.
    """
    if len(new) != len(old) or not new:
        return None
    size = len(new)
    for shift in range(0, MAX_SHIFT + 1):
        overlap = size - shift - 1
        if overlap < MIN_OVERLAP:
            break
        old_part = old[shift : size - 1]
        new_part = new[0:overlap]
        if _same(new_part, old_part) and _informative(new_part):
            return shift
    return None


def date_blocks(
    values: Sequence,
    now: dt.datetime,
    *,
    hours: int = 2,
    phase: int = 0,
    snapshot: Optional[tuple[dt.datetime, Sequence]] = None,
) -> tuple[dt.datetime, list[tuple[dt.datetime, Optional[float]]]]:
    """Give each value its UTC block start.

    Returns (latest_start, [(start, kwh), ...]). Use `latest_start` and the
    values as the next snapshot.
    """
    clean = [to_float(v) for v in values]
    step = dt.timedelta(hours=hours)
    latest = clock_latest_start(now, hours, phase)

    if snapshot is not None:
        old_latest, old_values = snapshot
        old_clean = [to_float(v) for v in old_values]
        shift = shift_from_snapshot(clean, old_clean)
        if shift is not None:
            guess = old_latest + shift * step
            # The list can never be newer than the clock allows.
            if guess <= latest:
                latest = guess

    last = len(clean) - 1
    dated = [(latest - (last - i) * step, value) for i, value in enumerate(clean)]
    return latest, dated
