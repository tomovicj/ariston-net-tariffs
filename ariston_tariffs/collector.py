"""Fetch consumption blocks from Ariston NET and save them in SQLite.

Run it once per hour, at about 40 minutes past the hour (the cloud moves its
list some minutes after a block ends):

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


async def fetch_sequences(cfg: Config) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Log in, find the device and return (device info, consumption sequences)."""
    try:
        from ariston import Ariston
    except ImportError:
        sys.exit("Missing library: pip install ariston")

    if not cfg.username or not cfg.password:
        sys.exit("Set username and password in config.toml (or ARISTON_USERNAME / ARISTON_PASSWORD).")

    client = Ariston()
    if not await client.async_connect(cfg.username, cfg.password):
        sys.exit("Ariston NET login failed.")
    devices = await client.async_discover()
    if not devices:
        sys.exit("Ariston NET returned no devices.")

    gateway = cfg.gateway or devices[0].get("gw")
    device = await client.async_hello(gateway, True)
    if device is None:
        sys.exit(f"Device {gateway} is not supported by the ariston library.")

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


def main(argv: Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_PATH)
    parser.add_argument("--probe", action="store_true", help="only show the cloud answer, save nothing")
    parser.add_argument("--from-json", type=Path, help="save sequences from a JSON file instead of the cloud")
    parser.add_argument("--now", help="fetch time for --from-json, ISO format")
    args = parser.parse_args(argv)

    cfg = load(args.config)
    now = dt.datetime.now(dt.timezone.utc)

    if args.from_json:
        sequences = json.loads(args.from_json.read_text())
        if args.now:
            now = dt.datetime.fromisoformat(args.now)
    else:
        info, sequences = asyncio.run(fetch_sequences(cfg))
        if args.probe:
            print_probe(info, sequences)
            return

    conn = db.connect(cfg.database)
    saved = store(conn, sequences, now, cfg)
    if not saved:
        print("No sequence found for kinds", cfg.kinds, "- run --probe and check the kinds.")
    else:
        for kind, count in saved.items():
            print(f"k={kind} ({KIND_NAMES.get(kind, '?')}): saved {count} blocks")


if __name__ == "__main__":
    main()
