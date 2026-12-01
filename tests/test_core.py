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
        self.assertTrue(text.startswith("Hotter than expected"))
        self.assertEqual(d, "up")

    def test_unemployment_inverted(self):
        text, d = notes.surprise(self.rec("us_unemp", "4.3%", "4.1%"))
        self.assertTrue(text.startswith("Weaker than expected"))
        self.assertEqual(d, "down")

    def test_payrolls_units(self):
        text, _ = notes.surprise(self.rec("us_nfp", "140K", "92K"))
        self.assertTrue(text.endswith("+48K"), text)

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


class ReviewerFixes(unittest.TestCase):
    def test_whole_number_does_not_match_decimal(self):
        self.assertFalse(resolve._digits_in("3%", "rose 3.6 per cent"))
        self.assertFalse(resolve._digits_in("4.00%", "rate of 4.35 percent"))

    def test_trailing_zero_needs_unit(self):
        self.assertFalse(resolve._digits_in("2.0%", "See Table 2 for detail"))
        self.assertTrue(resolve._digits_in("2.0%", "prices rose 2 percent"))

    def test_sign_must_be_supported(self):
        self.assertFalse(resolve._digits_in("-0.2%", "sales rose 0.2 percent"))
        self.assertTrue(resolve._digits_in("-0.2%", "sales fell 0.2 percent"))
        self.assertTrue(resolve._digits_in("−0.2%", "a change of −0.2%"))

    def test_summary_numbers_checked(self):
        src = "Prices rose 0.4 percent in October after 0.6 percent in September 2026."
        self.assertTrue(resolve._summary_ok(["Prices rose 0.4% in October, after 0.6% in September 2026."], src))
        self.assertFalse(resolve._summary_ok(["Prices rose 0.5% in October."], src))

    def test_ics_strips_carriage_return(self):
        self.assertNotIn("\r", ics._esc("a\rURL:http://x"))

    def test_minus_parsing(self):
        self.assertEqual(notes.parse_num("−0.1%"), (-0.1, "%"))


class NewFeatures(unittest.TestCase):
    def test_period_labels(self):
        rec = {"event_id": "us_cpi", "start": "2026-12-10T13:30:00Z", "period": None}
        self.assertEqual(notes.period_label(rec), "Nov")
        rec = {"event_id": "au_gdp", "start": "2026-12-02T00:30:00Z", "period": None}
        self.assertEqual(notes.period_label(rec), "Q3")
        rec = {"event_id": "us_cpi", "start": "2026-12-10T13:30:00Z", "period": "November 2026"}
        self.assertEqual(notes.period_label(rec, long=True), "Nov 2026")
        self.assertIsNone(notes.period_label({"event_id": "us_fed_rate", "start": "2026-12-09T19:00:00Z"}))

    def test_nyse_2026(self):
        from econcal import holidays
        days = {d: k for d, k, _ in holidays.nyse(2026)}
        self.assertEqual(days[dt.date(2026, 11, 26)], "closed")   # Thanksgiving
        self.assertEqual(days[dt.date(2026, 11, 27)], "early")    # day after
        self.assertEqual(days[dt.date(2026, 12, 25)], "closed")
        self.assertEqual(days[dt.date(2026, 4, 3)], "closed")     # Good Friday
        self.assertEqual(holidays.easter(2027), dt.date(2027, 3, 28))

    def test_kalshi_tickers(self):
        from econcal import odds
        self.assertEqual(odds._event_date("KXCBDECISIONEU-26DEC17"), (2026, 12, 17))
        self.assertEqual(odds._event_date("KXFEDDECISION-26DEC"), (2026, 12, None))
        self.assertEqual(odds._bucket("Fed maintains rate"), "hold")
        self.assertEqual(odds._bucket("Cut more than 25bps"), "cut")
        self.assertTrue(odds._matches((2026, 12, 7), dt.date(2026, 12, 8)))

    def test_earnings_money(self):
        from econcal import earnings
        self.assertEqual(earnings._money("($0.32)"), "-0.32")
        self.assertEqual(earnings._money("$2.41"), "2.41")
        self.assertIsNone(earnings._money("N/A"))

    def test_aest(self):
        t = dt.datetime(2026, 12, 4, 13, 30, tzinfo=UTC)
        self.assertEqual(notes.aest(t), "Fri 4 Dec, 11:30 pm AEST")
