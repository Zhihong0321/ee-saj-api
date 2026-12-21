import datetime as dt
import unittest
from unittest.mock import patch

from monitor_page import PAGE

import main
import monitor

AS_OF = dt.date(2026, 12, 20)
PLANT = {"customer_id": "C1"}
SIZE = {"kwp": 7.44}


def days(kwh, count=5, end=AS_OF):
    return {end - dt.timedelta(days=i): kwh for i in range(count)}


def score(daily, plant=PLANT, size=SIZE, total=100):
    return monitor.score_plant(plant, size, total, daily, AS_OF)


def invoice(**kw):
    return {"invoice_id": 1, "invoice_qty": 12, "invoice_watt": 620, "package_qty": None,
            "package_watt": None, "paid_amount": "100", "total_amount": "100", **kw}


class ScoreTests(unittest.TestCase):
    def test_agreed_example_is_low(self):
        s = score(days(20))
        self.assertEqual((s["status"], s["best_sunpeak"], s["score"]), ("LOW", 2.688, 0.8146))

    def test_threshold_uses_the_best_day(self):
        size = {"kwp": 10}
        self.assertEqual(score(days(31.35), size=size)["status"], "OK")
        self.assertEqual(score(days(31.34), size=size)["status"], "LOW")
        self.assertEqual(score({**days(5), AS_OF: 40}, size=size)["status"], "OK")

    def test_best_day_older_than_the_window_does_not_count(self):
        old = {AS_OF - dt.timedelta(days=30): 99}
        self.assertEqual(score({**days(20), **old})["best_day_kwh"], 20)

    def test_three_dead_days_is_a_problem_two_is_not(self):
        self.assertEqual(score(days(30, end=AS_OF - dt.timedelta(days=3)))["status"], "PROBLEM")
        self.assertEqual(score(days(30, end=AS_OF - dt.timedelta(days=2)))["status"], "OK")
        self.assertEqual(score({**days(0, 3), **days(30, end=AS_OF - dt.timedelta(days=3))})["status"],
                         "PROBLEM")

    def test_more_than_14_days_are_needed(self):
        self.assertEqual(score(days(20), total=14)["status"], "NOT_ENOUGH_DATA")
        self.assertEqual(score(days(20), total=15)["status"], "LOW")

    def test_unscorable_plants_say_why(self):
        self.assertEqual(score(days(20), plant={"customer_id": None}, size={})["status"], "NOT_LINKED")
        s = score(days(20), size={"kwp": None, "reason": "no invoice"})
        self.assertEqual((s["status"], s["note"]), ("NO_SYSTEM_SIZE", "no invoice"))

    def test_impossible_output_is_labelled_not_hidden(self):
        s = score(days(80))
        self.assertEqual(s["status"], "OK")
        self.assertIn("unconfirmed", s["note"])

    def test_sync_outage_does_not_move_the_fleet_day(self):
        fleet = {**days(1000, 10, dt.date(2026, 12, 15)), dt.date(2026, 12, 18): 3}
        self.assertEqual(monitor.fleet_as_of(fleet, dt.date(2026, 12, 21)), dt.date(2026, 12, 15))
        self.assertIsNone(monitor.fleet_as_of({}, AS_OF))


class SizeTests(unittest.TestCase):
    def test_quantity_times_wattage(self):
        self.assertEqual(monitor.pick_size([invoice()], 1)["kwp"], 7.44)

    def test_package_fills_gaps_and_an_inverter_is_not_a_panel(self):
        gap = {"invoice_qty": None, "invoice_watt": "NaN", "package_qty": 10}
        self.assertEqual(monitor.pick_size([invoice(**gap, package_watt=590)], 1)["kwp"], 5.9)
        self.assertIn("reason", monitor.pick_size([invoice(**gap, package_watt=7000)], 1))

    def test_fully_paid_invoice_beats_a_deposit(self):
        got = monitor.pick_size([invoice(paid_amount=5, invoice_qty=30), invoice()], 1)
        self.assertEqual(got["panel_qty"], 12)

    def test_unclear_sizes_give_a_reason(self):
        for invoices, plants in (([], 1), ([invoice(), invoice()], 1), ([invoice()], 2)):
            self.assertTrue(monitor.pick_size(invoices, plants)["reason"])

    def _refresh(self, invoices, saved):
        def rows(sql, params=None):
            if "from invoice" in sql:
                return invoices
            if "saj_plant_size" in sql:
                return saved
            return [{"plant_uid": "P1", "customer_id": "C1"}]
        with (patch.object(monitor, "_rows", side_effect=rows),
              patch.object(monitor.pg, "upsert") as upsert):
            monitor.refresh_sizes("now")
        return upsert.call_args.args[2]

    def test_saved_size_survives_a_missing_invoice(self):
        self.assertEqual(self._refresh([], [{"plant_uid": "P1", "customer_id": "C1", "kwp": 7}]), [])
        relinked = self._refresh([], [{"plant_uid": "P1", "customer_id": "C2", "kwp": 7}])
        self.assertIsNone(relinked[0][2])


