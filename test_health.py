import datetime as dt
import unittest
from unittest.mock import patch

import fetcher as monitor_fetcher
import health
import monitor

AS_OF = dt.date(2026, 12, 20)
DAYS = [AS_OF - dt.timedelta(days=i) for i in range(104)]            # newest first
# A fleet-wide rainy fortnight: everyone at 55% for the last 14 days.
WEATHER = {d: (0.55 if i < 14 else 1.0 + (i % 5) * 0.05) for i, d in enumerate(DAYS)}


def inverter(size=40.0, factor=lambda i: 1.0, history=104):
    return {d: size * WEATHER[d] * factor(i) for i, d in enumerate(DAYS[:history])}


def run(**special):
    fleet = {f"ok{n}": inverter(20 + n) for n in range(30)}
    return health.analyse({**fleet, **special}, AS_OF)[1]


class AnalyseTests(unittest.TestCase):
    def test_bad_weather_for_everyone_flags_nobody(self):
        out = run()
        self.assertEqual({r["status"] for r in out.values()}, {"HEALTHY"})
        self.assertTrue(all(abs(r["change_pct"]) < 1 for r in out.values()))

    def test_lasting_drop_is_confirmed_with_its_start_date(self):
        r = run(x=inverter(factor=lambda i: 0.5 if i < 20 else 1.0))["x"]
        self.assertEqual((r["status"], r["change_pct"]), ("DROPPED", -50.0))
        self.assertEqual(r["since"], AS_OF - dt.timedelta(days=19))
        self.assertEqual(r["trend"].split(",")[-1], "50")

    def test_week_old_drop_is_only_possible(self):
        r = run(x=inverter(factor=lambda i: 0.5 if i < 7 else 1.0))["x"]
        self.assertEqual((r["status"], r["since"]), ("POSSIBLE_DROP", AS_OF - dt.timedelta(days=6)))

    def test_drop_under_the_limit_is_healthy(self):
        self.assertEqual(run(x=inverter(factor=lambda i: 0.75 if i < 20 else 1.0))["x"]["status"],
                         "HEALTHY")

    def test_outage_days_are_not_a_weak_system(self):
        r = run(x=inverter(factor=lambda i: 0.0 if i in (3, 5) else 1.0))["x"]
        self.assertEqual((r["status"], r["zero_days"], r["change_pct"]), ("INTERMITTENT", 2, 0.0))

    def test_three_dead_days_is_stopped_even_with_a_trickle(self):
        r = run(x=inverter(factor=lambda i: 0.01 if i < 3 else 1.0))["x"]
        self.assertEqual((r["status"], r["since"]), ("STOPPED", AS_OF - dt.timedelta(days=2)))

    def test_new_and_empty_inverters_are_not_judged(self):
        out = run(new=inverter(history=20), empty={}, nulls={AS_OF: None})
        self.assertEqual([out[k]["status"] for k in ("new", "empty", "nulls")],
                         ["NO_HISTORY", "NO_DATA", "NO_DATA"])

    def test_a_day_the_whole_fleet_is_missing_blames_nobody(self):
        fleet = {f"ok{n}": inverter(20 + n) for n in range(30)}
        for days in fleet.values():
            for i in (0, 1, 2):
                del days[DAYS[i]]
        out = health.analyse(fleet, AS_OF)[1]
        self.assertEqual({r["status"] for r in out.values()}, {"STOPPED"})  # nothing to go on
        for days in fleet.values():
            days[DAYS[0]] = 20.0 * WEATHER[DAYS[0]]
        self.assertNotIn("STOPPED", {r["status"] for r in health.analyse(fleet, AS_OF)[1].values()})

    def test_nothing_at_all_does_not_crash(self):
        self.assertEqual(health.analyse({}, AS_OF), ({}, {}))


def strings(dead_from=None, days=20, second=480.0):
    """Two inputs, 520 W and 480 W on a normal day; weather varies day to day."""
    out = {"Pow1": {}, "Pow2": {}}
    for i in range(days):
        d, sun = AS_OF - dt.timedelta(days=i), 0.4 + (i % 4) * 0.2
        out["Pow1"][d] = 520.0 * sun
        out["Pow2"][d] = (0.0 if dead_from is not None and i <= dead_from else second) * sun
    return out


