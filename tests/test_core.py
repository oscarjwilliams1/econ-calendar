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

    def test_earnings_season_of(self):
        from econcal.earnings import season_of
        self.assertEqual(season_of("Sep/2026"), "Q3 2026")
        self.assertEqual(season_of("Oct/2026"), "Q3 2026")
        self.assertEqual(season_of("Nov/2026"), "Q4 2026")
        self.assertEqual(season_of("Jan/2027"), "Q4 2026")
        self.assertIsNone(season_of(""))

    def test_earnings_revenue_by_date_not_column(self):
        from econcal.earnings import parse_revenue
        data = {"revenueTable": {"rows": [
            {"value1": "September"},
            {"value1": "Revenue", "value2": "$77,673(m)", "value3": "$65,585(m)", "value4": "$62,020(m)"},
            {"value1": "EPS", "value2": "$3.72 (09/30/2025)", "value3": "$3.30 (09/30/2024)", "value4": "$2.93 (12/31/2023)"},
            {"value1": "Dividends", "value2": "$0.83"},
            {"value1": "December"},
            {"value1": "Revenue", "value2": "$81,273(m)", "value3": "$69,632(m)", "value4": ""},
            {"value1": "EPS", "value2": "$5.15 (12/31/2025)", "value3": "$3.23 (12/31/2024)", "value4": ""}]}}
        self.assertEqual(parse_revenue(data, "Sep/2025"), (77673e6, 65585e6))
        self.assertEqual(parse_revenue(data, "Dec/2024"), (69632e6, 62020e6))  # year-ago found by date in a shifted column
        self.assertEqual(parse_revenue(data, "Sep/2026"), (None, None))

    def test_earnings_scorecard(self):
        from econcal.earnings import eps_growth, seasons
        recs = {
            "A": {"fiscal_q": "Sep/2026", "eps": "2.20", "surprise": 10.0, "eps_forecast": "2.00", "last_year_eps": "2.00", "sector": "Tech", "move": 3.0},
            "B": {"fiscal_q": "Sep/2026", "eps": "0.90", "surprise": -10.0, "eps_forecast": "1.00", "last_year_eps": "1.00", "sector": "Tech", "move": -5.0},
            "C": {"fiscal_q": "Sep/2026", "eps_forecast": "1.30", "last_year_eps": "1.00", "sector": "Energy"},
            "D": {"fiscal_q": "Nov/2026", "eps_forecast": "1.00", "last_year_eps": "-0.50"},
        }
        self.assertIsNone(eps_growth(recs["D"]))  # no growth rate off a loss
        q3 = next(c for c in seasons(recs) if c["key"] == "Q3 2026")
        self.assertTrue(q3["default"])
        self.assertEqual((q3["total"], q3["reported"], q3["beat"], q3["miss"]), (3, 2, 50, 50))
        self.assertEqual(q3["growth"], 10.0)  # median of +10, -10 and the +30 estimate
        self.assertEqual((q3["move_beat"], q3["move_miss"]), (3.0, -5.0))
        self.assertEqual([s["name"] for s in q3["sectors"]], ["Tech", "Energy"])

    def test_earnings_note_reads_cleanly(self):
        from econcal.ics import earnings_note
        e = {"uid": "X-Sep2026", "symbol": "X", "name": "X Corp", "date": "2026-10-28", "time": "post", "fiscal_q": "Sep/2026",
             "eps": "2.20", "eps_forecast": "2.00", "surprise": 10.0, "last_year_eps": "2.00", "revenue": 11e9, "revenue_ly": 10e9,
             "move": -1.5, "sector": "Technology", "history": [{"q": "Sep 2026", "sur": 10.0}, {"q": "Jun 2026", "sur": -2.0}]}
        note = earnings_note(e)
        for bit in ("Q3 2026 season", "\u25b2 EPS $2.20", "+10.0% surprise", "EPS growth +10.0% vs $2.00", "Revenue $11.0B, +10.0%",
                    "Stock \u22121.5% next session", "Beat 1 of the last 2 quarters"):
            self.assertIn(bit, note)

    def test_asx_reads_each_years_table(self):
        from unittest import mock
        from econcal import holidays
        page = ("<p>Dates for 2026</p><table><tr><td>Christmas Day</td><td>Friday 25 December</td><td>CLOSED</td></tr>"
                "<tr><td>Last Business day before Christmas Day</td><td>Thursday 24 December</td><td>CLOSE EARLY</td></tr></table>"
                "<p>Dates for 2027</p><table><tr><td>New Year's Day</td><td>Friday 1 January</td><td>CLOSED</td></tr>"
                "<tr><td>Australia Day</td><td>Tuesday 26 January</td><td>CLOSED</td></tr>"
                "<tr><td>Bad Row</td><td>Monday 2 February</td><td>CLOSED</td></tr></table>")
        with mock.patch.object(holidays, "fetch", return_value=(holidays.ASX_PAGE, page)):
            rows = holidays.asx(dt.date(2026, 12, 3), log=lambda *a: None)
        got = {(d.isoformat(), k) for d, k, _ in rows}
        self.assertEqual(got, {("2026-12-25", "closed"), ("2026-12-24", "early"), ("2027-01-01", "closed"), ("2027-01-26", "closed")})
        self.assertIn("1:10 pm AEST", next(n for d, k, n in rows if k == "early"))

    def test_holiday_source_failure_keeps_previous_rows(self):
        from unittest import mock
        from econcal import holidays
        prev = [{"uid": "hol-lse-2026-12-25", "date": "2026-12-25", "region": "UK", "market": "LSE", "kind": "closed", "name": "Christmas Day", "note": ""}]
        boom = mock.Mock(side_effect=OSError("timeout"))
        with mock.patch.object(holidays, "uk", boom), mock.patch.object(holidays, "asx", return_value=[]), \
                mock.patch.object(holidays, "nager", return_value=[]):
            rows = holidays.build(dt.date(2026, 12, 3), log=lambda *a: None, previous=prev)
        self.assertIn("hol-lse-2026-12-25", {r["uid"] for r in rows})

    def test_move_waits_for_final_close(self):
        from unittest import mock
        from econcal import earnings
        ny = earnings.ET
        self.assertEqual(earnings.last_close_day(dt.datetime(2026, 12, 2, 11, 0, tzinfo=ny)), dt.date(2026, 12, 1))
        self.assertEqual(earnings.last_close_day(dt.datetime(2026, 12, 2, 17, 0, tzinfo=ny)), dt.date(2026, 12, 2))
        closes = [(dt.date(2026, 12, 1), 100.0), (dt.date(2026, 12, 2), 90.0)]
        rec = {"symbol": "X", "date": "2026-12-02", "time": "pre"}
        with mock.patch.object(earnings, "_closes", return_value=closes):
            self.assertIsNone(earnings.reaction(rec, dt.datetime(2026, 12, 2, 11, 0, tzinfo=ny)))  # session still live
            self.assertEqual(earnings.reaction(rec, dt.datetime(2026, 12, 2, 17, 0, tzinfo=ny)), -10.0)

    def test_odds_hold_and_rounding(self):
        from econcal import odds
        self.assertEqual(odds._bucket("Hike 0bps"), "hold")
        self.assertEqual(odds._bucket("Hike 50bps"), "hike")
        self.assertEqual(odds._bucket("Cut 25bps"), "cut")
        self.assertIsNone(odds.change_vs_yesterday({"history": [{"d": "2026-12-01", "cut": 5}, {"d": "2026-12-04", "cut": 9}]}, "cut"))
        self.assertEqual(odds.change_vs_yesterday({"history": [{"d": "2026-12-03", "cut": 5}, {"d": "2026-12-04", "cut": 9}]}, "cut"), 4)

    def test_earnings_money_rejects_junk(self):
        from econcal import earnings
        self.assertIsNone(earnings._money("."))
        self.assertIsNone(earnings._money("$"))

    def test_every_event_alerts_at_its_time(self):
        from econcal import ics
        t = dt.datetime(2026, 12, 4, 13, 30, tzinfo=dt.timezone.utc)
        timed = ics._event("u1", "2026-12-01T00:00:00Z", t, t + dt.timedelta(minutes=15), "US CPI", "notes")
        self.assertIn("TRIGGER:PT0S", timed)
        self.assertLess(timed.index("BEGIN:VALARM"), timed.index("END:VEVENT"))
        allday = ics._event("u2", "2026-12-01T00:00:00Z", dt.date(2026, 12, 25), None, "NYSE closed", "", all_day=True)
        self.assertIn("TRIGGER:PT9H", allday)
        gone = ics._event("u3", "2026-12-01T00:00:00Z", t, t, "Postponed", "", status="CANCELLED")
        self.assertNotIn("BEGIN:VALARM", gone)

    def test_news_parse_and_paragraph_check(self):
        from unittest import mock
        from econcal import newsdigest
        now = dt.datetime(2026, 12, 6, 21, 0, tzinfo=dt.timezone.utc)
        xml = ("<rss><channel>"
               "<item><title>Stocks close higher as yields fall - Reuters</title><pubDate>Sun, 06 Dec 2026 18:00:00 GMT</pubDate><source url='x'>Reuters</source></item>"
               "<item><title>Stocks close higher as yields fall - Reuters</title><pubDate>Sun, 06 Dec 2026 18:05:00 GMT</pubDate><source url='x'>Reuters</source></item>"
               "<item><title>Old story - CNBC</title><pubDate>Thu, 03 Dec 2026 18:00:00 GMT</pubDate><source url='x'>CNBC</source></item>"
               "</channel></item></rss>")
        got = newsdigest.parse_rss(xml, now)
        self.assertEqual([(t, o) for t, o, _ in got], [("Stocks close higher as yields fall", "Reuters")])
        snap = [("S&P 500", 6500.0, 0.45, "pct")]
        reply = {"markets": "US stocks closed higher as yields fell; the S&P 500 added 0.45%.",
                 "economy": "The Fed is expected to cut by 75 basis points."}  # 75 is in no headline
        with mock.patch.object(newsdigest, "gather", return_value={"markets": got, "economy": got}), \
                mock.patch.object(newsdigest, "ask_json", return_value=reply):
            out = newsdigest.digest(now, snap, log=lambda *a: None)
        by = {h: p for h, p, _, _ in out}
        self.assertIn("0.45%", by["Markets"])
        self.assertIsNone(by["Economy and central banks"])  # fell back to headlines

    def test_news_outlet_filter(self):
        from econcal.newsdigest import trusted
        for ok in ("Reuters", "Yahoo Finance Singapore", "Fortune", "ABC News - Breaking News, Latest News and Videos", "Bloomberg.com"):
            self.assertTrue(trusted(ok), ok)
        for bad in ("Startup Fortune", "Coinpaper", "Iran International", "Afrik News", ""):
            self.assertFalse(trusted(bad), bad)

    def test_briefing_renders_news_and_survives_without_it(self):
        from econcal import briefing
        from econcal.store import Store
        import tempfile, os
        now = dt.datetime(2026, 12, 6, 21, 0, tzinfo=dt.timezone.utc)
        news = [("Markets", "Stocks rose <b>today</b>.", [], ["Reuters"]), ("Deals and M&A", None, ["A buys B"], [])]
        with tempfile.TemporaryDirectory() as d:
            st = Store(os.path.join(d, "e.json"))
            _, html, plain = briefing.render(st, [], {}, now, [("S&P 500", 6500.0, 0.4, "pct")], news)
            self.assertIn("Stocks rose &lt;b&gt;today", html)  # escaped
            self.assertIn("A buys B", plain)
            _, html2, _ = briefing.render(st, [], {}, now, [("S&P 500", 6500.0, 0.4, "pct")])
            self.assertIn("Morning briefing", html2)
            self.assertEqual(briefing._when(dt.datetime(2026, 12, 8, 3, 30, tzinfo=dt.timezone.utc)), "Tue 8 Dec, 1:30 pm")

    def test_release_not_given_up_after_one_try(self):
        from unittest import mock
        from econcal import resolve
        from econcal.store import Store
        import tempfile, os
        with tempfile.TemporaryDirectory() as d:
            st = Store(os.path.join(d, "e.json"))
            st.upsert_schedule("us_nfp", dt.datetime(2026, 12, 4, 13, 30, tzinfo=dt.timezone.utc), "calendar")
            rec = st.sorted()[0]
            rec.update(status="unconfirmed", attempts=1, last_attempt="2026-12-04T14:00:00Z", rules=resolve.RULES_VERSION)
            now = dt.datetime(2026, 12, 5, 6, 0, tzinfo=dt.timezone.utc)  # well past the 6 h settle window
            with mock.patch.object(resolve, "resolve_one", return_value=False) as r1:
                resolve.run(st, now, log=lambda *a: None)
            self.assertEqual(r1.call_count, 1)  # tried again
            self.assertEqual(rec["status"], "pending")
            rec["attempts"] = resolve.MIN_TRIES
            resolve.run(st, now, log=lambda *a: None)
            self.assertEqual(rec["status"], "unconfirmed")  # now it has had a fair go
            rec.update(status="pending", attempts=1)
            with mock.patch.object(resolve, "resolve_one", return_value=False) as r2:
                resolve.run(st, dt.datetime(2026, 12, 20, tzinfo=dt.timezone.utc), log=lambda *a: None)
            self.assertEqual(r2.call_count, 0)  # far too old: stop
            self.assertEqual(rec["status"], "unconfirmed")

    def test_summary_may_quote_our_forecast(self):
        from econcal import resolve
        from econcal.catalogue import BY_ID
        from econcal.store import Store
        import tempfile, os
        with tempfile.TemporaryDirectory() as d:
            st = Store(os.path.join(d, "e.json"))
            st.upsert_schedule("us_umich", dt.datetime(2026, 12, 4, 15, 0, tzinfo=dt.timezone.utc), "calendar")
            rec = st.sorted()[0]
            rec["fields"][0]["forecast"] = "53.4"
            src = "Consumer sentiment rose to 55.7 in December from 51.0 in November. Year-ahead inflation expectations fell to 3.5% from 4.3%."
            labels = [f["label"] for f in rec["fields"]]
            ans = {"is_this_release": True, "fields": [{"label": labels[0], "actual": "55.7"}, {"label": labels[1], "actual": "3.5%"}],
                   "paragraphs": ["Sentiment rose to 55.7, beating the forecast of 53.4.", "Analysts had seen 60.2 as possible."]}
            self.assertTrue(resolve._apply(rec, BY_ID["us_umich"], ans, "official", "https://x", src, st))
            self.assertEqual(rec["status"], "confirmed")
            self.assertEqual(rec["summary"], ["Sentiment rose to 55.7, beating the forecast of 53.4."])  # 60.2 paragraph dropped

    def test_earnings_money(self):
        from econcal import earnings
        self.assertEqual(earnings._money("($0.32)"), "-0.32")
        self.assertEqual(earnings._money("$2.41"), "2.41")
        self.assertIsNone(earnings._money("N/A"))

    def test_aest(self):
        t = dt.datetime(2026, 12, 4, 13, 30, tzinfo=UTC)
        self.assertEqual(notes.aest(t), "Fri 4 Dec, 11:30 pm AEST")


class RateReading(unittest.TestCase):
    def test_fed_range_printed_as_fractions(self):
        t = "raise the target range for the federal funds rate by 1/4 percentage point to 4 to 4-1/4 percent"
        self.assertTrue(resolve._digits_in("4.25%", t))
        self.assertFalse(resolve._digits_in("4.50%", t))
        self.assertEqual(resolve._decimal_fractions("5¼ and 3/8"), "5.25 and 0.375")

    def test_zero_written_as_words(self):
        self.assertTrue(resolve._digits_in("0.0%", "GDP saw no growth in October"))
        self.assertFalse(resolve._digits_in("0.0%", "GDP grew 0.3% in October"))
        self.assertFalse(resolve._digits_in("0.4%", "no growth"))

    def test_trailing_zero_decimals(self):
        self.assertTrue(resolve._digits_in("3.00%", "the one-year LPR is 3.0% and"))
        self.assertFalse(resolve._digits_in("3.05%", "the one-year LPR is 3.0% and"))
