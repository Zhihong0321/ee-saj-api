import datetime as dt
import unittest
from unittest.mock import patch

try:  # httpx is only present transitively; skip rather than break the suite
    from fastapi.testclient import TestClient
except Exception:  # noqa: BLE001
    TestClient = None

import fetcher
import main


def _catalog(rows):
    """Stand-in for pg.run over the customer LEFT JOIN saj_plant search query."""
    def fake(_sql, params=None):
        return {"rows": rows}
    return fake


# catalog rows as the search query returns them: one row per (customer, plant)
CATALOG = [
    {"customer_id": "C1", "customer_name": "Ah Seng",
     "plant_uid": "P1", "plant_name": "Ah Seng (Taman Molek) - SELCO"},
    {"customer_id": "C1", "customer_name": "Ah Seng",
     "plant_uid": "P2", "plant_name": "Ah Seng (Skudai) - SELCO"},
    {"customer_id": "C2", "customer_name": "Ah Seng Trading",
     "plant_uid": None, "plant_name": None},
    {"customer_id": "C3", "customer_name": "Chan Brothers",
     "plant_uid": "P3", "plant_name": "Chan Brothers (JB) - SELCO"},
    {"customer_id": "C4", "customer_name": "Tee Bong Tsong",
     "plant_uid": "P4", "plant_name": "Tee Bong Tsong Holding (Pasir Gudang) - SELCO"},
]

# saj_daily_energy rows (day, kwh) as pg.run returns them
DAILY = [
    {"day": "2026-09-01", "kwh": 10.0},
    {"day": "2026-09-06", "kwh": 20.0},
    {"day": "2026-09-07", "kwh": 5.5},
]


@unittest.skipUnless(TestClient is not None, "fastapi.testclient unavailable")
class CustomerSearchTests(unittest.TestCase):
    def setUp(self):
        # No context manager: startup events would try to resume a backfill.
        self.client = TestClient(main.app)

    def test_exact_name_returns_customers_with_their_plants(self):
        with patch.object(main.pg, "run", _catalog(CATALOG)):
            r = self.client.get("/customers/search?name=Ah%20Seng")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["query"], "Ah Seng")
        # Exact match wins outright: "Ah Seng Trading" does not answer to it.
        self.assertEqual(data["total"], 1)
        m = data["matched"][0]
        self.assertEqual(m["customer_id"], "C1")
        self.assertEqual(m["customer_name"], "Ah Seng")
        self.assertEqual(m["matched_by"], "by_customer_name")
        self.assertEqual(m["plant_count"], 2)
        self.assertEqual([p["plant_uid"] for p in m["plants"]], ["P1", "P2"])
        self.assertEqual(m["plants"][0]["plant_name"], "Ah Seng (Taman Molek) - SELCO")

    def test_an_exact_longer_name_is_no_match_for_its_prefix(self):
        with patch.object(main.pg, "run", _catalog(CATALOG)):
            r = self.client.get("/customers/search?name=Ah%20Seng%20Trading")
        self.assertEqual(r.json()["total"], 1)
        self.assertEqual(r.json()["matched"][0]["customer_id"], "C2")

    def test_a_single_word_still_matches_as_a_whole_word(self):
        with patch.object(main.pg, "run", _catalog(CATALOG)):
            r = self.client.get("/customers/search?name=Tee")
        data = r.json()
        self.assertEqual(data["total"], 1)  # "tee" is a whole word of "Tee Bong Tsong"
        self.assertEqual(data["matched"][0]["customer_id"], "C4")

    def test_word_subset_finds_plant_prefix_names(self):
        # "Holding" only exists in the plant title — the plant pass finds it
        # and reports it under the plant's linked customer.
        with patch.object(main.pg, "run", _catalog(CATALOG)):
            r = self.client.get(
                "/customers/search?name=Tee%20Bong%20Tsong%20Holding")
        data = r.json()
        self.assertEqual(data["total"], 1)
        m = data["matched"][0]
        self.assertEqual(m["customer_id"], "C4")
        self.assertEqual(m["matched_by"], "by_plant_name")
        self.assertEqual(m["plants"][0]["plant_uid"], "P4")

    def test_ambiguous_name_returns_both_customers_and_the_limit_caps_them(self):
        with patch.object(main.pg, "run", _catalog(CATALOG)):
            full = self.client.get("/customers/search?name=Seng")
            capped = self.client.get("/customers/search?name=Seng&limit=1")
        self.assertEqual(full.json()["total"], 2)  # Ah Seng + Ah Seng Trading
        ids = {m["customer_id"] for m in full.json()["matched"]}
        self.assertEqual(ids, {"C1", "C2"})
        self.assertEqual(len(capped.json()["matched"]), 1)  # capped list...
        self.assertEqual(capped.json()["total"], 2)         # ...full count

    def test_no_match_is_an_empty_list_not_an_error(self):
        with patch.object(main.pg, "run", _catalog(CATALOG)):
            r = self.client.get("/customers/search?name=Nobody")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"query": "Nobody", "matched": [], "total": 0})

    def test_search_requires_a_name(self):
        r = self.client.get("/customers/search")
        self.assertEqual(r.status_code, 422)


