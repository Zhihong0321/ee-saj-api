import threading
import unittest
from unittest.mock import MagicMock, patch

import auto_link
import main
import sync_customer_plants as catalog

SELCO = "JClands capital SDN BHD (Restaurant) - SELCO"
JCL = {"customer_id": "C1", "name": "JCLANDS CAPITAL SDN.BHD."}


def _plan(plant_name, customers, mappings=(), devices=None):
    devices = devices or [{"deviceSn": "D1", "plantUid": "P1"}]
    plan = catalog.build_plan([{"plantUid": "P1", "plantName": plant_name}],
                              devices, customers, [], list(mappings))
    auto_link.add_core_matches(plan, customers, list(mappings))
    return plan


class MatchingTests(unittest.TestCase):
    def test_real_company_plant_links_to_its_customer(self):
        plan = _plan(SELCO, [JCL])
        self.assertEqual(plan.plant_links, [("P1", "C1")])
        self.assertEqual(plan.device_maps, [("C1", "D1", "P1", "name_core", 0.9, False)])
        self.assertEqual(plan.unmatched_plants, [])

    def test_customer_suffix_is_ignored(self):
        plan = _plan("Chan Cheng Fatt",
                     [{"customer_id": "C1", "name": "CHAN CHENG FATT (ATAP)"}])
        self.assertEqual(plan.plant_links, [("P1", "C1")])

    def test_shorter_or_single_word_name_does_not_claim_a_plant(self):
        for customer, plant in (("Lim Ah", "Lim Ah Seng"), ("Chen", "Chen (Klang)"),
                                (None, None), ("", "(site)")):
            with self.subTest(customer=customer):
                plan = _plan(plant, [{"customer_id": "C1", "name": customer}])
                self.assertEqual(plan.plant_links, [])
                self.assertEqual(plan.unmatched_plants, ["P1"])

    def test_two_customers_are_left_for_review(self):
        plan = _plan(SELCO, [JCL, {"customer_id": "C2", "name": "JClands Capital Sdn Bhd (ATAP)"}])
        self.assertEqual(plan.plant_links, [])
        self.assertEqual(plan.ambiguous_plants, ["P1"])

    def test_device_owned_by_another_customer_is_a_conflict(self):
        plan = _plan(SELCO, [JCL], [{"customer_id": "C9", "device_sn": "D1"}])
        self.assertEqual(plan.plant_links, [])
        self.assertEqual(plan.conflict_plants, ["P1"])


class RunTests(unittest.TestCase):
    def test_writes_links_and_never_blanks_a_known_plant(self):
        client = MagicMock()
        client.list_plants.return_value = [{"plantUid": "P1", "plantName": SELCO}]
        client.list_inverters.return_value = [
            {"deviceSn": "D1", "plantUid": "P1"}, {"deviceSn": "D2", "plantUid": None}]
        with (patch.object(catalog, "load_database_state", return_value=([JCL], [], [])),
              patch.object(catalog, "apply_plan",
                           return_value={"plants_linked": 1, "device_maps_inserted": 1}) as apply,
              patch.object(auto_link.pg, "upsert") as upsert):
            out = auto_link.run(client, threading.Lock())
        self.assertTrue(out["ok"])
        self.assertEqual((out["plants_linked"], out["devices"]), (1, 2))
        self.assertEqual(apply.call_args.args[0].device_rows, [("D1", "P1")])
        upsert.assert_called_once_with("saj_device", ["device_sn", "plant_uid"],
                                       [("D2", None)], "device_sn")

    def test_failure_is_reported_and_releases_the_lock(self):
        client, lock = MagicMock(), threading.Lock()
        client.list_plants.side_effect = RuntimeError("SAJ down")
        out = auto_link.run(client, lock)
        self.assertEqual(out, {"ok": False, "error": "RuntimeError: SAJ down"})
        self.assertFalse(lock.locked())


class NightlySweepTests(unittest.TestCase):
    def _sweep(self, client):
        events = []
        real = auto_link.run

        def link(*args):
            events.append("link")
            return real(*args)

        def query(*_args):
            events.append("list devices")
            return {"rows": [{"device_sn": "D1"}]}

        with (patch.object(main, "_get_client", return_value=client),
              patch.object(main, "_sync_state", dict(main._sync_state, ok=0, err=0, rows=0, done=0)),
              patch.object(main.auto_link, "run", side_effect=link),
              patch.object(main.pg, "run", side_effect=query),
              patch.object(main.fetcher, "fetch_device", return_value={"rows_written": 7}),
              patch.object(main.monitor, "refresh", return_value={"ok": True}),
              patch.object(main.monitor, "collect_strings", return_value={"ok": True}),
              patch.object(main.retention, "enforce", return_value={}),
              patch.object(main.time, "sleep")):
            main._sync_all_worker(3, None)
            return events, dict(main._sync_state)

    def test_readings_still_sync_when_linking_fails(self):
        client = MagicMock()
        client.list_plants.side_effect = RuntimeError("SAJ down")
        events, state = self._sweep(client)
        self.assertEqual(events, ["link", "list devices"])
        self.assertFalse(state["linking"]["ok"])
        self.assertEqual((state["ok"], state["rows"]), (1, 7))


if __name__ == "__main__":
    unittest.main()