class MomentTests(unittest.TestCase):
    def test_share_of_system_size_and_inverter_limit(self):
        row = monitor.moment_row("P1", 7.44, {"at": "t", "w": 5060}, 5)
        self.assertEqual(row, ("P1", "t", 5.06, 68.0, 5, True))
        self.assertFalse(monitor.moment_row("P1", 28.32, {"at": "t", "w": 6000}, 25)[5])

    def test_missing_parts_leave_blanks(self):
        self.assertEqual(monitor.moment_row("P1", None, {}, None), ("P1",) + (None,) * 5)
        self.assertEqual(monitor.moment_row("P1", None, {"at": "t", "w": "900"}, None),
                         ("P1", "t", 0.9, None, None, None))

    def test_every_plant_is_written_in_batches(self):
        blank = dict.fromkeys(monitor._PERF_COLS)
        rows = [tuple({**blank, "plant_uid": str(i), "as_of": "2026-12-20"}.values())
                for i in range(monitor.MOMENT_BATCH + 1)]
        with (patch.object(monitor, "_rows", return_value=[]) as read,
              patch.object(monitor.pg, "upsert", side_effect=lambda t, c, r, *a: len(r))):
            self.assertEqual(monitor.refresh_moments(rows), len(rows))
        self.assertEqual(read.call_args.args[1][1:],
                         ["2026-11-21T00:00:00+08:00", "2026-12-21T00:00:00+08:00"])


class DailyReportTests(unittest.TestCase):
    def test_bands_split_on_their_edges(self):
        for kw, band in ((11, "full"), (10, "full"), (9.99, "90"), (9, "90"), (8.99, "80"),
                         (8, "80"), (7.99, "70"), (7, "70"), (6.99, "below_70"), (0.1, "below_70")):
            with self.subTest(kw=kw):
                self.assertEqual(monitor.rating_band({"inverter_kw": 10, "best_moment_kw": kw})[0], band)
        self.assertEqual(monitor.rating_band({"best_moment_kw": 5})[0], "not_recorded")
        self.assertEqual(monitor.rating_band({"inverter_kw": 10})[0], "no_readings")

    def test_every_plant_is_counted_once(self):
        plants = [{"plant_uid": str(n), "days_with_data": n, "customer_id": c, "inverter_kw": 10,
                   "best_moment_kw": 9, "as_of": "2026-12-20"}
                  for n, c in ((300, "C1"), (30, "C1"), (29, None), (7, "C2"), (6, "C3"), (None, "C4"))]
        with patch.object(monitor, "report", return_value={"plants": plants}):
            r = monitor.daily_report()
        self.assertEqual([(g["plants"], g["customers"], g["bands"]["90"]) for g in r["groups"]],
                         [(2, 1, 2), (2, 1, 2)])
        self.assertEqual((r["under_7_days"], len(r["plants"])), (2, 6))
        self.assertEqual((r["new_plants"]["new"], r["new_plants"]["customers"]),
                         ({"some": 1, "none": 1}, 2))
        for g in r["groups"]:
            self.assertEqual(sum(g["scores"].values()), g["plants"])
        self.assertEqual((r["period_start"], r["period_end"]), ("2026-11-21", "2026-12-20"))

    def test_page_states_the_rule_the_code_uses(self):
        self.assertIn("&divide; 3.3, our standard", PAGE)
        self.assertIn(f"{monitor.STANDARD_SUNPEAK * monitor.LOW_BELOW:.3f} sun peak", PAGE)
        self.assertEqual((monitor.STANDARD_SUNPEAK, monitor.LOW_BELOW, monitor.WINDOW_DAYS),
                         (3.3, 0.95, 30))
        self.assertEqual({k for k, _ in monitor.SCORE_LABELS}, set(monitor.STATUSES))

    def test_every_help_button_has_its_explanation(self):
        import re
        for key in set(re.findall(r'data-help="(\w+)"', PAGE)) | {"bars"}:
            self.assertIn(f'<template id="h-{key}" data-title=', PAGE)
        for status in monitor.health.STATUSES:
            self.assertIn(f"{status}: [", PAGE)

    def test_no_saved_rows_yet_still_gives_a_report(self):
        with patch.object(monitor, "report", return_value={"plants": []}):
            self.assertEqual(monitor.daily_report()["groups"][0]["plants"], 0)


