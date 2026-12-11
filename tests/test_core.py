"""Tests for config, fetch log, collect_once and the scheduler. No network."""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ariston_tariffs import collector, config, db, scheduler
from ariston_tariffs.collector import LoginError, NoDataError

UTC = dt.timezone.utc


def utc(*args):
    return dt.datetime(*args, tzinfo=UTC)


class ConfigTests(unittest.TestCase):
    def test_defaults_without_file(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            cfg = config.load(Path("/nonexistent/config.toml"))
        self.assertEqual(cfg.fetch_minute, 40)
        self.assertEqual(cfg.web_host, "127.0.0.1")
        self.assertEqual(cfg.web_port, 8080)

    def test_toml_and_env_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.toml"
            path.write_text(
                'database = "a.db"\n[collector]\nminute = 15\n[web]\nhost = "1.2.3.4"\nport = 9\n'
                '[ariston]\ngateway = "gw1"\n'
            )
            with mock.patch.dict(os.environ, {}, clear=True):
                cfg = config.load(path)
            self.assertEqual((cfg.fetch_minute, cfg.web_port, cfg.database), (15, 9, "a.db"))
            self.assertEqual((cfg.web_host, cfg.gateway), ("1.2.3.4", "gw1"))
            env = {
                "ARISTON_USERNAME": "u",
                "ARISTON_PASSWORD": "p",
                "ARISTON_GATEWAY": "gw2",
                "ARISTON_TARIFFS_DATABASE": "/data/x.db",
                "ARISTON_TARIFFS_HOST": "0.0.0.0",
                "ARISTON_TARIFFS_PORT": "8081",
            }
            with mock.patch.dict(os.environ, env, clear=True):
                cfg = config.load(path)
            self.assertEqual((cfg.username, cfg.password, cfg.gateway), ("u", "p", "gw2"))
            self.assertEqual((cfg.database, cfg.web_host, cfg.web_port), ("/data/x.db", "0.0.0.0", 8081))


    def test_fetch_minute_must_be_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.toml"
            path.write_text("[collector]\nminute = 60\n")
            with self.assertRaises(ValueError):
                config.load(path)


class LoginRefusedTests(unittest.TestCase):
    """async_connect wraps everything but 429 in a bare ConnectionException()."""

    def wrapped(self, *cause_args):
        from ariston.ariston_api import ConnectionException

        try:
            try:
                raise ConnectionException(*cause_args)
            except ConnectionException as cause:
                raise ConnectionException() from cause
        except ConnectionException as error:
            return error, ConnectionException

    def test_http_401_is_refused(self):
        self.assertTrue(collector._login_refused(*self.wrapped(401)))

    def test_login_message_is_refused(self):
        self.assertTrue(collector._login_refused(*self.wrapped("Login failed (password changed?)")))

    def test_server_error_is_transient(self):
        self.assertFalse(collector._login_refused(*self.wrapped(500)))

    def test_network_error_is_transient(self):
        from ariston.ariston_api import ConnectionException

        try:
            try:
                raise OSError("connection reset")
            except OSError as cause:
                raise ConnectionException() from cause
        except ConnectionException as error:
            self.assertFalse(collector._login_refused(error, ConnectionException))


class FetchLogTests(unittest.TestCase):
    def test_empty(self):
        conn = db.connect(":memory:")
        self.addCleanup(conn.close)
        self.assertIsNone(db.last_fetch(conn))
        self.assertIsNone(db.last_success(conn))

    def test_last_fetch_and_success(self):
        conn = db.connect(":memory:")
        self.addCleanup(conn.close)
        db.log_fetch(conn, utc(2026, 1, 1, 10), utc(2026, 1, 1, 10, 1), True, saved={20: 3, 21: 2})
        db.log_fetch(conn, utc(2026, 1, 1, 11), utc(2026, 1, 1, 11, 1), False, error="boom")
        ok = db.last_success(conn)
        self.assertTrue(ok.ok)
        self.assertEqual(ok.saved, {20: 3, 21: 2})
        self.assertEqual(ok.finished_at, utc(2026, 1, 1, 10, 1))
        last = db.last_fetch(conn)
        self.assertFalse(last.ok)
        self.assertEqual(last.error, "boom")
        self.assertEqual(last.saved, {})

    def test_file_db_uses_wal(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(os.path.join(tmp, "t.db"))
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            conn.close()


class CollectOnceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = config.Config(database=os.path.join(self.tmp.name, "t.db"))

    def _last(self):
        conn = db.connect(self.cfg.database)
        try:
            return db.last_fetch(conn)
        finally:
            conn.close()

    def test_ok_row(self):
        async def fake(cfg):
            return {}, [{"k": 20, "p": 1, "v": [float(i) for i in range(24)]}]

        with mock.patch.object(collector, "fetch_sequences", fake):
            saved = asyncio.run(collector.collect_once(self.cfg, utc(2026, 12, 11, 18, 40)))
        self.assertEqual(set(saved), {20})
        record = self._last()
        self.assertTrue(record.ok)
        self.assertEqual(record.saved, saved)

    def test_error_row_and_reraise(self):
        async def fake(cfg):
            raise LoginError("bad")

        with mock.patch.object(collector, "fetch_sequences", fake):
            with self.assertRaises(LoginError):
                asyncio.run(collector.collect_once(self.cfg))
        record = self._last()
        self.assertFalse(record.ok)
        self.assertEqual(record.error, "LoginError: bad")

    def test_no_matching_kinds_is_error(self):
        async def fake(cfg):
            return {}, [{"k": 99, "p": 1, "v": [1.0]}]

        with mock.patch.object(collector, "fetch_sequences", fake):
            with self.assertRaises(NoDataError):
                asyncio.run(collector.collect_once(self.cfg))
        self.assertFalse(self._last().ok)

    def test_missing_credentials_is_login_error(self):
        with self.assertRaises(LoginError):
            asyncio.run(collector.fetch_sequences(self.cfg))


class NextRunTests(unittest.TestCase):
    def test_before(self):
        self.assertEqual(scheduler.next_run(utc(2026, 1, 1, 10, 10), 40), utc(2026, 1, 1, 10, 40))

    def test_exactly_at_slot_is_strictly_after(self):
        self.assertEqual(scheduler.next_run(utc(2026, 1, 1, 10, 40), 40), utc(2026, 1, 1, 11, 40))

    def test_after_and_seconds(self):
        now = dt.datetime(2026, 1, 1, 10, 40, 0, 1, tzinfo=UTC)
        self.assertEqual(scheduler.next_run(now, 40), utc(2026, 1, 1, 11, 40))

    def test_day_rollover(self):
        self.assertEqual(scheduler.next_run(utc(2026, 12, 31, 23, 50), 40), utc(2027, 1, 1, 0, 40))

    def test_minute_zero(self):
        self.assertEqual(scheduler.next_run(utc(2026, 1, 1, 23, 59), 0), utc(2026, 1, 2, 0, 0))


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = config.Config(database=os.path.join(self.tmp.name, "t.db"))
        self.now = utc(2026, 1, 1, 10, 0)
        self.calls: list[dt.datetime] = []
        self.sleeps: list[float] = []
        self.stop = asyncio.Event()

    def clock(self):
        return self.now

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += dt.timedelta(seconds=seconds)
        await asyncio.sleep(0)

    def make_collect(self, outcomes, stop_after=None):
        """outcomes: list of exceptions or dicts, one per call; stops after the last."""
        outcomes = list(outcomes)

        async def collect(cfg):
            self.calls.append(self.now)
            outcome = outcomes.pop(0)
            if not outcomes:
                self.stop.set()
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        return collect

    def mark_success(self, finished):
        conn = db.connect(self.cfg.database)
        db.log_fetch(conn, finished, finished, True, saved={20: 1})
        conn.close()

    async def run_it(self, outcomes):
        await scheduler.run_scheduler(
            self.cfg,
            stop=self.stop,
            collect=self.make_collect(outcomes),
            clock=self.clock,
            sleep=self.sleep,
        )

    async def test_immediate_fetch_without_history(self):
        await self.run_it([{20: 1}])
        self.assertEqual(self.calls, [utc(2026, 1, 1, 10, 0)])

    async def test_immediate_fetch_when_old_success(self):
        self.mark_success(utc(2026, 1, 1, 8, 0))
        await self.run_it([{20: 1}])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.sleeps, [])

    async def test_no_immediate_fetch_when_recent_success(self):
        self.mark_success(utc(2026, 1, 1, 9, 30))
        await self.run_it([{20: 1}])
        self.assertEqual(self.calls, [utc(2026, 1, 1, 10, 40)])
        self.assertEqual(self.sleeps, [40 * 60])

    async def test_hourly_loop(self):
        self.mark_success(utc(2026, 1, 1, 9, 30))
        await self.run_it([{20: 1}, {20: 1}])
        self.assertEqual(self.calls, [utc(2026, 1, 1, 10, 40), utc(2026, 1, 1, 11, 40)])

    async def test_retry_delays(self):
        # start 10:00, next slot 10:40: retries at +5 and +15 fit, +30 (10:50) does not
        boom = ConnectionError("net")
        await self.run_it([boom, boom, {20: 1}])
        self.assertEqual(
            self.calls, [utc(2026, 1, 1, 10, 0), utc(2026, 1, 1, 10, 5), utc(2026, 1, 1, 10, 20)]
        )
        self.assertEqual(self.sleeps, [300, 900])

    async def test_all_three_retries(self):
        self.now = utc(2026, 1, 1, 10, 41)  # next slot 11:40, 59 min away; 5+15+30=50 fits
        boom = ConnectionError("net")
        await self.run_it([boom, boom, boom, boom])
        self.assertEqual(self.sleeps, [300, 900, 1800])
        self.assertEqual(len(self.calls), 4)

    async def test_retry_not_past_next_slot(self):
        self.now = utc(2026, 1, 1, 10, 38)  # slot 10:40 is before the +5 retry
        boom = ConnectionError("net")
        await self.run_it([boom, {20: 1}])
        self.assertEqual(self.calls, [utc(2026, 1, 1, 10, 38), utc(2026, 1, 1, 10, 40)])
        self.assertEqual(self.sleeps, [120])

    async def test_no_retry_on_login_error(self):
        await self.run_it([LoginError("bad"), {20: 1}])
        self.assertEqual(self.calls, [utc(2026, 1, 1, 10, 0), utc(2026, 1, 1, 10, 40)])
        self.assertEqual(self.sleeps, [40 * 60])

    async def test_no_retry_on_rate_limit(self):
        from ariston.ariston_api import ConnectionException

        await self.run_it([ConnectionException(429, retry_after=1800), {20: 1}])
        self.assertEqual(self.calls, [utc(2026, 1, 1, 10, 0), utc(2026, 1, 1, 10, 40)])
        self.assertEqual(self.sleeps, [40 * 60])

    async def test_no_retry_on_no_data_error(self):
        await self.run_it([NoDataError("none"), {20: 1}])
        self.assertEqual(self.sleeps, [40 * 60])

    async def test_early_wake_does_not_repeat_slot(self):
        # A sleep that returns a moment early must not fetch the same slot twice.
        self.mark_success(utc(2026, 1, 1, 9, 30))

        async def early_sleep(seconds):
            self.sleeps.append(seconds)
            self.now += dt.timedelta(seconds=seconds) - dt.timedelta(milliseconds=1)
            await asyncio.sleep(0)

        await scheduler.run_scheduler(
            self.cfg,
            stop=self.stop,
            collect=self.make_collect([{20: 1}, {20: 1}]),
            clock=self.clock,
            sleep=early_sleep,
        )
        self.assertEqual(len(self.calls), 2)
        self.assertGreater(self.calls[1] - self.calls[0], dt.timedelta(minutes=59))

    async def test_stop_ends_loop_during_sleep(self):
        self.mark_success(utc(2026, 1, 1, 9, 30))
        collect_calls = []

        async def collect(cfg):
            collect_calls.append(1)
            return {}

        async def long_sleep(seconds):
            await asyncio.sleep(3600)

        task = asyncio.create_task(
            scheduler.run_scheduler(
                self.cfg, stop=self.stop, collect=collect, clock=self.clock, sleep=long_sleep
            )
        )
        await asyncio.sleep(0.05)
        self.assertFalse(task.done())
        self.stop.set()
        await asyncio.wait_for(task, 2)
        self.assertEqual(collect_calls, [])


if __name__ == "__main__":
    unittest.main()
