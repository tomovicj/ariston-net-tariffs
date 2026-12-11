"""Fetch consumption blocks from Ariston NET and save them in SQLite.

The web service runs this every hour at about 40 minutes past (the cloud moves
its list some minutes after a block ends). By hand:

    python -m ariston_tariffs.collector                       # fetch and save
    python -m ariston_tariffs.collector --probe               # only show what the cloud returns
    python -m ariston_tariffs.collector --from-json data.json # save a saved answer
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any, Optional

from . import db
from .buckets import date_blocks
from .config import DEFAULT_PATH, Config, load


class CollectorError(Exception):
    """The fetch failed in a way worth a clear message."""


class LoginError(CollectorError):
    """Ariston NET refused the credentials. Do not retry quickly."""


class NoDataError(CollectorError):
    """No devices, unsupported device, or no matching kinds."""


LAST_DAY = 1  # period `p` for "last day" in the cloud answer

KIND_NAMES = {
    1: "central heating, total energy",
    2: "hot water, total energy",
    3: "cooling, total energy",
    7: "central heating, gas",
    8: "hot water, heat pump electricity",
    9: "hot water, resistor electricity",
    10: "hot water, gas",
    20: "central heating, electricity",
    21: "hot water, electricity",
}


LOGIN_REFUSED_STATUS = (400, 401, 403)


def _login_refused(error: BaseException, connection_exception: type) -> bool:
    """True if a login ConnectionException means the credentials were refused.

    async_connect wraps every failure except 429 in a bare ConnectionException(),
    so the real error (a text message or an HTTP status) is in __cause__.
    """
    for err in (error, error.__cause__):
        if not isinstance(err, connection_exception) or not err.args:
            continue
        first = err.args[0]
        if isinstance(first, str) and "ogin" in first:
            return True
        if first in LOGIN_REFUSED_STATUS:
            return True
    return False


async def fetch_sequences(cfg: Config) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Log in, find the device and return (device info, consumption sequences).

    Raises LoginError / NoDataError / CollectorError; network errors from the
    library (ConnectionException, aiohttp errors, 429 ...) pass through as they
    are and count as transient. The library opens a short-lived HTTP session per
    request, so there is nothing to close afterwards.
    """
    try:
        from ariston import Ariston
        from ariston.ariston_api import ConnectionException
    except ImportError as error:
        raise CollectorError("Missing library: pip install ariston") from error

    if not cfg.username or not cfg.password:
        raise LoginError(
            "Set username and password in config.toml (or ARISTON_USERNAME / ARISTON_PASSWORD)."
        )

    client = Ariston()
    try:
        connected = await client.async_connect(cfg.username, cfg.password)
    except ConnectionException as error:
        if _login_refused(error, ConnectionException):
            raise LoginError(f"Ariston NET login failed: {error.__cause__ or error}") from error
        raise
    if not connected:
        raise LoginError("Ariston NET login failed (wrong username or password?).")
    devices = await client.async_discover()
    if not devices:
        raise NoDataError("Ariston NET returned no devices.")

    gateway = cfg.gateway or devices[0].get("gw")
    device = await client.async_hello(gateway, True)
    if device is None:
        raise NoDataError(f"Device {gateway} is not supported by the ariston library.")

    await device.async_get_features()
    await device.async_update_energy()
    info = {
        "gateway": gateway,
        "name": device.name,
        "system_type": getattr(device.system_type, "name", str(device.system_type)),
        "has_metering": device.has_metering,
        "all_devices": [
            {"gw": d.get("gw"), "name": d.get("name"), "sys": d.get("sys")} for d in devices
        ],
    }
    return info, list(device.consumptions_sequences or [])