class PlantDetailTests(unittest.TestCase):
    def rows(self, sql, params=None):
        if "saj_plant_performance" in sql:
            return [{"as_of": "2026-12-20"}]
        if "saj_string_day" in sql:
            return [{"device_sn": "A", "string_key": k, "day": "2026-12-20", "w": w}
                    for k, w in (("Pow2", 100), ("Pow1", 300))]
        if "saj_daily_energy" in sql:
            return [{"day": "2026-12-20", "kwh": 12.3}]
        return [{"device_sn": "A", "model": "R6", "rated_kw": 8, "status": "DROPPED",
                 "change_pct": -47.1, "since": "2026-12-02", "normal_kwh": 40,
                 "expected": "," * 28 + "31.5,20.0", "health_as_of": "2026-12-20"}]

    def test_daily_expected_and_string_shares(self):
        with patch.object(monitor, "_rows", side_effect=self.rows):
            d = monitor.plant_detail("P1")
        self.assertEqual((len(d["daily"]), d["period_start"]), (30, "2026-11-21"))
        self.assertEqual(d["daily"][-1], {"day": "2026-12-20", "kwh": 12.3, "expected": 20.0})
        self.assertEqual(d["daily"][0], {"day": "2026-11-21", "kwh": None, "expected": None})
        inverter, = d["inverters"]
        self.assertIn("Running 47% below its own normal since 2 Dec", inverter["note"])
        self.assertEqual([(s["name"], s["share_pct"][-1]) for s in inverter["strings"]],
                         [("PV1", 75), ("PV2", 25)])
        self.assertEqual(d["missing"], [])

    def test_a_part_that_fails_is_named_and_the_rest_returned(self):
        def rows(sql, params=None):
            if "saj_string_day" in sql:
                raise RuntimeError("no table")
            return self.rows(sql)
        with patch.object(monitor, "_rows", side_effect=rows):
            d = monitor.plant_detail("P1")
        self.assertEqual(d["missing"], ["strings"])
        self.assertEqual(d["daily"][-1]["kwh"], 12.3)
        with patch.object(monitor, "_rows", side_effect=RuntimeError("db down")):
            self.assertEqual(len(monitor.plant_detail("P1")["daily"]), 30)

    def test_it_needs_the_token(self):
        with patch.object(main, "TRIGGER_TOKEN", "right"):
            with self.assertRaises(main.HTTPException):
                main.monitor_plant("P1", token=None, x_trigger_token="wrong")


class GuideTests(unittest.TestCase):
    def test_guide_is_served_and_states_the_current_limits(self):
        page = main.monitor_guide().body.decode("utf-8")
        near, fleet = (f"{round(x * 100)}%" for x in (monitor.health.DROP_NEARBY, monitor.health.DROP))
        self.assertIn(f"from {near} with nearby plants to compare, {fleet} without", page)
        self.assertIn(f"低 {near} 或以上（附近没有足够电站时为 {fleet}）", page)
        self.assertIn(f"at least {monitor.health.MIN_NEIGHBOURS} plants to compare", page)

    def test_every_page_has_the_same_menu(self):
        import menu
        pages = {"/monitor": main.monitor_page, "/monitor/guide": main.monitor_guide,
                 "/fast": main.fast_sync_page, "/backfill": main.backfill_page,
                 "/accounts": main.accounts_page}
        self.assertEqual(set(pages), {path for path, _ in menu.ITEMS})
        for path, page in pages.items():
            html = page().body.decode("utf-8")
            for target, name in menu.ITEMS:
                self.assertIn(f'<a href="{target}"', html)
            self.assertIn(f'<a href="{path}" aria-current=page>', html)

    def test_main_address_opens_the_report_for_people(self):
        self.assertEqual(main.home("text/html,*/*").headers["location"], "/monitor")
        self.assertTrue(main.home("*/*")["ok"])
        self.assertTrue(main.home(None)["ok"])

    def test_missing_guide_file_does_not_raise(self):
        with patch.object(main.os.path, "abspath", return_value="/nowhere/main.py"):
            self.assertEqual(main.monitor_guide().status_code, 503)


