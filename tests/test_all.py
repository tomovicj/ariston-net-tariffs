"""Tests with fake data. Run: python -m unittest discover tests"""

import datetime as dt
import sqlite3
import unittest

from ariston_tariffs import db
from ariston_tariffs.buckets import clock_latest_start, date_blocks, shift_from_snapshot
from ariston_tariffs.collector import store
from ariston_tariffs.config import Config
from ariston_tariffs.tariff import TariffConfig, daily_totals, split_block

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
