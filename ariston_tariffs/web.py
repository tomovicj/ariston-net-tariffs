"""Small web page and JSON API for daily consumption by tariff.

    python -m ariston_tariffs.web

Then open http://127.0.0.1:8080 (the port is in config.toml).

    /                                         table of the last 30 days (?days=60 for more)
    /api/days?from=2026-12-01&to=2026-12-31   JSON per day
"""

from __future__ import annotations

import datetime as dt
import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import db
from .config import DEFAULT_PATH, Config, load
from .tariff import DayTotal, daily_totals

CFG: Config


def _days(start_day: dt.date, end_day: dt.date) -> list[DayTotal]:
    zone = CFG.tariff.zone
    start = dt.datetime.combine(start_day, dt.time(0), tzinfo=zone) - dt.timedelta(hours=CFG.block_hours)
    end = dt.datetime.combine(end_day + dt.timedelta(days=1), dt.time(0), tzinfo=zone)
    conn = db.connect(CFG.database)
    try:
        blocks = db.load_blocks(conn, start, end)
    finally:
        conn.close()
    totals = daily_totals(blocks, CFG.tariff, kinds=CFG.kinds, phase=CFG.block_phase)
    return [t for t in totals if start_day <= t.day <= end_day]


def _num(value) -> str:
    return "" if value is None else f"{value:.2f}"


def render_page(totals: list[DayTotal]) -> str:
    cfg = CFG.tariff
    has_price = cfg.price_cheap is not None and cfg.price_expensive is not None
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
            + (f"<td class=n>{_num(t.cost(cfg))}</td>" if has_price else "")
            + f"<td class=bar><span class=c style='width:{cheap_w:.1f}%'></span>"
            f"<span class=e style='width:{exp_w:.1f}%'></span></td></tr>"
        )
    cheap_sum = sum(t.cheap for t in totals)
    exp_sum = sum(t.expensive for t in totals)
    est_sum = sum(t.estimated for t in totals)
    windows = ", ".join(f"{a:%H:%M} to {b:%H:%M}" for a, b in cfg.cheap_windows)
    price_head = "<th>Cost</th>" if has_price else ""
    price_total = (
        f"<td class=n>{cheap_sum * cfg.price_cheap + exp_sum * cfg.price_expensive:.2f}</td>"
        if has_price
        else ""
    )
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
</style></head><body>
<h1>Heat pump consumption by tariff</h1>
<p><small>Cheap tariff: {html.escape(windows)}. Data from Ariston NET, in {CFG.block_hours}-hour blocks.
Blocks that cross a tariff change are split by time (estimated: {est_sum:.2f} kWh in this period).</small></p>
<table>
<tr><th>Day</th><th>Cheap kWh</th><th>Expensive kWh</th><th>Total</th><th>Cheap %</th>{price_head}<th></th></tr>
{''.join(rows)}
<tr><td><b>Sum</b></td><td class=n>{cheap_sum:.2f}</td><td class=n>{exp_sum:.2f}</td>
<td class=n><b>{cheap_sum + exp_sum:.2f}</b></td><td></td>{price_total}<td></td></tr>
</table>
<p><small>JSON: <a href="/api/days">/api/days</a></small></p>
</body></html>"""


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: str, kind: str) -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        query = parse_qs(url.query)
        today = dt.datetime.now(CFG.tariff.zone).date()
        try:
            if url.path == "/":
                days = int(query.get("days", ["30"])[0])
                totals = _days(today - dt.timedelta(days=days - 1), today)
                self._send(200, render_page(totals), "text/html")
            elif url.path == "/api/days":
                start = dt.date.fromisoformat(query.get("from", [(today - dt.timedelta(days=29)).isoformat()])[0])
                end = dt.date.fromisoformat(query.get("to", [today.isoformat()])[0])
                body = [t.as_dict(CFG.tariff) for t in _days(start, end)]
                self._send(200, json.dumps(body, ensure_ascii=False, indent=2), "application/json")
            else:
                self._send(404, "Not found", "text/plain")
        except ValueError as error:
            self._send(400, f"Bad request: {error}", "text/plain")


def main() -> None:
    import argparse

    global CFG
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=DEFAULT_PATH)
    args = parser.parse_args()
    CFG = load(args.config)
    server = ThreadingHTTPServer((CFG.web_host, CFG.web_port), Handler)
    print(f"Open http://{CFG.web_host}:{CFG.web_port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
