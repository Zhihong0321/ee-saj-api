"""Days truncated by the old daylight cutoff must be re-pulled, not skipped.

The cutoff trigger dropped every reading outside 06:00-18:00 MYT on write, so a
damaged day still HAS rows. Both skip paths — the on-demand 31-day backfill and
the resumable full-history one — used to read "has rows" as "done", which left
the damage permanent. They now skip a day only when the copy is complete.
"""
import datetime as dt
import unittest

import backfill
import fetcher


class _FakePg:
    """Stands in for pg.run, answering with one device-day's time bounds."""

    def __init__(self, bounds):
        self.bounds = bounds          # {day: (lo, hi)} or {} for no rows
        self.queries = []

    def run(self, sql, params=None):
        self.queries.append((sql, params))
        day = params[1]
        if day not in self.bounds:
            return {"rows": [{"lo": None, "hi": None}]}
        lo, hi = self.bounds[day]
        return {"rows": [{"lo": lo, "hi": hi}]}


class DayIsCompleteTests(unittest.TestCase):
    def setUp(self):
        self._real_pg = fetcher.pg

    def tearDown(self):
        fetcher.pg = self._real_pg

    def _complete(self, bounds, day="2026-08-29"):
        fetcher.pg = _FakePg(bounds)
        return fetcher._day_is_complete("SN1", day)

    def test_a_day_cut_off_at_1755_is_not_complete(self):
        """The real damage signature: 144 rows, 06:00 through 17:55."""
        self.assertFalse(self._complete({"2026-08-29": ("06:00:00", "17:55:00")}))

    def test_a_full_day_is_complete(self):
        """A healthy day runs to 23:55 — SAJ keeps writing through the night."""
        self.assertTrue(self._complete({"2026-08-29": ("00:00:00", "23:55:00")}))

    def test_a_day_reaching_the_evening_tail_is_complete(self):
        """18:00 is the cutoff boundary, so anything at or past it survived."""
        self.assertTrue(self._complete({"2026-08-29": ("06:00:00", "19:40:00")}))

    def test_a_day_with_pre_dawn_rows_is_complete(self):
        """The trigger dropped pre-06:00 rows too, so holding any proves health."""
        self.assertTrue(self._complete({"2026-08-29": ("00:05:00", "17:55:00")}))

    def test_a_day_with_no_rows_at_all_is_not_complete(self):
        self.assertFalse(self._complete({}))

    def test_exactly_1800_counts_as_reaching_the_evening(self):
        self.assertTrue(self._complete({"2026-08-29": ("06:00:00", "18:00:00")}))


class HistorySkipTests(unittest.TestCase):
    """fetch_device_history must re-pull a truncated day and skip a healthy one."""

    def setUp(self):
        self._real = (fetcher.pg, fetcher._day_is_complete, fetcher._upsert_readings,
                      fetcher._sync_portal_daily, fetcher.ensure_device_info,
                      fetcher.latest, fetcher._myt_today)

    def tearDown(self):
        (fetcher.pg, fetcher._day_is_complete, fetcher._upsert_readings,
         fetcher._sync_portal_daily, fetcher.ensure_device_info,
         fetcher.latest, fetcher._myt_today) = self._real

    def test_truncated_days_are_pulled_and_complete_ones_are_not(self):
        complete = {"2026-08-28"}          # healthy; everything else is damaged
        pulled = []

        fetcher._myt_today = lambda: dt.date(2026, 8, 30)
        fetcher._day_is_complete = lambda sn, day: day in complete
        fetcher._upsert_readings = lambda sn, rows: len(rows)
        fetcher._sync_portal_daily = lambda *a, **k: None
        fetcher.ensure_device_info = lambda *a, **k: None
        fetcher.latest = lambda sn: None

        class Client:
            def raw_data_day(self, sn, day):
                pulled.append(day)
                return [{"datetime": f"{day} 12:00:00"}]

            def generation_chart_day(self, sn, day):
                pulled.append(day)
                return [{"datetime": f"{day} 12:00:00"}]

        res = fetcher.fetch_device_history(Client(), "SN1", days=3)

        # today always, 08-29 because it is truncated, 08-28 skipped as complete
        self.assertEqual(sorted(pulled), ["2026-08-29", "2026-08-30"])
        self.assertEqual(res["days_pulled"], 2)
        self.assertEqual(res["days_skipped"], 1)


class CompleteDaysQueryTests(unittest.TestCase):
    """The resumable backfill asks the DB for the days worth skipping."""

    def setUp(self):
        self._real_rows = backfill._rows

    def tearDown(self):
        backfill._rows = self._real_rows

    def test_only_untruncated_days_come_back_as_held(self):
        captured = {}

        def fake_rows(sql, params=None):
            captured["sql"] = sql
            captured["params"] = params
            return [{"d": dt.date(2026, 8, 30)}]

        backfill._rows = fake_rows
        have = backfill._complete_days("SN1", dt.date(2026, 8, 28), dt.date(2026, 8, 31))

        self.assertEqual(have, {dt.date(2026, 8, 30)})
        self.assertEqual(captured["params"], ["SN1", "2026-08-28", "2026-08-31"])
        # the damage window must be excluded, not selected
        self.assertIn("not (lo >= time '06:00' and hi < time '18:00')", captured["sql"])

    def test_dates_arriving_as_strings_are_normalised(self):
        backfill._rows = lambda sql, params=None: [{"d": "2026-08-30"}]

        self.assertEqual(
            backfill._complete_days("SN1", dt.date(2026, 8, 28), dt.date(2026, 8, 31)),
            {dt.date(2026, 8, 30)})

    def test_the_http_proxy_timestamp_form_is_normalised(self):
        """The direct backend returns real dates; the proxy renders them as
        '2026-08-30T00:00:00.000Z'. Failing to parse that made every day look
        damaged and re-pulled the whole window."""
        backfill._rows = lambda sql, params=None: [{"d": "2026-08-30T00:00:00.000Z"}]

        self.assertEqual(
            backfill._complete_days("SN1", dt.date(2026, 8, 28), dt.date(2026, 8, 31)),
            {dt.date(2026, 8, 30)})