class StringTests(unittest.TestCase):
    def test_weather_alone_moves_no_share(self):
        self.assertIsNone(health.analyse_strings(strings(), AS_OF))

    def test_dead_string_is_named_with_its_date(self):
        found = health.analyse_strings(strings(dead_from=9), AS_OF)
        self.assertEqual((found["string"], found["usual_pct"], found["now_pct"]), ("Pow2", 48, 0))
        self.assertEqual(found["since"], AS_OF - dt.timedelta(days=9))

    def test_unused_input_and_thin_history_are_ignored(self):
        self.assertIsNone(health.analyse_strings(strings(second=0.0), AS_OF))   # never used
        self.assertIsNone(health.analyse_strings(strings(dead_from=1, days=6), AS_OF))
        self.assertIsNone(health.analyse_strings({"Pow1": strings()["Pow1"]}, AS_OF))
        self.assertIsNone(health.analyse_strings({}, AS_OF))
        self.assertIsNone(health.analyse_strings({"Pow1": {AS_OF: None}, "Pow2": {}}, AS_OF))

    def test_note_and_chart_rows(self):
        note = monitor.string_note(health.analyse_strings(strings(dead_from=9), AS_OF))
        self.assertIn("input PV2 fell from about 48% of this inverter's power to 0% on 11 Dec", note)
        self.assertIsNone(monitor.string_note(None))
        rows = [{"strings": {"Pow1": 6.0, "Pow2": "4"}}, {"strings": {"Pow1": 12.0, "Pow2": None}},
                {"pac": 1}, None]
        self.assertEqual(monitor_fetcher.string_day_stats(rows),
                         {"Pow1": (12.0, 9.0, 2), "Pow2": (4.0, 4.0, 1)})

    def test_dropped_inverter_without_a_moving_string_still_gets_an_answer(self):
        silent = strings(second=0.0)                       # PV2 at zero on every day held
        seen = health.string_overview(silent, AS_OF)
        self.assertEqual((seen["silent"], seen["first"]), (["Pow2"], AS_OF - dt.timedelta(days=19)))
        note = monitor.dropped_string_note(seen, AS_OF - dt.timedelta(days=30))
        self.assertIn("input PV2 gave no power on any day we hold (from 1 Dec)", note)
        self.assertIsNone(monitor.dropped_string_note(seen, AS_OF - dt.timedelta(days=5)))
        together = monitor.dropped_string_note(health.string_overview(strings(), AS_OF), None)
        self.assertIn("all 2 inputs fell together", together)
        self.assertIsNone(health.string_overview(strings(days=4), AS_OF))
        self.assertIsNone(monitor.dropped_string_note(None, None))

    def test_saving_strings_never_raises(self):
        with patch.object(monitor_fetcher.pg, "upsert", side_effect=RuntimeError("no table")):
            self.assertEqual(monitor_fetcher.save_string_day("SN", "2026-12-20",
                                                             [{"strings": {"Pow1": 1}}]), 0)

    def test_collecting_history_survives_saj_errors(self):
        class Client:
            def generation_chart_day(self, sn, day):
                raise RuntimeError("SAJ down")
        with (patch.object(monitor, "ensure_schema"),
              patch.object(monitor, "_rows", side_effect=lambda sql, p=None:
                           [{"device_sn": "A"}] if "saj_device_health" in sql else [])):
            out = monitor.collect_strings(Client(), days=3, sleep=lambda s: None)
        self.assertEqual((out["ok"], out["inverters"], out["days_fetched"]), (True, 1, 0))
        with patch.object(monitor, "ensure_schema", side_effect=RuntimeError("db")):
            self.assertFalse(monitor.collect_strings(Client())["ok"])


class NearbyTests(unittest.TestCase):
    """40 plants in postcode 81100 get their own rainy fortnight; 60 elsewhere do not."""

    def setUp(self):
        rain = lambda i: 0.6 if i < 14 else 1.0
        self.daily = {f"near{n}": inverter(30, rain) for n in range(40)}
        self.daily |= {f"far{n}": inverter(30) for n in range(60)}
        self.place = {sn: (sn, "81100" if sn.startswith("near") else None) for sn in self.daily}

    def run_with(self, sn, series, postcode, plant=None):
        self.daily[sn], self.place[sn] = series, (plant or sn, postcode)
        return health.analyse(self.daily, AS_OF, self.place)[1]

    def test_local_rain_is_not_a_fault(self):
        alone = health.analyse(self.daily, AS_OF)[1]
        self.assertEqual(alone["near0"]["status"], "DROPPED")        # whole fleet: false flag
        out = health.analyse(self.daily, AS_OF, self.place)[1]["near0"]
        self.assertEqual((out["status"], out["limit_pct"]), ("HEALTHY", 20))
        self.assertEqual(out["compared_with"], "40 plants in postcode 81100")

    def test_smaller_fault_is_found_with_neighbours(self):
        weak = inverter(30, lambda i: (0.6 if i < 14 else 1.0) * (0.75 if i < 20 else 1.0))
        self.assertEqual(self.run_with("x", weak, "81100")["x"]["status"], "DROPPED")
        self.assertEqual(self.run_with("y", inverter(30, lambda i: 0.75 if i < 20 else 1.0), None)
                         ["y"]["status"], "HEALTHY")                  # fleet limit stays 30%

    def test_wider_area_then_fleet(self):
        out = self.run_with("d", inverter(), "81199")
        self.assertEqual(out["d"]["compared_with"], "41 plants in district 811")
        out = self.run_with("e", inverter(), "50000")
        self.assertEqual((out["e"]["compared_with"], out["e"]["limit_pct"]), ("the whole fleet", 30))

    def test_one_big_site_is_not_its_own_neighbourhood(self):
        for n in range(8):
            out = self.run_with(f"big{n}", inverter(), "50000", plant="BIG")
        self.assertEqual(out["big0"]["compared_with"], "the whole fleet")

    def test_expected_follows_the_local_weather(self):
        out = health.analyse(self.daily, AS_OF, self.place)[1]
        values = [float(v) for v in out["near0"]["expected"].split(",")]
        self.assertEqual(len(values), 30)
        self.assertAlmostEqual(values[-1], self.daily["near0"][AS_OF], places=1)