@unittest.skipUnless(TestClient is not None, "fastapi.testclient unavailable")
class PlantGenerationTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)
        self._today_patcher = patch.object(main.fetcher, "_myt_today", return_value=dt.date(2026, 9, 7))
        self._today_patcher.start()

    def tearDown(self):
        self._today_patcher.stop()

    @staticmethod
    def _patch(daily=DAILY, sns=("D1", "D2")):
        def fake_between(_sns, start, end):
            s, e = start.isoformat(), end.isoformat()
            return [d for d in daily if s <= d["day"] <= e]
        return [
            patch.object(main.fetcher, "plant_sns", return_value=list(sns)),
            patch.object(main.fetcher, "daily_for_sns_between", side_effect=fake_between),
        ]

    def test_today_returns_a_single_day_window(self):
        p1, p2 = self._patch()
        with p1, p2:
            r = self.client.get("/plant/PU1/generation?period=today")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["period"], "today")
        self.assertEqual(data["period_start"], data["period_end"])
        self.assertEqual(data["total_kwh"], 5.5)
        self.assertEqual(data["device_count"], 2)

    def test_week_and_last2_cover_their_windows(self):
        p1, p2 = self._patch()
        with p1, p2:
            week = self.client.get("/plant/PU1/generation?period=week").json()
            last2 = self.client.get("/plant/PU1/generation?period=last2").json()
        self.assertEqual(week["total_kwh"], 35.5)
        self.assertEqual(len(week["daily"]), 3)
        self.assertEqual(last2["total_kwh"], 25.5)

    def test_month_is_month_to_date(self):
        p1, p2 = self._patch()
        with p1, p2:
            data = self.client.get("/plant/PU1/generation?period=month").json()
        self.assertEqual(data["period_start"].endswith("-01"), True)
        self.assertEqual(data["total_kwh"], 35.5)

    def test_yesterday_window_excludes_today(self):
        daily = [d for d in DAILY if d["day"] <= "2026-09-06"]
        p1, p2 = self._patch(daily=daily)
        with p1, p2:
            data = self.client.get("/plant/PU1/generation?period=yesterday").json()
        self.assertEqual(data["period_start"], data["period_end"])
        self.assertEqual(data["total_kwh"], 20.0)  # 06th only — 1-day window

    def test_an_unknown_period_is_a_400(self):
        r = self.client.get("/plant/PU1/generation?period=fortnight")
        self.assertEqual(r.status_code, 400)

    def test_unknown_plant_returns_empty_generation(self):
        p1, p2 = self._patch(daily=[], sns=[])
        with p1, p2:
            r = self.client.get("/plant/UNKNOWN/generation")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["daily"], [])
        self.assertEqual(data["total_kwh"], 0)

    def test_period_bounds_by_name(self):
        today = dt.date(2026, 9, 7)
        self.assertEqual(fetcher.period_bounds("today", today),
                         (today, today))
        self.assertEqual(fetcher.period_bounds("yesterday", today),
                         (dt.date(2026, 9, 6),) * 2)
        self.assertEqual(fetcher.period_bounds("last2", today),
                         (dt.date(2026, 9, 6), today))
        self.assertEqual(fetcher.period_bounds("week", today),
                         (dt.date(2026, 9, 1), today))
        self.assertEqual(fetcher.period_bounds("month", today),
                         (dt.date(2026, 9, 1), today))
        with self.assertRaises(ValueError):
            fetcher.period_bounds("fortnight", today)


if __name__ == "__main__":
    unittest.main()
