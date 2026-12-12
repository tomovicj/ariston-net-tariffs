"""SQLite storage for blocks, snapshots and raw cloud answers."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from dataclasses import dataclass, field
from typing import Iterable, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS blocks (
    kind INTEGER NOT NULL,
    start_utc TEXT NOT NULL,
    hours INTEGER NOT NULL,
    kwh REAL NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (kind, start_utc)
);
CREATE TABLE IF NOT EXISTS snapshots (
    kind INTEGER PRIMARY KEY,
    latest_start TEXT NOT NULL,
    values_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS raw_fetches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fetched_at TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fetch_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    ok INTEGER NOT NULL,
    error TEXT,
    saved_json TEXT
);
"""


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA busy_timeout=5000")
    if path != ":memory:":
        conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    return conn


def _iso(moment: dt.datetime) -> str:
    return moment.astimezone(dt.timezone.utc).isoformat()


def save_raw(conn: sqlite3.Connection, fetched_at: dt.datetime, payload) -> None:
    conn.execute(
        "INSERT INTO raw_fetches (fetched_at, payload) VALUES (?, ?)",
        (_iso(fetched_at), json.dumps(payload)),
    )


def get_snapshot(conn, kind: int) -> Optional[tuple[dt.datetime, list]]:
    row = conn.execute(
        "SELECT latest_start, values_json FROM snapshots WHERE kind = ?", (kind,)
    ).fetchone()
    if row is None:
        return None
    return dt.datetime.fromisoformat(row[0]), json.loads(row[1])


def set_snapshot(conn, kind: int, latest: dt.datetime, values: list) -> None:
    conn.execute(
        "INSERT INTO snapshots (kind, latest_start, values_json) VALUES (?, ?, ?) "
        "ON CONFLICT(kind) DO UPDATE SET latest_start = excluded.latest_start, "
        "values_json = excluded.values_json",
        (kind, _iso(latest), json.dumps(values)),
    )


def upsert_blocks(
    conn,
    kind: int,
    hours: int,
    dated: Iterable[tuple[dt.datetime, Optional[float]]],
    fetched_at: dt.datetime,
) -> int:
    """Save known values. A null never replaces a known value."""
    count = 0
    for start, kwh in dated:
        if kwh is None:
            continue
        conn.execute(
            "INSERT INTO blocks (kind, start_utc, hours, kwh, fetched_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(kind, start_utc) DO UPDATE SET "
            "kwh = excluded.kwh, hours = excluded.hours, fetched_at = excluded.fetched_at",
            (kind, _iso(start), hours, kwh, _iso(fetched_at)),
        )
        count += 1
    return count


def load_blocks(
    conn, start: Optional[dt.datetime] = None, end: Optional[dt.datetime] = None
) -> list[tuple[int, dt.datetime, int, float]]:
    query = "SELECT kind, start_utc, hours, kwh FROM blocks"
    args: list = []
    where = []
    if start is not None:
        where.append("start_utc >= ?")
        args.append(_iso(start))
    if end is not None:
        where.append("start_utc < ?")
        args.append(_iso(end))
    if where:
        query += " WHERE " + " AND ".join(where)
    query += " ORDER BY start_utc"
    return [
        (kind, dt.datetime.fromisoformat(s), hours, kwh)
        for kind, s, hours, kwh in conn.execute(query, args)
    ]


@dataclass
class FetchRecord:
    started_at: dt.datetime
    finished_at: dt.datetime
    ok: bool
    error: Optional[str] = None
    saved: dict[int, int] = field(default_factory=dict)


def log_fetch(
    conn: sqlite3.Connection,
    started_at: dt.datetime,
    finished_at: dt.datetime,
    ok: bool,
    error: Optional[str] = None,
    saved: Optional[dict[int, int]] = None,
) -> None:
    """Record one fetch attempt, successful or not."""
    conn.execute(
        "INSERT INTO fetch_log (started_at, finished_at, ok, error, saved_json) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            _iso(started_at),
            _iso(finished_at),
            1 if ok else 0,
            error,
            json.dumps(saved) if saved is not None else None,
        ),
    )
    conn.commit()


def _record(row) -> Optional[FetchRecord]:
    if row is None:
        return None
    started, finished, ok, error, saved_json = row
    saved = {int(k): v for k, v in json.loads(saved_json).items()} if saved_json else {}
    return FetchRecord(
        dt.datetime.fromisoformat(started),
        dt.datetime.fromisoformat(finished),
        bool(ok),
        error,
        saved,
    )


_FETCH_COLUMNS = "SELECT started_at, finished_at, ok, error, saved_json FROM fetch_log"


def last_fetch(conn: sqlite3.Connection) -> Optional[FetchRecord]:
    """The most recent fetch attempt, successful or not."""
    return _record(conn.execute(_FETCH_COLUMNS + " ORDER BY id DESC LIMIT 1").fetchone())


def last_success(conn: sqlite3.Connection) -> Optional[FetchRecord]:
    """The most recent successful fetch."""
    return _record(
        conn.execute(_FETCH_COLUMNS + " WHERE ok = 1 ORDER BY id DESC LIMIT 1").fetchone()
    )


def recent_fetches(conn: sqlite3.Connection, limit: int = 50) -> list[FetchRecord]:
    """The latest fetch attempts, newest first."""
    rows = conn.execute(_FETCH_COLUMNS + " ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [_record(row) for row in rows]