def store(
    conn,
    sequences: list[dict[str, Any]],
    now: dt.datetime,
    cfg: Config,
) -> dict[int, int]:
    """Date the blocks of each wanted kind and save them. Returns saved counts."""
    db.save_raw(conn, now, sequences)
    saved: dict[int, int] = {}
    for seq in sequences:
        kind, period, values = seq.get("k"), seq.get("p"), seq.get("v")
        if period != LAST_DAY or kind not in cfg.kinds or not values:
            continue
        if all(v is None for v in values):
            continue
        latest, dated = date_blocks(
            values,
            now,
            hours=cfg.block_hours,
            phase=cfg.block_phase,
            snapshot=db.get_snapshot(conn, kind),
        )
        saved[kind] = db.upsert_blocks(conn, kind, cfg.block_hours, dated, now)
        db.set_snapshot(conn, kind, latest, values)
    conn.commit()
    return saved


async def collect_once(cfg: Config, now: Optional[dt.datetime] = None) -> dict[int, int]:
    """Fetch from the cloud, save, and log the attempt. Re-raises on failure."""
    started = now or dt.datetime.now(dt.timezone.utc)
    try:
        _, sequences = await fetch_sequences(cfg)
        saved = await asyncio.to_thread(_save, cfg, sequences, started)
    except Exception as error:
        await asyncio.to_thread(
            _log, cfg, started, False, f"{type(error).__name__}: {error}", None
        )
        raise
    await asyncio.to_thread(_log, cfg, started, True, None, saved)
    return saved


def _save(cfg: Config, sequences: list[dict[str, Any]], now: dt.datetime) -> dict[int, int]:
    conn = db.connect(cfg.database)
    try:
        saved = store(conn, sequences, now, cfg)
    finally:
        conn.close()
    if not saved:
        raise NoDataError(f"No sequence found for kinds {cfg.kinds}.")
    return saved


def _log(
    cfg: Config,
    started: dt.datetime,
    ok: bool,
    error: Optional[str],
    saved: Optional[dict[int, int]],
) -> None:
    conn = db.connect(cfg.database)
    try:
        db.log_fetch(conn, started, dt.datetime.now(dt.timezone.utc), ok, error, saved)
    finally:
        conn.close()


def print_probe(info: dict[str, Any], sequences: list[dict[str, Any]]) -> None:
    print("Device:", json.dumps(info, ensure_ascii=False, indent=2))
    print()
    print("Consumption sequences (k = kind, p = period, 1 = last day):")
    for seq in sequences:
        values = seq.get("v") or []
        name = KIND_NAMES.get(seq.get("k"), "?")
        print(
            f"  k={seq.get('k'):>3} ({name}), p={seq.get('p')}, "
            f"{len(values)} values, last: {values[-4:]}"
        )
    print()
    print("The kinds used for the totals are set in config.toml ([blocks] kinds).")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_PATH)
    parser.add_argument("--probe", action="store_true", help="only show the cloud answer, save nothing")
    parser.add_argument("--from-json", type=Path, help="save sequences from a JSON file instead of the cloud")
    parser.add_argument("--now", help="fetch time for --from-json, ISO format")
    args = parser.parse_args(argv)

    try:
        return _run(args)
    except CollectorError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


def _run(args: argparse.Namespace) -> int:
    cfg = load(args.config)
    now = dt.datetime.now(dt.timezone.utc)

    if args.probe:
        info, sequences = asyncio.run(fetch_sequences(cfg))
        print_probe(info, sequences)
        return 0

    if args.from_json:
        sequences = json.loads(args.from_json.read_text())
        if args.now:
            now = dt.datetime.fromisoformat(args.now)
        conn = db.connect(cfg.database)
        try:
            saved = store(conn, sequences, now, cfg)
        finally:
            conn.close()
        if not saved:
            print("No sequence found for kinds", cfg.kinds, "- run --probe and check the kinds.")
    else:
        saved = asyncio.run(collect_once(cfg, now))
    for kind, count in saved.items():
        print(f"k={kind} ({KIND_NAMES.get(kind, '?')}): saved {count} blocks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