class LocationTests(unittest.TestCase):
    def test_postcode_is_read_from_text(self):
        self.assertEqual(monitor.find_postcodes("12345 Jalan Satu, 81100 Johor Bahru")[0], "81100")
        self.assertEqual(monitor.find_postcodes("tel 0123456789, lot 99999"), [])
        self.assertEqual(monitor.find_postcodes(None), [])

    def test_best_source_wins_and_disagreement_is_noted(self):
        plants = [{"plant_uid": "P1", "customer_id": "C1", "postcode": None, "address": "No 1, 81100 JB"},
                  {"plant_uid": "P2", "customer_id": "C2", "postcode": None, "address": "somewhere"}]
        forms = [{"linked_customer": "C1", "postcode": "86000"}]
        with (patch.object(monitor, "_rows", side_effect=lambda sql, p=None:
                           forms if "seda_registration" in sql else plants),
              patch.object(monitor.pg, "upsert") as upsert):
            monitor.refresh_locations("now")
        row, = upsert.call_args.args[2]
        self.assertEqual(row[:4], ("P1", "C1", "81100", "customer address"))
        self.assertIn("86000", row[4])


class RollUpTests(unittest.TestCase):
    def test_notes_say_what_was_seen(self):
        note = monitor.health_note
        since = AS_OF - dt.timedelta(days=4)
        self.assertIn("No output since 16 Dec (5 days)", note({"status": "STOPPED", "since": since}, AS_OF))
        self.assertIn("Running 47% below its own normal since 16 Dec",
                      note({"status": "DROPPED", "since": since, "change_pct": -47.2}, AS_OF))
        self.assertTrue(note({"status": "DROPPED", "since": since, "change_pct": -47.2}, AS_OF, 3, 1)
                        .startswith("1 of 3 inverters affected. Worst one: running 47%"))
        for status in health.STATUSES:
            self.assertTrue(note({"status": status}, AS_OF))

    def test_one_bad_inverter_marks_its_plant(self):
        rows = {"saj_device": [{"device_sn": "A", "plant_uid": "P1"},
                               {"device_sn": "B", "plant_uid": "P1"},
                               {"device_sn": "C", "plant_uid": None}]}
        daily = [{"device_sn": sn, "day": str(d), "kwh": k}
                 for sn, days in (("A", inverter()), ("B", inverter(factor=lambda i: 0.0 if i < 5 else 1.0)))
                 for d, k in days.items()]
        saved = {}
        with (patch.object(monitor, "_rows", side_effect=lambda sql, p=None:
                           rows["saj_device"] if "from saj_device" in sql else daily),
              patch.object(monitor.pg, "upsert",
                           side_effect=lambda t, c, r, *a: saved.setdefault(t, [dict(zip(c, x)) for x in r]))):
            self.assertEqual(monitor.refresh_health("now", AS_OF), 3)
        plant, = saved["saj_plant_performance"]
        self.assertEqual((plant["health_status"], plant["inverters"], plant["inverters_flagged"]),
                         ("STOPPED", 2, 1))
        self.assertIn("1 of 2 inverters affected", plant["health_note"])

    def test_string_evidence_flags_an_otherwise_healthy_inverter(self):
        daily = [{"device_sn": "A", "day": str(d), "kwh": k} for d, k in inverter().items()]
        found = [{"device_sn": "A", "string_key": key, "day": str(d), "mean_w": w}
                 for key, by_day in strings(dead_from=9).items() for d, w in by_day.items()]
        saved = {}

        def rows(sql, p=None):
            if "from saj_device" in sql:
                return [{"device_sn": "A", "plant_uid": "P1"}]
            return found if "saj_string_day" in sql else daily
        with (patch.object(monitor, "_rows", side_effect=rows),
              patch.object(monitor.pg, "upsert",
                           side_effect=lambda t, c, r, *a: saved.setdefault(t, [dict(zip(c, x)) for x in r]))):
            monitor.refresh_health("now", AS_OF)
        plant, = saved["saj_plant_performance"]
        self.assertEqual(plant["health_status"], "STRING_DOWN")
        self.assertTrue(plant["health_note"].startswith("Input PV2 fell from about 48%"))
        self.assertEqual(saved["saj_device_health"][0]["string_days"], 20)


if __name__ == "__main__":
    unittest.main()
