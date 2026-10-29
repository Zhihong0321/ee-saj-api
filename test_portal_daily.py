"""The portal's own daily kWh: parsing its month chart, and the month window.

Shapes here are the real ones, captured from
/api/v2/monitor/plant/chart/getCommonChartData with commonChartType=3
(the energy bar chart) and chartDateType=3 (MONTH).
"""
import datetime as dt
import unittest
from unittest.mock import Mock

import portal_daily
from saj_api import SajClient


def _chart(days, production, extra=None):
    y = [{"legendKey": "PV_PRODUCTION", "unit": "kWh", "dataList": production}]
    y.extend(extra or [])
    return {"showType": "bar", "totalEnergy": "",
            "xAxis": {"coordinateList": days, "baseCoordinateList": []},
            "yAxis": y}


class MonthChartParsingTests(unittest.TestCase):
    def test_reads_the_day_off_the_axis_not_the_index(self):
        """A device commissioned mid-month returns a SPARSE day axis.

        Real capture (HDT2103J2615E5A07894, 2026-08): the axis is
        ['5','18','19',...] with every series aligned to it index-for-index.
        Treating position i as day i+1 would file 51.67 kWh under the 3rd of the
        month instead of the 19th.
        """
        data = _chart(["5", "18", "19"], ["0.05", "4.61", "51.67"])

        rows = SajClient.daily_energy_from_month_chart(data, "2026-08")

        self.assertEqual(rows, [("2026-08-05", 0.05),
                                ("2026-08-18", 4.61),
                                ("2026-08-19", 51.67)])

    def test_full_month_days_are_zero_padded(self):
        data = _chart(["1", "9", "10", "31"], ["48.93", "48.81", "58.34", "62.53"])

        rows = SajClient.daily_energy_from_month_chart(data, "2026-08")

        self.assertEqual([day for day, _ in rows],
                         ["2026-08-01", "2026-08-09", "2026-08-10", "2026-08-31"])

    def test_picks_pv_production_out_of_the_other_series(self):
        """Hybrids also return CONSUMPTION / EXPORT / CHARGING — generation is
        PV_PRODUCTION alone, and it is not always the series we want by position."""
        data = _chart(["1"], ["48.93"], extra=[
            {"legendKey": "CONSUMPTION", "dataList": ["4.40"]},
            {"legendKey": "EXPORT_ENERGY", "dataList": ["41.62"]},
            {"legendKey": "CHARGING_ENERGY", "dataList": ["0.80"]},
        ])

        self.assertEqual(SajClient.daily_energy_from_month_chart(data, "2026-08"),
                         [("2026-08-01", 48.93)])

    def test_a_series_shorter_than_the_axis_stops_at_the_values(self):
        data = _chart(["1", "2", "3"], ["48.93", "68.94"])

        self.assertEqual(SajClient.daily_energy_from_month_chart(data, "2026-08"),
                         [("2026-08-01", 48.93), ("2026-08-02", 68.94)])

    def test_unusable_values_are_dropped_not_zeroed(self):
        """A dropped day falls back to the derived total; a zeroed one would
        report the inverter as having generated nothing."""
        data = _chart(["1", "2", "3"], ["48.93", "--", None])

        self.assertEqual(SajClient.daily_energy_from_month_chart(data, "2026-08"),
                         [("2026-08-01", 48.93)])

    def test_no_pv_production_series_yields_nothing(self):
        data = {"xAxis": {"coordinateList": ["1", "2"]},
                "yAxis": [{"legendKey": "CONSUMPTION", "dataList": ["4.40", "6.33"]}]}

        self.assertEqual(SajClient.daily_energy_from_month_chart(data, "2026-08"), [])

    def test_empty_response_yields_nothing(self):
        self.assertEqual(SajClient.daily_energy_from_month_chart({}, "2026-08"), [])


class MonthsBackTests(unittest.TestCase):
    def test_a_one_day_window_touches_only_this_month(self):
        self.assertEqual(portal_daily.months_back(1, dt.date(2026, 9, 15)),
                         ["2026-09"])

    def test_a_window_reaching_back_over_the_1st_includes_last_month(self):
        """Today=Sep 1 with days=3 covers Aug 30-31, which live in August's chart."""
        self.assertEqual(portal_daily.months_back(3, dt.date(2026, 9, 1)),
                         ["2026-08", "2026-09"])

    def test_months_come_back_oldest_first(self):
        """Later months are written last so an overlap settles on the newer pull."""
        self.assertEqual(portal_daily.months_back(120, dt.date(2026, 9, 1)),
                         ["2026-05", "2026-06", "2026-07", "2026-08", "2026-09"])

    def test_a_window_crossing_the_year_boundary(self):
        self.assertEqual(portal_daily.months_back(5, dt.date(2027, 1, 2)),
                         ["2026-12", "2027-01"])

    def test_zero_days_is_treated_as_today(self):
        self.assertEqual(portal_daily.months_back(0, dt.date(2026, 9, 15)),
                         ["2026-09"])


class SyncDeviceTests(unittest.TestCase):
    def test_every_touched_month_is_pulled_and_written(self):
        client = Mock()
        client.daily_energy_month.side_effect = [
            [("2026-08-30", 65.07), ("2026-08-31", 62.53)],
            [("2026-09-01", 11.81)],
        ]
        written = []

        original = portal_daily._upsert
        portal_daily._upsert = lambda sn, rows: written.append((sn, rows)) or len(rows)
        try:
            portal_daily._myt_today_original = portal_daily._myt_today
            portal_daily._myt_today = lambda: dt.date(2026, 9, 1)
            total = portal_daily.sync_device(client, "SN1", days=3)
        finally:
            portal_daily._upsert = original
            portal_daily._myt_today = portal_daily._myt_today_original

        self.assertEqual([c.args[1] for c in client.daily_energy_month.call_args_list],
                         ["2026-08", "2026-09"])
        self.assertEqual(total, 3)
        self.assertEqual(written[0][1], [("2026-08-30", 65.07), ("2026-08-31", 62.53)])


if __name__ == "__main__":
    unittest.main()
