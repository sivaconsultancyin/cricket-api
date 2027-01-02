import unittest
from unittest.mock import patch

from app import main
import wsgi


class TerminalMatchPollingTests(unittest.TestCase):
    def setUp(self):
        self.live_ids = patch.object(main, "_live_match_ids", [123, 456])
        self.completed_ids = patch.object(main, "_completed_live_match_ids", set())
        self.live_ids.start()
        self.completed_ids.start()
        self.addCleanup(self.live_ids.stop)
        self.addCleanup(self.completed_ids.stop)

    def test_terminal_provider_status_removes_match_from_active_poller(self):
        self.assertTrue(main.is_terminal_match_snapshot({
            "status": "Match completed",
            "result": "Team A won by 5 wickets",
        }))

        self.assertTrue(main.mark_live_match_completed(123))

        self.assertEqual(main._live_match_ids, [456])
        self.assertIn(123, main._completed_live_match_ids)

    def test_discovery_cannot_readd_completed_match(self):
        main.mark_live_match_completed(123)

        wsgi._original_set_live_match_ids([123, 789])

        self.assertEqual(main._live_match_ids, [789])

    def test_non_terminal_live_status_is_not_treated_as_completed(self):
        self.assertFalse(main.is_terminal_match_snapshot({
            "status": "In Progress",
            "current_score": {"runs": 50, "wickets": 2},
        }))


if __name__ == "__main__":
    unittest.main()
