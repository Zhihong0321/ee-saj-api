import unittest
from unittest.mock import MagicMock, patch

import sync_new_customer


class SyncNewCustomerTests(unittest.TestCase):
    def test_sync_new_customer_links_plants_and_fetches_day1_only(self):
        fake_client = MagicMock()
        fake_customer = {"customer_id": "C100", "name": "Solar User"}
        stored_plants = [{"plant_uid": "P100", "plant_name": "Solar User (Home)", "customer_id": None}]

        with patch("sync_new_customer.load_customers", return_value=[fake_customer]), \
             patch("sync_new_customer.load_plants", return_value=stored_plants), \
             patch("sync_new_customer.link_plants") as mock_link_plants, \
             patch("sync_new_customer.fetcher.plant_sns", return_value=["SN999"]), \
             patch("sync_new_customer.insert_device_maps") as mock_insert_maps, \
             patch("sync_new_customer.fetcher.fetch_device", return_value={"rows_written": 120, "latest": {"ts": "2026-10-29T12:00:00Z"}}) as mock_fetch:

            res = sync_new_customer.sync_new_customer(
                customer="Solar User",
                client=fake_client,
                refresh_catalog=False,
            )

            self.assertTrue(res["ok"])
            self.assertEqual(res["days_synced"], 1)

            # Verified plant was linked
            mock_link_plants.assert_called_once_with([("P100", "C100")])

            # Verified device mapping inserted
            mock_insert_maps.assert_called_once()
            args, _ = mock_insert_maps.call_args
            self.assertEqual(args[0][0][0], "C100")  # customer_id
            self.assertEqual(args[0][0][1], "SN999")  # device_sn
            self.assertEqual(args[0][0][2], "P100")   # plant_uid

            # STRICT CHECK: verify days=1 ONLY was requested
            mock_fetch.assert_called_once_with(fake_client, "SN999", days=1, force=True)

    def test_sync_unmapped_customers_iterates_all_unmapped(self):
        fake_client = MagicMock()
        unmapped = [
            {"customer_id": "C1", "name": "Customer One"},
            {"customer_id": "C2", "name": "Customer Two"},
        ]
        stored_plants = [
            {"plant_uid": "P1", "plant_name": "Customer One", "customer_id": None},
            {"plant_uid": "P2", "plant_name": "Customer Two", "customer_id": None},
        ]

        with patch("sync_new_customer.find_unmapped_customers", return_value=unmapped), \
             patch("sync_new_customer.load_plants", return_value=stored_plants), \
             patch("sync_new_customer.link_plants"), \
             patch("sync_new_customer.fetcher.plant_sns", side_effect=lambda uid: ["SN_" + uid]), \
             patch("sync_new_customer.insert_device_maps"), \
             patch("sync_new_customer.fetcher.fetch_device", return_value={"rows_written": 50, "latest": None}) as mock_fetch:

            res = sync_new_customer.sync_unmapped_customers(
                client=fake_client,
                refresh_catalog=False,
            )

            self.assertTrue(res["ok"])
            self.assertEqual(res["unmapped_found"], 2)
            self.assertEqual(res["synced_count"], 2)
            self.assertEqual(res["days_synced"], 1)

            # Both devices fetched with days=1
            self.assertEqual(mock_fetch.call_count, 2)
            for call in mock_fetch.call_args_list:
                _, kwargs = call
                self.assertEqual(kwargs.get("days"), 1)


if __name__ == "__main__":
    unittest.main()
