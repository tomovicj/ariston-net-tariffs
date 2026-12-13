"""Tests with fake data. Run: python -m unittest discover tests"""

import datetime as dt
import sqlite3
import unittest

from ariston_tariffs import db
from ariston_tariffs.buckets import clock_latest_start, date_blocks, shift_from_snapshot
from ariston_tariffs.collector import store
from ariston_tariffs.config import Config
from ariston_tariffs.tariff import TariffConfig, daily_totals, group_totals, split_block

UTC = dt.timezone.utc


def utc(*args):
    return dt.datetime(*args, tzinfo=UTC)


class DatingTests(unittest.TestCase):
    def test_clock_latest_is_last_finished_even_block(self):
        # 19:17 UTC: block 18-20 runs, 16-18 is the last finished one
        self.assertEqual(clock_latest_start(utc(2026, 12, 11, 19, 17)), utc(2026, 12, 11, 16))
        self.assertEqual(clock_latest_start(utc(2026, 12, 11, 18, 40)), utc(2026, 12, 11, 16))

    def test_values_dated_backwards(self):
        values = list(range(24))
        latest, dated = date_blocks(values, utc(2026, 12, 11, 18, 40))
        self.assertEqual(latest, utc(2026, 12, 11, 16))
        self.assertEqual(dated[-1], (utc(2026, 12, 11, 16), 23.0))
        self.assertEqual(dated[0][0], utc(2026, 12, 9, 18))

    def test_shift_detection(self):
        old = [float(i % 7) for i in range(24)]
        new = old[2:] + [1.5, 2.5]
        self.assertEqual(shift_from_snapshot(new, old), 2)
        self.assertEqual(shift_from_snapshot(old, old), 0)

    def test_revised_last_value_still_matches(self):
        old = [float(i % 5) for i in range(24)]
        new = old[1:] + [9.0]
        new[-2] = 4.4  # cloud changed the newest old block
        self.assertEqual(shift_from_snapshot(new, old), 1)

    def test_flat_list_is_not_trusted(self):
        zeros = [0.0] * 24
        self.assertIsNone(shift_from_snapshot(zeros, zeros))

    def test_cloud_not_moved_yet_keeps_old_dates(self):
        values = [float(i % 6) for i in range(24)]
        # First fetch at 16:40: list ends with block 14-16
        latest1, _ = date_blocks(values, utc(2026, 12, 11, 16, 40))
        self.assertEqual(latest1, utc(2026, 12, 11, 14))
        # Fetch at 18:05, the cloud has not moved yet: same list
        latest2, dated = date_blocks(values, utc(2026, 12, 11, 18, 5), snapshot=(latest1, values))
        self.assertEqual(latest2, latest1)
        self.assertEqual(dated[-1][0], utc(2026, 12, 11, 14))

    def test_snapshot_cannot_push_past_clock(self):
        values = [float(i % 6) for i in range(24)]
        latest, _ = date_blocks(
            values, utc(2026, 12, 11, 16, 40), snapshot=(utc(2026, 12, 11, 20), values)
        )
        self.assertEqual(latest, utc(2026, 12, 11, 14))


class TariffTests(unittest.TestCase):
    cfg = TariffConfig()  # cheap 22:00-06:00 Europe/Belgrade

    def test_block_fully_cheap(self):
        # 22:00-24:00 UTC = 23:00-01:00 local in winter: all cheap, split over two days
        parts = split_block(utc(2026, 12, 11, 22), 2, 2.0, self.cfg)
        self.assertTrue(all(cheap for _, cheap, _ in parts))
        by_day = {day: kwh for day, _, kwh in parts}
        self.assertAlmostEqual(by_day[dt.date(2026, 12, 11)], 1.0)
        self.assertAlmostEqual(by_day[dt.date(2026, 12, 12)], 1.0)

    def test_block_crossing_tariff_change(self):
        # 20:00-22:00 UTC = 21:00-23:00 local: half expensive, half cheap
        parts = split_block(utc(2026, 12, 11, 20), 2, 3.0, self.cfg)
        cheap = sum(k for _, c, k in parts if c)
        expensive = sum(k for _, c, k in parts if not c)
        self.assertAlmostEqual(cheap, 1.5)
        self.assertAlmostEqual(expensive, 1.5)

    def test_summer_blocks_align(self):
        # Summer UTC+2: 20:00-22:00 UTC = 22:00-24:00 local, all cheap
        parts = split_block(utc(2026, 7, 1, 20), 2, 2.0, self.cfg)
        self.assertTrue(all(cheap for _, cheap, _ in parts))

    def test_full_day(self):
        # 1 kWh per block for a whole local day (Dec 11, winter)
        start = utc(2026, 12, 10, 22)  # 23:00 local Dec 10
        blocks = [(20, start + dt.timedelta(hours=2 * i), 2, 1.0) for i in range(14)]
        totals = {t.day: t for t in daily_totals(blocks, self.cfg, kinds=[20])}
        day = totals[dt.date(2026, 12, 11)]
        self.assertAlmostEqual(day.total, 12.0)
        self.assertAlmostEqual(day.cheap, 4.0)  # 00-06 and 22-24 local, 0.5 kWh per hour
        self.assertTrue(day.complete)

    def test_vojvodina_window(self):
        cfg = TariffConfig(cheap_windows=[(dt.time(23), dt.time(7))])
        # 22:00-24:00 UTC = 23:00-01:00 local: fully cheap, no estimate
        parts = split_block(utc(2026, 12, 11, 22), 2, 2.0, cfg)
        self.assertTrue(all(cheap for _, cheap, _ in parts))

    def test_other_kinds_ignored(self):
        blocks = [(1, utc(2026, 12, 11, 10), 2, 5.0), (20, utc(2026, 12, 11, 10), 2, 1.0)]
        totals = daily_totals(blocks, self.cfg, kinds=[20])
        self.assertAlmostEqual(totals[0].total, 1.0)