class ReportAccessTests(unittest.TestCase):
    def test_totals_are_open_and_names_need_the_token(self):
        report = {"groups": [{"plants": 3}], "plants": [{"customer_name": "Ah Seng"}]}
        with (patch.object(main, "TRIGGER_TOKEN", "right"),
              patch.object(main.monitor, "daily_report", return_value=report)):
            for token in (None, "wrong"):
                out = main.monitor_report(token=token, x_trigger_token=None)
                self.assertEqual(out["groups"], report["groups"])
                self.assertNotIn("Ah Seng", str(out))
                self.assertTrue(out["names_locked"])
            out = main.monitor_report(token=None, x_trigger_token="right")
        self.assertEqual((out["names_locked"], len(out["plants"])), (False, 1))


class RefreshTests(unittest.TestCase):
    def test_moment_failure_keeps_the_scores(self):
        with (patch.object(monitor, "ensure_schema"),
              patch.object(monitor, "refresh_sizes", return_value=1),
              patch.object(monitor, "compute", return_value=[("P1",)]),
              patch.object(monitor, "refresh_moments", side_effect=RuntimeError("slow")),
              patch.object(monitor, "refresh_health", return_value=1),
              patch.object(monitor.pg, "upsert", return_value=1)):
            out = monitor.refresh()
        self.assertEqual((out["plants_scored"], len(out["errors"])), (1, 1))

    def test_queries_survive_the_production_driver(self):
        # psycopg2 reads a bare % as a placeholder; the HTTP proxy does not, so
        # only production fails. Render every statement the way it does.
        seen = []

        def run(sql, params=None):
            text, values = monitor.pg._to_psycopg(sql, params)
            seen.append(text % tuple(values))
            if "from saj_plant p left join customer" in sql:
                return {"rows": [{"plant_uid": "P1"}]}
            return {"rows": []}
        with patch.object(monitor.pg, "run", side_effect=run):
            self.assertEqual(monitor.refresh()["errors"], [])
            monitor.daily_report()
        self.assertTrue(any("saj_fleet_day" in s for s in seen))
        with patch.object(monitor.pg, "run", side_effect=run):
            monitor.report()
            monitor.plant_detail("P1")
        self.assertTrue(any("ac_power_w" in s for s in seen))

    def test_size_failure_still_scores_every_plant(self):
        with (patch.object(monitor, "ensure_schema"),
              patch.object(monitor, "refresh_sizes", side_effect=RuntimeError("no invoice table")),
              patch.object(monitor, "compute", return_value=[("P1",), ("P2",)]),
              patch.object(monitor, "refresh_moments", return_value=2),
              patch.object(monitor, "refresh_health", side_effect=RuntimeError("no table")),
              patch.object(monitor.pg, "upsert", side_effect=lambda t, c, rows, *a: len(rows))):
            out = monitor.refresh()
        self.assertFalse(out["ok"])
        self.assertEqual((out["plants_scored"], len(out["errors"])), (2, 2))

    def test_database_down_is_reported_not_raised(self):
        with patch.object(monitor.pg, "run", return_value={"error": "x"}):
            out = monitor.refresh()
        self.assertEqual(len(out["errors"]), 3)  # sizes, scores, health

    def test_report_counts_everything_and_filters(self):
        rows = [{"status": s, "score": n, "plant_uid": str(n)}
                for n, s in enumerate(["OK", "LOW", "PROBLEM", "LOW"])]
        with patch.object(monitor, "_rows", return_value=rows):
            full, low = monitor.report(), monitor.report("low")
        self.assertEqual([r["status"] for r in full["plants"]], ["PROBLEM", "LOW", "LOW", "OK"])
        self.assertEqual((low["count"], low["counts"]["OK"]), (2, 1))


if __name__ == "__main__":
    unittest.main()
