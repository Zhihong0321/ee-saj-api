import time
import unittest
from unittest.mock import patch

import string_history as sh

WORK = [("A", "2026-12-20"), ("A", "2026-12-19"), ("B", "2026-12-20")]


class Client:
    def __init__(self, fail=()):
        self.fail, self.calls = set(fail), []

    def generation_chart_day(self, sn, day):
        self.calls.append((sn, day))
        if (sn, day) in self.fail:
            raise RuntimeError("SAJ down")
        return [{"strings": {"Pow1": 5.0}}]


class StringHistoryTests(unittest.TestCase):
    def _run(self, client, pool=({"username": "spare"},), work=WORK, saved=1):
        with (patch.object(sh, "_remember") as remember,
              patch.object(sh, "missing_days", return_value=list(work)),
              patch.object(sh, "_pool", return_value=list(pool)),
              patch.object(sh.monitor, "ensure_schema"),
              patch.object(sh.monitor, "refresh") as refresh,
              patch.object(sh.fetcher, "save_string_day", return_value=saved)):
            self.assertEqual(sh.start(30, make_client=lambda a: client, pause=0)["status"], "started")
            for _ in range(200):
                if not sh.state["running"]:
                    break
                time.sleep(0.01)
        return remember, refresh

    def test_fetches_every_missing_day_then_rescoring(self):
        client = Client()
        remember, refresh = self._run(client)
        self.assertEqual(sorted(client.calls), sorted(WORK))
        self.assertEqual((sh.state["total"], sh.state["done"], sh.state["saved"], sh.state["errors"]),
                         (3, 3, 3, 0))
        refresh.assert_called_once()
        self.assertEqual([c.args[0] for c in remember.call_args_list], [True, False])

    def test_a_failed_day_is_counted_and_the_rest_still_run(self):
        self._run(Client(fail={WORK[1]}))
        self.assertEqual((sh.state["done"], sh.state["saved"], sh.state["errors"]), (3, 2, 1))
        self.assertIn("SAJ down", sh.state["last_error"])
        self.assertFalse(sh.state["running"])

    def test_no_account_or_no_work_ends_cleanly(self):
        self._run(Client(), pool=())
        self.assertIn("no SAJ account", sh.state["last_error"])
        self._run(Client(), work=())
        self.assertEqual((sh.state["total"], sh.state["running"], sh.state["last_error"]),
                         (0, False, None))

    def test_database_down_does_not_raise(self):
        with (patch.object(sh, "_remember"), patch.object(sh.monitor, "ensure_schema"),
              patch.object(sh, "missing_days", side_effect=RuntimeError("db down"))):
            sh.start(30, pause=0)
            for _ in range(200):
                if not sh.state["running"]:
                    break
                time.sleep(0.01)
        self.assertIn("db down", sh.state["last_error"])
        with patch.object(sh.pg, "run", return_value={"error": "x"}):
            sh._remember(True, 30)
            sh.resume_if_interrupted()

    def test_spare_accounts_are_preferred_over_the_primary(self):
        pool = [{"username": "main"}, {"username": "spare"}]
        with (patch.object(sh.accounts, "get_pool", return_value=pool),
              patch.object(sh.accounts, "get_primary", return_value={"username": "main"})):
            self.assertEqual(sh._pool(), [{"username": "spare"}])
        with (patch.object(sh.accounts, "get_pool", return_value=pool[:1]),
              patch.object(sh.accounts, "get_primary", return_value={"username": "main"})):
            self.assertEqual(sh._pool(), pool[:1])


if __name__ == "__main__":
    unittest.main()