class GroupTotalsTests(unittest.TestCase):
    MON, SUN = dt.date(2026, 11, 30), dt.date(2026, 12, 6)

    def totals(self, cfg, skip=()):
        # 1 kWh per block for Mon 2026-11-30 to Sun 2026-12-06 (a week crossing a month)
        start = utc(2026, 11, 29, 22)  # 23:00 local on Nov 29
        blocks = [(20, start + dt.timedelta(hours=2 * i), 2, 1.0) for i in range(7 * 12 + 1)]
        found = daily_totals(blocks, cfg, kinds=[20])
        return [d for d in found if self.MON <= d.day <= self.SUN and d.day not in skip]

    def group(self, days, group, cfg, start=None, end=None, today=None):
        return group_totals(days, group, cfg, start or self.MON, end or self.SUN, today)

    def test_week_crossing_month(self):
        cfg = TariffConfig()
        days = self.totals(cfg)
        weeks = self.group(days, "week", cfg)
        self.assertEqual(len(weeks), 1)
        week = weeks[0]
        self.assertEqual((week["period"], week["start"], week["end"]), ("2026-W49", "2026-11-30", "2026-12-06"))
        self.assertFalse(week["partial"])
        self.assertEqual((week["days_with_data"], week["missing_days"]), (7, 0))
        self.assertAlmostEqual(week["total_kwh"], sum(d.total for d in days), places=3)
        self.assertAlmostEqual(week["cheap_kwh"] + week["expensive_kwh"], week["total_kwh"], places=3)
        self.assertIsNone(week["cost"])
        self.assertIsNone(week["cost_cheap"])
        self.assertIsNone(week["cost_expensive"])
        months = self.group(days, "month", cfg)
        # Only the part of each month inside the range; the whole month is in period_start/period_end.
        self.assertEqual([(m["period"], m["start"], m["end"]) for m in months],
                         [("2026-11", "2026-11-30", "2026-11-30"), ("2026-12", "2026-12-01", "2026-12-06")])
        self.assertEqual((months[1]["period_start"], months[1]["period_end"]), ("2026-12-01", "2026-12-31"))
        self.assertTrue(all(m["partial"] for m in months))
        self.assertEqual(months[0]["days_with_data"], 1)
        self.assertAlmostEqual(sum(m["total_kwh"] for m in months), week["total_kwh"], places=3)

    def test_missing_days_in_the_middle(self):
        cfg = TariffConfig()
        gap = {dt.date(2026, 12, 2), dt.date(2026, 12, 3)}  # Wed and Thu without any data
        week = self.group(self.totals(cfg, skip=gap), "week", cfg)[0]
        self.assertEqual((week["days_with_data"], week["missing_days"]), (5, 2))
        self.assertFalse(week["partial"])

    def test_days_after_today_are_not_missing(self):
        cfg = TariffConfig()
        days = [d for d in self.totals(cfg) if d.day <= dt.date(2026, 12, 3)]
        week = self.group(days, "week", cfg, today=dt.date(2026, 12, 3))[0]
        self.assertEqual((week["days_with_data"], week["missing_days"]), (4, 0))

    def test_today_is_not_counted_as_incomplete_or_missing(self):
        cfg = TariffConfig()
        today = dt.date(2026, 12, 3)
        # Today has only its first blocks (it is not over yet); Tuesday has no data at all.
        days = [d for d in self.totals(cfg) if d.day < today and d.day != dt.date(2026, 12, 1)]
        half = [d for d in self.totals(cfg) if d.day == today][0]
        half.blocks_seen = 3
        week = self.group(days + [half], "week", cfg, today=today)[0]
        self.assertEqual((week["days_with_data"], week["missing_days"], week["incomplete_days"]), (3, 1, 0))
        self.assertEqual(week["finished_days"], 2)
        self.assertAlmostEqual(week["finished_kwh"], sum(d.total for d in days), places=3)
        self.assertIsNone(week["finished_cost"])  # no prices set
        priced = TariffConfig(price_cheap=5.0, price_expensive=10.0)
        week = self.group(days + [half], "week", priced, today=today)[0]
        self.assertAlmostEqual(week["finished_cost"], sum(d.cost(priced) for d in days), places=1)
        # Just after midnight, before the first fetch: today has no data, and is still not missing.
        week = self.group(days, "week", cfg, today=today)[0]
        self.assertEqual((week["days_with_data"], week["missing_days"]), (2, 1))

    def test_days_not_fetched_yet_are_not_judged(self):
        cfg = TariffConfig()
        today = dt.date(2026, 12, 4)
        # Just after midnight: Wednesday lacks its last block, Thursday (today) has nothing yet.
        days = [d for d in self.totals(cfg) if d.day < dt.date(2026, 12, 3)]
        wed = [d for d in self.totals(cfg) if d.day == dt.date(2026, 12, 3)][0]
        wed.blocks_seen -= 1
        week = self.group(days + [wed], "week", cfg, today=today)[0]
        self.assertEqual((week["incomplete_days"], week["missing_days"], week["finished_days"]), (1, 0, 4))
        week = group_totals(days + [wed], "week", cfg, self.MON, self.SUN, today, dt.date(2026, 12, 3))[0]
        self.assertEqual((week["incomplete_days"], week["missing_days"], week["finished_days"]), (0, 0, 3))

    def test_period_without_data_is_listed(self):
        cfg = TariffConfig(price_cheap=5.0, price_expensive=10.0)
        weeks = self.group(self.totals(cfg), "week", cfg, start=dt.date(2026, 11, 23))
        self.assertEqual([w["period"] for w in weeks], ["2026-W48", "2026-W49"])
        empty = weeks[0]
        self.assertEqual((empty["days_with_data"], empty["missing_days"]), (0, 7))
        self.assertIsNone(empty["total_kwh"])
        self.assertIsNone(empty["cost"])
        self.assertEqual(empty["by_kind_kwh"], {})

    def test_cost_and_shares(self):
        cfg = TariffConfig(price_cheap=5.0, price_expensive=10.0)
        days = self.totals(cfg)
        week = self.group(days, "week", cfg)[0]
        expected = sum(d.cost(cfg) for d in days)
        self.assertAlmostEqual(week["cost"], expected, places=1)
        self.assertAlmostEqual(week["cost_cheap"], week["cheap_kwh"] * 5.0, places=1)
        self.assertAlmostEqual(week["cost_expensive"], week["expensive_kwh"] * 10.0, places=1)
        self.assertAlmostEqual(week["cost_cheap"] + week["cost_expensive"], week["cost"], places=1)
        self.assertAlmostEqual(week["cheap_share"], week["cheap_kwh"] / week["total_kwh"], places=3)
        self.assertEqual(week["by_kind_kwh"], {"20": week["total_kwh"]})
        self.assertGreaterEqual(week["incomplete_days"], 0)

    def test_bad_group_and_empty(self):
        self.assertEqual(group_totals([], "week", TariffConfig(), self.SUN, self.MON), [])  # end before start
        with self.assertRaises(ValueError):
            group_totals([], "day", TariffConfig(), self.MON, self.SUN)


