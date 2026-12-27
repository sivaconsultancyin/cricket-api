import unittest
from unittest.mock import patch

from app import main
from app.main import create_app


class SharedLiveScoreSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.client = create_app().test_client()
        self.match_id = 179250
        with main._live_score_snapshots_lock:
            main._live_score_snapshots.pop(self.match_id, None)
        with main._live_match_ids_lock:
            self.previous_live_ids = list(main._live_match_ids)
            main._live_match_ids[:] = [self.match_id]
        self.detail = (
            object(),
            {
                "title": "104th Match, Group D",
                "teams": ["South Zone PDC", "Coral Strikers Lakshadweep"],
                "status": "Coral Strikers Lakshadweep need 77 runs in 38 balls",
                "current_score": {
                    "team": "Coral Strikers Lakshadweep",
                    "runs": 12,
                    "wickets": 2,
                    "overs": 2.4,
                },
                "current_innings": 2,
                "run_rate": 4.5,
                "batting": [
                    {"name": "Sayyid Mohammed Junaid", "runs": 6, "balls": 9, "sr": 66.67},
                    {"name": "Mohammed Shambheel", "runs": 5, "balls": 6, "sr": 83.33},
                ],
                "bowling": [
                    {"name": "Sanjiv", "overs": 1.0, "runs": 6, "wickets": 0, "econ": 6.0},
                    {"name": "Satyam Dullay", "overs": 1.0, "runs": 4, "wickets": 0, "econ": 4.0},
                ],
            },
            None,
        )

    def tearDown(self):
        with main._live_score_snapshots_lock:
            main._live_score_snapshots.pop(self.match_id, None)
        with main._live_match_ids_lock:
            main._live_match_ids[:] = self.previous_live_ids

    @patch("app.main.fetch_match_detail")
    def test_first_cache_miss_is_shared_by_subsequent_routes(self, fetch_detail):
        fetch_detail.return_value = self.detail

        first = main.get_polled_match_detail(self.match_id)
        second = main.get_polled_match_detail(self.match_id)

        self.assertEqual(first[1]["current_score"]["overs"], 2.4)
        self.assertEqual(second[1]["current_score"]["overs"], 2.4)
        fetch_detail.assert_called_once_with(self.match_id, lightweight=True)

    @patch("app.main.fetch_match_detail")
    @patch("app.main.get_polled_match_detail")
    def test_legacy_endpoints_use_the_shared_snapshot(self, get_snapshot, fetch_detail):
        get_snapshot.return_value = self.detail
        fetch_detail.side_effect = AssertionError(
            "Legacy routes must not make independent provider requests"
        )

        score = self.client.get(f"/score?id={self.match_id}").get_json()
        live = self.client.get(f"/score/live?id={self.match_id}").get_json()

        self.assertIn("2.4)", score["livescore"])
        self.assertEqual(score["batterone"], "Sayyid Mohammed Junaid")
        self.assertEqual(live["livescore"]["current"], score["livescore"])
        self.assertEqual(live["livescore"]["bowler"], "Sanjiv")
        self.assertEqual(get_snapshot.call_count, 2)
        fetch_detail.assert_not_called()


if __name__ == "__main__":
    unittest.main()
