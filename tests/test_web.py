"""Web tests against a temporary SQLite file."""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import tempfile
import unittest
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from ariston_tariffs import db, web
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

    async def test_page_renders(self):
        self.log()
        client = await self.client(run_collector=False)
        resp = await client.get("/")
        self.assertEqual(resp.status, 200)
        text = await resp.text()
        self.assertIn("Heat pump consumption by tariff", text)
        self.assertIn("Last successful fetch", text)
        self.assertIn("5 min ago", text)
        self.assertNotIn("Warning", text)
        self.assertIn("<b>3.00</b>", text)

    async def test_page_shows_escaped_failure(self):
        self.log(ok=False, error="LoginError: <b>bad</b>")
        client = await self.client(run_collector=False)
        text = await (await client.get("/")).text()
        self.assertIn("Last successful fetch: never", text)
        self.assertIn("Warning", text)
        self.assertIn("&lt;b&gt;bad&lt;/b&gt;", text)
        self.assertNotIn("<b>bad</b>", text)

    async def test_page_days_clamped_and_validated(self):
        client = await self.client(run_collector=False)
        self.assertEqual((await client.get("/?days=0")).status, 200)
        self.assertEqual((await client.get("/?days=99999")).status, 200)
        self.assertEqual((await client.get("/?days=abc")).status, 400)

    async def test_api_days_shape(self):
        client = await self.client(run_collector=False)
        today = dt.datetime.now(self.cfg.tariff.zone).date()
        resp = await client.get("/api/days", params={"from": (today - dt.timedelta(days=2)).isoformat()})
        self.assertEqual(resp.status, 200)
        self.assertTrue(resp.content_type.startswith("application/json"))
        body = await resp.json()
        self.assertGreaterEqual(len(body), 1)  # days without data are not listed
        keys = {"day", "cheap_kwh", "expensive_kwh", "total_kwh", "cheap_share", "estimated_kwh",
                "by_kind_kwh", "complete", "blocks_seen", "blocks_expected", "cost"}
        self.assertEqual(set(body[0]), keys)
        self.assertAlmostEqual(sum(d["total_kwh"] for d in body), 3.0)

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
        with mock.patch.object(web.scheduler, "run_scheduler", _idle):
            client = await self.client()
            resp = await client.get("/healthz")
        self.assertEqual(resp.status, 200)
        body = await resp.json()
        self.assertEqual(body["status"], "ok")
        self.assertIsNotNone(body["last_success"])
        self.assertIsNone(body["last_error"])

    async def test_healthz_starting_then_stale(self):
        self.log(ok=False, error="boom")
        with mock.patch.object(web.scheduler, "run_scheduler", _idle):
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
        with mock.patch.object(web.scheduler, "run_scheduler", _idle):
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

        with mock.patch.object(web.scheduler, "run_scheduler", fake):
            client = await self.client()
            await asyncio.wait_for(started.wait(), 2)
            self.assertFalse(cancelled.is_set())
            await client.close()
        self.assertTrue(cancelled.is_set())

    async def test_no_scheduler_without_collector(self):
        run = mock.Mock()
        with mock.patch.object(web.scheduler, "run_scheduler", run):
            await self.client(run_collector=False)
        run.assert_not_called()


async def _idle(cfg):
    await asyncio.sleep(3600)


if __name__ == "__main__":
    unittest.main()
