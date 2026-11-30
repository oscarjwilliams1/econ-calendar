"""Offline tests (no network). Run: python3 -m unittest discover -s tests"""
import datetime as dt
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from econcal import forecasts, ics, markets, notes, resolve, schedule  # noqa: E402
from econcal.store import UTC, Store, iso, local_start  # noqa: E402


class Verify(unittest.TestCase):
    def test_number_must_be_in_source(self):
        text = "Consumer prices rose 0.4 percent in October; payrolls rose by 119,000."
        self.assertTrue(resolve._digits_in("0.4%", text))
        self.assertTrue(resolve._digits_in("119K", text))
        self.assertFalse(resolve._digits_in("0.5%", text))
        self.assertFalse(resolve._digits_in("4%", "rose 0.4 percent"))  # no partial match inside 0.4

    def test_trailing_zeros(self):
        self.assertTrue(resolve._digits_in("4.00%", "range of 3-3/4 to 4 percent"))
        self.assertTrue(resolve._digits_in("3.60%", "cash rate target at 3.6 per cent"))


class Surprise(unittest.TestCase):
    def rec(self, eid, actual, forecast):
        return {"event_id": eid, "fields": [{"actual": actual, "forecast": forecast}]}

    def test_inflation_hotter(self):
        text, d = notes.surprise(self.rec("us_cpi", "0.4%", "0.3%"))
        self.assertIn("hotter", text)
        self.assertEqual(d, "up")

    def test_unemployment_inverted(self):
        text, d = notes.surprise(self.rec("us_unemp", "4.3%", "4.1%"))
        self.assertIn("weaker", text)
        self.assertEqual(d, "down")

    def test_payrolls_units(self):
        text, _ = notes.surprise(self.rec("us_nfp", "140K", "92K"))
        self.assertTrue(text.startswith("+48K"))

    def test_missing(self):
        self.assertEqual(notes.surprise(self.rec("us_cpi", None, "0.3%")), (None, None))


class Ics(unittest.TestCase):
    def test_fold_and_escape(self):
        rec = {"uid": "us_cpi-20261210", "title": "US Inflation Rate (CPI)", "start": "2026-12-10T13:30:00Z",
               "updated": "2026-12-01T00:00:00Z", "status": "scheduled", "event_id": "us_cpi", "time_source": "calendar",
               "fields": [{"label": "CPI m/m", "forecast": "0.3%", "previous": "0.4%", "actual": None, "previous_revised": None}]}
        out = ics.single(rec, "https://example.test/e/us_cpi-20261210.html")
        for line in out.split("\r\n"):
            self.assertLessEqual(len(line.encode("utf-8")), 75)
        self.assertIn("DTSTART:20261210T133000Z", out)
        self.assertIn("UID:us_cpi-20261210@econ-calendar", out)
        self.assertNotIn("\n\n", out)


class Feed(unittest.TestCase):
    def test_match_groups_fields_by_time(self):
        rows = [
            {"title": "CPI m/m", "country": "USD", "date": "2026-12-10T08:30:00-05:00", "forecast": "0.3%", "previous": "0.4%"},
            {"title": "Core CPI m/m", "country": "USD", "date": "2026-12-10T08:30:00-05:00", "forecast": "0.3%", "previous": "0.3%"},
            {"title": "CPI y/y", "country": "AUD", "date": "2026-12-10T19:30:00-05:00", "forecast": "3.5%", "previous": "3.6%"},
        ]
        m = forecasts.match_rows(rows)
        self.assertIn("us_cpi", m)
        t, vals = m["us_cpi"][0]
        self.assertEqual(t, dt.datetime(2026, 12, 10, 13, 30, tzinfo=UTC))
        self.assertEqual(vals["Core CPI m/m"], ("0.3%", "0.3%"))
        self.assertIn("au_cpi_monthly", m)
        self.assertNotIn("uk_cpi", m)


class StoreRules(unittest.TestCase):
    def test_feed_beats_calendar_and_confirmed_is_frozen(self):
        with tempfile.TemporaryDirectory() as d:
            s = Store(os.path.join(d, "e.json"))
            t = local_start("us_cpi", dt.date(2026, 12, 10)).astimezone(UTC)
            rec = s.upsert_schedule("us_cpi", t, "calendar")
            s.upsert_schedule("us_cpi", t + dt.timedelta(minutes=0), "estimate")
            self.assertEqual(rec["time_source"], "calendar")
            s.upsert_schedule("us_cpi", t, "feed")
            self.assertEqual(rec["time_source"], "feed")
            rec["status"] = "confirmed"
            s.upsert_schedule("us_cpi", t, "feed")
            self.assertEqual(rec["status"], "confirmed")
            self.assertFalse(s.remove_if_scheduled(rec["uid"]))
            s.save()
            self.assertEqual(len(Store(os.path.join(d, "e.json")).events), 1)

    def test_local_time_dst(self):
        # RBA at 2:30pm Sydney: AEDT in December (UTC+11), AEST in June (UTC+10)
        self.assertEqual(iso(local_start("au_rba", dt.date(2026, 12, 8))), "2026-12-08T03:30:00Z")
        self.assertEqual(iso(local_start("au_rba", dt.date(2027, 6, 1))), "2027-06-01T04:30:00Z")


class Markets(unittest.TestCase):
    def test_move_pct_and_bp(self):
        T = dt.datetime(2026, 11, 10, 13, 30, tzinfo=UTC)
        e = int(T.timestamp())
        series = [(e - 120, 100.0), (e - 60, 100.0), (e, 100.5), (e + 240, 101.0), (e + 59 * 60, 99.0)]
        self.assertEqual(markets.move(series, T, "pct"), (1.0, -1.0))
        ys = [(e - 60, 4.10), (e + 240, 4.16), (e + 3500, 4.13)]
        self.assertEqual(markets.move(ys, T, "bp"), (6.0, 3.0))

    def test_closed(self):
        T = dt.datetime(2026, 11, 10, 13, 30, tzinfo=UTC)
        self.assertEqual(markets.move([], T, "pct"), ("closed", "closed"))


class ScheduleRules(unittest.TestCase):
    def test_ism_skips_new_year(self):
        rows = schedule.rule_dates(dt.date(2026, 12, 15), months=2)
        ism = [d for e, d, _ in rows if e == "us_ism_mfg"]
        self.assertIn(dt.date(2027, 1, 4), ism)
        self.assertNotIn(dt.date(2027, 1, 1), ism)

    def test_date_visible_ranges(self):
        self.assertTrue(schedule._date_visible(dt.date(2027, 1, 27), "January \n26-27 \n Statement"))
        self.assertFalse(schedule._date_visible(dt.date(2027, 1, 28), "January \n26-27 \n Statement"))


if __name__ == "__main__":
    unittest.main()