class RecentFetchesTests(unittest.TestCase):
    def test_order_and_limit(self):
        conn = db.connect(":memory:")
        self.addCleanup(conn.close)
        self.assertEqual(db.recent_fetches(conn), [])
        for i in range(5):
            finished = utc(2026, 12, 11, 10 + i)
            db.log_fetch(conn, finished - dt.timedelta(seconds=2), finished, i % 2 == 0,
                         None if i % 2 == 0 else f"err{i}", {20: i} if i % 2 == 0 else None)
        rows = db.recent_fetches(conn, limit=3)
        self.assertEqual([r.finished_at.hour for r in rows], [14, 13, 12])
        self.assertEqual((rows[0].ok, rows[0].saved), (True, {20: 4}))
        self.assertEqual((rows[1].ok, rows[1].error), (False, "err3"))
        self.assertEqual(len(db.recent_fetches(conn)), 5)


class StoreTests(unittest.TestCase):
    def test_store_and_refetch(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.executescript(db.SCHEMA)
        cfg = Config()
        values = [float(i % 4) + 0.5 for i in range(24)]
        seqs = [
            {"k": 20, "p": 1, "v": values},
            {"k": 20, "p": 2, "v": [1, 2, 3]},
            {"k": 1, "p": 1, "v": values},
        ]
        saved = store(conn, seqs, utc(2026, 12, 11, 16, 40), cfg)
        self.assertEqual(saved, {20: 24})
        # Next hour, cloud moved by one block and a null came in
        new = values[1:] + [None]
        store(conn, [{"k": 20, "p": 1, "v": new}], utc(2026, 12, 11, 18, 40), cfg)
        rows = db.load_blocks(conn)
        self.assertEqual(len(rows), 24)  # null did not add or erase a block
        self.assertEqual(rows[-1][1], utc(2026, 12, 11, 14))


if __name__ == "__main__":
    unittest.main()
