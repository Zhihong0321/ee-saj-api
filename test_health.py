import datetime as dt
import unittest
from unittest.mock import patch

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


if __name__ == "__main__":
    unittest.main()
