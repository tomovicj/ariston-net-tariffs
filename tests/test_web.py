"""Web tests against a temporary SQLite file."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import tempfile
import unittest
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from ariston_tariffs import db, web
from ariston_tariffs.web import queries as web_queries
from ariston_tariffs.config import Config

UTC = dt.timezone.utc


class WebTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.addCleanup(lambda: os.path.exists(self.path) and os.unlink(self.path))
        self.cfg = Config(database=self.path)
        self.now = dt.datetime.now(UTC)
        conn = db.connect(self.path)
        start = (self.now - dt.timedelta(hours=10)).replace(minute=0, second=0, microsecond=0)
        start = start.replace(hour=start.hour - start.hour % 2)
        for kind in (20, 21):
            db.upsert_blocks(conn, kind, 2, [(start, 1.5)], self.now)
        conn.commit()
        conn.close()

    def log(self, ok=True, error=None, age=dt.timedelta(minutes=5)):
        conn = db.connect(self.path)
        finished = dt.datetime.now(UTC) - age
        db.log_fetch(conn, finished - dt.timedelta(seconds=3), finished, ok, error)
        conn.close()

    async def client(self, uptime=None, **kwargs) -> TestClient:
        app = web.create_app(self.cfg, **kwargs)
        if uptime is not None:
            app[web.STARTED_KEY] = dt.datetime.now(UTC) - uptime
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def test_index_and_static(self):
        client = await self.client(run_collector=False)
        resp = await client.get("/")
        self.assertEqual(resp.status, 200)
        self.assertTrue(resp.content_type.startswith("text/html"))
        self.assertIn("js/main.js", await resp.text())
        self.assertEqual(resp.headers["Cache-Control"], "no-cache")
        resp = await client.get("/static/js/main.js")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers["Cache-Control"], "no-cache")
        self.assertEqual((await client.get("/static/nope.js")).status, 404)
        self.assertNotIn("Cache-Control", (await client.get("/api/config")).headers)

    async def test_index_ignores_days_query(self):
        client = await self.client(run_collector=False)
        self.assertEqual((await client.get("/?days=60")).status, 200)

    async def test_api_status(self):
        self.log(ok=False, error="LoginError: <b>bad</b>", age=dt.timedelta(minutes=20))
        self.log(age=dt.timedelta(minutes=10))
        self.log(ok=False, error="LoginError: <b>bad</b>")
        client = await self.client(run_collector=False)
        body = await (await client.get("/api/status")).json()
        self.assertEqual(body["health"]["status"], "ok")
        self.assertEqual(body["health"]["last_error"], "LoginError: <b>bad</b>")
        self.assertTrue(body["last_success"]["ok"])
        self.assertFalse(body["last_fetch"]["ok"])
        self.assertEqual(body["last_fetch"]["error"], "LoginError: <b>bad</b>")  # raw, not escaped
        self.assertEqual(len(body["fetches"]), 3)
        self.assertEqual(body["fetches"][0], body["last_fetch"])  # newest first
        self.assertEqual(body["fetches"][0]["duration_s"], 3.0)
        self.assertEqual(
            set(body["fetches"][0]), {"started_at", "finished_at", "duration_s", "ok", "error", "saved"}
        )

    async def test_api_status_empty(self):
        client = await self.client(run_collector=False)
        body = await (await client.get("/api/status")).json()
        self.assertIsNone(body["last_success"])
        self.assertIsNone(body["last_fetch"])
        self.assertEqual(body["fetches"], [])

    async def test_api_config_has_no_secrets(self):
        self.cfg.username, self.cfg.password, self.cfg.gateway = "me@x.com", "hunter2", "GW123"
        self.cfg.tariff.price_cheap, self.cfg.tariff.price_expensive = 5.0, 10.0
        client = await self.client(run_collector=False)
        text = await (await client.get("/api/config")).text()
        for secret in ("me@x.com", "hunter2", "GW123", self.path):
            self.assertNotIn(secret, text)
        body = json.loads(text)
        self.assertEqual(body["cheap_windows"], [["22:00", "06:00"]])
        self.assertEqual(body["kinds"], [20, 21])
        self.assertTrue(body["has_price"])
        self.assertEqual((body["price_cheap"], body["price_expensive"]), (5.0, 10.0))
        self.assertEqual(
            (body["timezone"], body["block_hours"], body["fetch_minute"], body["max_days"]),
            ("Europe/Belgrade", 2, 40, 366),
        )
        self.assertEqual(body["today"], dt.datetime.now(self.cfg.tariff.zone).date().isoformat())

    async def test_api_days_shape(self):
        client = await self.client(run_collector=False)
        today = dt.datetime.now(self.cfg.tariff.zone).date()
        resp = await client.get("/api/days", params={"from": (today - dt.timedelta(days=2)).isoformat()})
        self.assertEqual(resp.status, 200)
        self.assertTrue(resp.content_type.startswith("application/json"))
        body = await resp.json()
        self.assertGreaterEqual(len(body), 1)  # days without data are not listed
        keys = {"day", "cheap_kwh", "expensive_kwh", "total_kwh", "cheap_share", "estimated_kwh",
                "by_kind_kwh", "complete", "blocks_seen", "blocks_expected", "cost",
                "cost_cheap", "cost_expensive"}
        self.assertEqual(set(body[0]), keys)
        self.assertAlmostEqual(sum(d["total_kwh"] for d in body), 3.0)

    async def seed_days(self):
        """kinds 20 and 21: every block of Dec 7 to Dec 13 2026 (Mon to Sun), 1 kWh each."""
        conn = db.connect(self.path)
        start = dt.datetime(2026, 12, 6, 22, tzinfo=UTC)  # 23:00 local on Dec 6
        for kind in (20, 21):
            db.upsert_blocks(
                conn, kind, 2, [(start + dt.timedelta(hours=2 * i), 1.0) for i in range(7 * 12)], self.now
            )
        conn.commit()
        conn.close()

    async def test_api_days_groups(self):
        await self.seed_days()
        client = await self.client(run_collector=False)
        query = {"from": "2026-12-07", "to": "2026-12-13"}
        days = await (await client.get("/api/days", params=query)).json()
        for group in ("week", "month"):
            rows = await (await client.get("/api/days", params={**query, "group": group})).json()
            self.assertAlmostEqual(
                sum(r["total_kwh"] for r in rows), sum(d["total_kwh"] for d in days), places=2
            )
        weeks = await (await client.get("/api/days", params={**query, "group": "week"})).json()
        self.assertEqual([w["period"] for w in weeks], ["2026-W50"])
        self.assertEqual((weeks[0]["start"], weeks[0]["end"]), ("2026-12-07", "2026-12-13"))
        months = await (await client.get("/api/days", params={**query, "group": "month"})).json()
        self.assertEqual((months[0]["period"], months[0]["end"]), ("2026-12", "2026-12-13"))
        self.assertEqual(months[0]["period_end"], "2026-12-31")
        self.assertTrue(months[0]["partial"])
        self.assertFalse(weeks[0]["partial"])
        explicit = await (await client.get("/api/days", params={**query, "group": "day"})).json()
        self.assertEqual(explicit, days)

    async def test_api_days_bad_group(self):
        client = await self.client(run_collector=False)
        self.assertEqual((await client.get("/api/days?group=year")).status, 400)

    async def test_api_blocks(self):
        await self.seed_days()
        conn = db.connect(self.path)  # make one block missing for both kinds
        conn.execute("DELETE FROM blocks WHERE start_utc = ?", ("2026-12-09T10:00:00+00:00",))
        conn.commit()
        conn.close()
        client = await self.client(run_collector=False)
        resp = await client.get("/api/blocks?day=2026-12-09")
        self.assertEqual(resp.status, 200)
        body = await resp.json()
        self.assertEqual(body["day"], "2026-12-09")
        blocks = body["blocks"]
        self.assertEqual(len(blocks), 13)  # winter: 23:00 to 01:00 local up to 23:00 to 01:00
        self.assertEqual(blocks[0]["start_local"], "2026-12-08T23:00:00+01:00")
        self.assertEqual(blocks[0]["end_local"], "2026-12-09T01:00:00+01:00")
        # 23:00 to 01:00 crosses midnight: only 00:00 to 01:00, half the block, belongs to this day
        self.assertEqual(blocks[0]["in_day_share"], 0.5)
        self.assertEqual(blocks[0]["block_kwh"], 2.0)
        self.assertEqual(blocks[0]["total_kwh"], 1.0)
        self.assertEqual(blocks[0]["by_kind_kwh"], {"20": 0.5, "21": 0.5})
        self.assertEqual((blocks[0]["cheap_kwh"], blocks[0]["expensive_kwh"]), (1.0, 0.0))
        self.assertFalse(blocks[0]["estimated"])
        mixed = next(b for b in blocks if b["start_local"].startswith("2026-12-09T21:00"))
        self.assertTrue(mixed["estimated"])  # 21:00 to 23:00 crosses 22:00
        missing = next(b for b in blocks if b["start_utc"] == "2026-12-09T10:00:00+00:00")
        self.assertTrue(missing["missing"])
        self.assertEqual(missing["by_kind_kwh"], {})
        self.assertIsNone(missing["total_kwh"])
        self.assertEqual(sum(1 for b in blocks if b["missing"]), 1)
        self.assertEqual(body["totals"]["blocks_seen"], 12)
        self.assertEqual(body["totals"]["blocks_expected"], 13)
        # the rows add up to the day's total, so no kWh is counted on two days
        self.assertAlmostEqual(sum(b["total_kwh"] or 0 for b in blocks), body["totals"]["total_kwh"], places=2)
        self.assertIsNone(blocks[0]["cost"])  # no prices set
        self.assertIsNone(missing["cost"])

    async def test_api_blocks_cost(self):
        await self.seed_days()
        self.cfg.tariff.price_cheap, self.cfg.tariff.price_expensive = 5.0, 10.0
        client = await self.client(run_collector=False)
        body = await (await client.get("/api/blocks?day=2026-12-09")).json()
        first = body["blocks"][0]
        self.assertEqual(first["cost"], 5.0)  # 1 kWh of today's part, all cheap
        totals = body["totals"]
        self.assertAlmostEqual(totals["cost_cheap"], totals["cheap_kwh"] * 5.0, places=1)
        self.assertAlmostEqual(totals["cost_expensive"], totals["expensive_kwh"] * 10.0, places=1)
        self.assertAlmostEqual(totals["cost"], totals["cost_cheap"] + totals["cost_expensive"], places=1)

    async def test_api_blocks_without_data(self):
        client = await self.client(run_collector=False)
        body = await (await client.get("/api/blocks?day=2020-01-01")).json()
        self.assertIsNone(body["totals"])
        self.assertTrue(all(b["missing"] for b in body["blocks"]))

    async def test_blocks_not_over_yet_are_pending(self):
        await self.seed_days()
        conn = db.connect(self.path)  # today is 2026-12-09, it is 10:30 UTC, and data ends at 08:00 UTC
        conn.execute("DELETE FROM blocks WHERE start_utc >= ?", ("2026-12-09T08:00:00+00:00",))
        conn.commit()
        conn.close()
        now = dt.datetime(2026, 12, 9, 12, 30, tzinfo=dt.timezone.utc)
        cutoff = dt.datetime(2026, 12, 9, 10, 40, tzinfo=dt.timezone.utc)  # last successful fetch
        blocks = web_queries.day_blocks(self.cfg, dt.date(2026, 12, 9), now=now, cutoff=cutoff)["blocks"]
        state = {b["start_utc"][11:16]: (b["missing"], b["pending"], b["ended"]) for b in blocks}
        self.assertEqual(state["06:00"], (False, False, True))  # has data
        self.assertEqual(state["08:00"], (True, False, True))   # ended at 10:00, before the fetch, no data
        self.assertEqual(state["10:00"], (False, True, True))   # ended at 12:00, waits for the next fetch
        self.assertEqual(state["12:00"], (False, True, False))  # still running
        self.assertEqual(state["22:00"], (False, True, False))  # later today

    def test_open_from_waits_for_the_fetch_after_the_last_block(self):
        # Winter: the last block of Dec 9 is 23:00 to 01:00 local, ending 00:00 UTC on Dec 10.
        today = dt.date(2026, 12, 10)
        at = lambda h, m: dt.datetime(2026, 12, 9, h, m, tzinfo=dt.timezone.utc)
        self.assertEqual(web_queries.open_from(self.cfg, today, None), today)
        self.assertEqual(web_queries.open_from(self.cfg, today, at(23, 40)), dt.date(2026, 12, 9))  # 00:40 local
        self.assertEqual(web_queries.open_from(self.cfg, today, at(23, 40) + dt.timedelta(hours=1)), today)
        self.assertEqual(web_queries.open_from(self.cfg, today, at(10, 40) - dt.timedelta(days=2)), dt.date(2026, 12, 7))

    async def test_api_blocks_bad_day(self):
        client = await self.client(run_collector=False)
        for query in ("", "?day=", "?day=nonsense", "?day=2026-13-40"):
            resp = await client.get(f"/api/blocks{query}")
            self.assertEqual(resp.status, 400, query)
            self.assertTrue(resp.content_type.startswith("text/plain"))
            self.assertTrue((await resp.text()).startswith("Bad request: "))


    async def test_api_bad_input(self):
        client = await self.client(run_collector=False)
        for query in (
            "from=nonsense",
            "to=2026-13-40",
            "from=2026-12-10&to=2026-12-01",
            "from=2024-01-01&to=2026-01-01",
        ):
            resp = await client.get(f"/api/days?{query}")
            self.assertEqual(resp.status, 400, query)

    async def test_unknown_path_404(self):
        client = await self.client(run_collector=False)
        self.assertEqual((await client.get("/nope")).status, 404)

    async def test_healthz_ok(self):
        self.log(age=dt.timedelta(minutes=30))
        with mock.patch.object(web.app.scheduler, "run_scheduler", _idle):
            client = await self.client()
            resp = await client.get("/healthz")
        self.assertEqual(resp.status, 200)
        body = await resp.json()
        self.assertEqual(body["status"], "ok")
        self.assertIsNotNone(body["last_success"])
        self.assertIsNone(body["last_error"])

    async def test_healthz_starting_then_stale(self):
        self.log(ok=False, error="boom")
        with mock.patch.object(web.app.scheduler, "run_scheduler", _idle):
            client = await self.client()
            resp = await client.get("/healthz")
            self.assertEqual(resp.status, 200)
            body = await resp.json()
            self.assertEqual((body["status"], body["last_error"]), ("starting", "boom"))
            old = await self.client(uptime=dt.timedelta(hours=1))
            resp = await old.get("/healthz")
            self.assertEqual(resp.status, 503)
            self.assertEqual((await resp.json())["status"], "stale")

    async def test_healthz_stale_when_success_old(self):
        self.log(age=dt.timedelta(hours=4))
        with mock.patch.object(web.app.scheduler, "run_scheduler", _idle):
            client = await self.client(uptime=dt.timedelta(days=1))
            resp = await client.get("/healthz")
        self.assertEqual(resp.status, 503)

    async def test_healthz_without_collector_only_checks_db(self):
        client = await self.client(run_collector=False)
        resp = await client.get("/healthz")
        self.assertEqual(resp.status, 200)
        self.assertEqual((await resp.json())["status"], "ok")

    async def test_scheduler_started_and_cancelled(self):
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def fake(cfg):
            started.set()
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        with mock.patch.object(web.app.scheduler, "run_scheduler", fake):
            client = await self.client()
            await asyncio.wait_for(started.wait(), 2)
            self.assertFalse(cancelled.is_set())
            await client.close()
        self.assertTrue(cancelled.is_set())

    async def test_no_scheduler_without_collector(self):
        run = mock.Mock()
        with mock.patch.object(web.app.scheduler, "run_scheduler", run):
            await self.client(run_collector=False)
        run.assert_not_called()


async def _idle(cfg):
    await asyncio.sleep(3600)


if __name__ == "__main__":
    unittest.main()