class RepairDeviceTests(unittest.TestCase):
    """The write path repair_history runs once per device — the dry run skips it."""

    def setUp(self):
        import repair_history
        self.rh = repair_history
        self._real = (repair_history.backfill._complete_days,
                      repair_history.fetcher._completed_day_rows,
                      repair_history.fetcher._upsert_readings,
                      repair_history.portal_daily.sync_device)

    def tearDown(self):
        (self.rh.backfill._complete_days, self.rh.fetcher._completed_day_rows,
         self.rh.fetcher._upsert_readings, self.rh.portal_daily.sync_device) = self._real

    def _wire(self, complete=(), day_rows=None, portal=3, sync_raises=None):
        pulled = []
        self.rh.backfill._complete_days = lambda sn, s, e: set(complete)
        def rows(client, sn, day):
            pulled.append(day)
            return day_rows if day_rows is not None else [{"datetime": f"{day} 12:00:00"}]
        self.rh.fetcher._completed_day_rows = rows
        self.rh.fetcher._upsert_readings = lambda sn, r: len(r)
        def sync(client, sn, days):
            if sync_raises:
                raise sync_raises
            return portal
        self.rh.portal_daily.sync_device = sync
        return pulled

    def _run(self, **kw):
        counts = self.rh._Counts()
        pulled = self._wire(**kw)
        self.rh._repair_device(None, "SN1", dt.date(2026, 8, 29), dt.date(2026, 8, 31),
                               3, counts, dry_run=False, daily_only=False)
        return counts, pulled

    def test_repairs_damaged_days_and_syncs_the_daily_totals(self):
        counts, pulled = self._run(complete={dt.date(2026, 8, 31)})

        self.assertEqual(pulled, ["2026-08-29", "2026-08-30"])
        self.assertEqual((counts.repaired, counts.skipped), (2, 1))
        self.assertEqual((counts.rows, counts.portal_days, counts.errors), (2, 3, 0))

    def test_daily_only_pulls_no_days_but_still_syncs_totals(self):
        counts = self.rh._Counts()
        pulled = self._wire()
        self.rh._repair_device(None, "SN1", dt.date(2026, 8, 29), dt.date(2026, 8, 31),
                               3, counts, dry_run=False, daily_only=True)

        self.assertEqual(pulled, [])
        self.assertEqual((counts.repaired, counts.rows), (0, 0))
        self.assertEqual(counts.portal_days, 3)

    def test_an_empty_day_from_saj_is_counted_but_writes_nothing(self):
        counts, pulled = self._run(day_rows=[])

        self.assertEqual(counts.repaired, 3)
        self.assertEqual(counts.rows, 0)
        self.assertEqual(counts.errors, 0)

    def test_a_portal_failure_is_recorded_not_raised(self):
        counts, _ = self._run(sync_raises=RuntimeError("portal down"))

        self.assertEqual(counts.errors, 1)
        self.assertEqual(counts.repaired, 3)   # the 5-min repair still landed


class UnreadableDeviceTests(unittest.TestCase):
    """SAJ 10003 means the whole device is denied — stop, don't retry per day."""

    def setUp(self):
        import repair_history
        from saj_api import SajError
        self.rh, self.SajError = repair_history, SajError
        self._real = (repair_history.backfill._complete_days,
                      repair_history.fetcher._completed_day_rows,
                      repair_history.portal_daily.sync_device)

    def tearDown(self):
        (self.rh.backfill._complete_days, self.rh.fetcher._completed_day_rows,
         self.rh.portal_daily.sync_device) = self._real

    def test_a_denied_device_costs_one_call_not_one_per_day(self):
        calls = []

        def denied(client, sn, day):
            calls.append(day)
            raise self.SajError(10003, "You do not have permission to perform this operation!")

        self.rh.backfill._complete_days = lambda sn, s, e: set()
        self.rh.fetcher._completed_day_rows = denied
        self.rh.portal_daily.sync_device = lambda *a: self.fail("must not be called")

        counts = self.rh._Counts()
        self.rh._repair_device(None, "SN1", dt.date(2026, 8, 18), dt.date(2026, 8, 31),
                               14, counts, dry_run=False, daily_only=False)

        self.assertEqual(len(calls), 1)          # not 14
        self.assertEqual(counts.unreadable, 1)
        self.assertEqual(counts.errors, 0)       # denied is a state, not a failure

    def test_an_ordinary_failure_still_tries_the_remaining_days(self):
        calls = []

        def flaky(client, sn, day):
            calls.append(day)
            raise RuntimeError("transient")

        self.rh.backfill._complete_days = lambda sn, s, e: set()
        self.rh.fetcher._completed_day_rows = flaky
        self.rh.portal_daily.sync_device = lambda *a: 0

        counts = self.rh._Counts()
        self.rh._repair_device(None, "SN1", dt.date(2026, 8, 29), dt.date(2026, 8, 31),
                               3, counts, dry_run=False, daily_only=False)

        self.assertEqual(len(calls), 3)
        self.assertEqual((counts.errors, counts.unreadable), (3, 0))


if __name__ == "__main__":
    unittest.main()
