"""时间解析测试。"""

from __future__ import annotations

import unittest
import logging
from datetime import datetime, timedelta, timezone

from autolaunch import schedule


class _FakeClock:
    def __init__(self, start):
        self.dt = start
        self.mono = 0.0

    def now(self):
        return self.dt

    def monotonic(self):
        return self.mono

    def sleep(self, seconds):
        seconds = max(0.0, float(seconds))
        self.dt += timedelta(seconds=seconds)
        self.mono += seconds


class WaitUntilTest(unittest.TestCase):
    def setUp(self):
        self.logger = logging.getLogger("test-schedule")

    def test_wait_advances_clock(self):
        clock = _FakeClock(datetime(2026, 1, 1, 10, 0, 0).astimezone())
        target = clock.now() + timedelta(seconds=3)
        schedule.wait_until(target, clock, self.logger, label="测试")
        self.assertGreaterEqual(clock.now(), target)

    def test_wait_check_can_abort(self):
        clock = _FakeClock(datetime(2026, 1, 1, 10, 0, 0).astimezone())

        class Boom(Exception):
            pass

        calls = {"n": 0}

        def check():
            calls["n"] += 1
            if calls["n"] >= 3:
                raise Boom()

        with self.assertRaises(Boom):
            schedule.wait_until(clock.now() + timedelta(seconds=100), clock,
                                self.logger, check=check)
        self.assertLess(clock.now(), clock.now() + timedelta(seconds=100))


class ParseWhenTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 2, 9, 0, 0).astimezone()

    def test_full_datetime_local(self):
        result = schedule.parse_when("2026-12-04 10:00:00", now=self.now)
        self.assertEqual((result.year, result.month, result.day, result.hour), (2026, 12, 4, 10))
        self.assertIsNotNone(result.tzinfo)
        self.assertEqual(result.utcoffset(), self.now.utcoffset())

    def test_iso_with_offset(self):
        result = schedule.parse_when("2026-12-04T10:00:00+08:00", now=self.now)
        expected = datetime(2026, 12, 4, 10, 0, tzinfo=timezone(timedelta(hours=8)))
        self.assertEqual(result, expected)

    def test_iana_zone(self):
        result = schedule.parse_when("2026-12-04 10:00 Asia/Shanghai", now=self.now)
        expected = datetime(2026, 12, 4, 10, 0, tzinfo=timezone(timedelta(hours=8)))
        self.assertEqual(result, expected)

    def test_time_only_today_or_tomorrow(self):
        result = schedule.parse_when("10:30", now=self.now)
        self.assertEqual(result.date(), self.now.date())
        self.assertEqual(result.hour, 10)
        late = schedule.parse_when("10:30", now=datetime(2026, 12, 2, 11, 0).astimezone())
        self.assertEqual(late.date(), datetime(2026, 12, 3).date())

    def test_relative(self):
        self.assertEqual(schedule.parse_when("in 90s", now=self.now),
                         self.now + timedelta(seconds=90))
        self.assertEqual(schedule.parse_when("in 1h30m", now=self.now),
                         self.now + timedelta(seconds=5400))
        self.assertEqual(schedule.parse_when("30分钟", now=self.now),
                         self.now + timedelta(minutes=30))

    def test_short_date(self):
        result = schedule.parse_when("12-04 10:00", now=self.now)
        self.assertEqual((result.month, result.day, result.hour), (12, 4, 10))

    def test_slash_format(self):
        result = schedule.parse_when("2026/12/4 10:00", now=self.now)
        self.assertEqual((result.year, result.month, result.day, result.hour), (2026, 12, 4, 10))

    def test_invalid(self):
        with self.assertRaises(ValueError):
            schedule.parse_when("随便写的", now=self.now)
        with self.assertRaises(ValueError):
            schedule.parse_when("", now=self.now)

    def test_clock_offset(self):
        target = datetime(2026, 12, 4, 10, 0).astimezone()
        self.assertEqual(schedule.apply_clock_offset(target, 0.5),
                         target - timedelta(seconds=0.5))

    def test_human_duration(self):
        self.assertEqual(schedule.human_duration(30), "30.0 秒")
        self.assertIn("分", schedule.human_duration(125))
        self.assertIn("小时", schedule.human_duration(3700))


if __name__ == "__main__":
    unittest.main()
