import unittest
from unittest.mock import patch

from app import main
from app.main import create_app


class FinalResultLookupTests(unittest.TestCase):
    def setUp(self):
        self.client = create_app().test_client()
        with main._final_result_snapshots_lock:
            main._final_result_snapshots.clear()
            main._final_result_fetch_locks.clear()

    @patch("app.main.parse_cricbuzz_json")
    @patch("app.main.fetch_json")
    def test_completed_result_is_available_after_match_is_not_live(self, fetch_json, parse_score):
        match_id = 151657
        with main._live_match_ids_lock:
            previous = list(main._live_match_ids)
            main._live_match_ids[:] = []
        fetch_json.return_value = ({"matchHeader": {"matchId": match_id}}, None)
        parse_score.return_value = {
            "title": "India vs Sri Lanka",
            "teams": ["India", "Sri Lanka"],
            "status": "India won by 30 runs",
            "current_innings": 2,
            "innings": [
                {"innings_number": 1, "batting_team": "India", "runs": 191, "wickets": 8, "overs": 20.0, "extras": 7},
                {"innings_number": 2, "batting_team": "Sri Lanka", "runs": 161, "wickets": 7, "overs": 20.0, "extras": 5},
            ],
        }
        try:
            response = self.client.get(f"/matches/{match_id}/result")
        finally:
            with main._live_match_ids_lock:
                main._live_match_ids[:] = previous

        self.assertEqual(response.status_code, 200)
        data = response.get_json()["data"]
        self.assertEqual(data["status"], "India won by 30 runs")
        self.assertEqual(data["result"], "India won by 30 runs")
        self.assertEqual([item["runs"] for item in data["innings"]], [191, 161])
        self.assertTrue(data["final_result_only"])
        self.assertNotIn("ball_by_ball", data)
        self.assertNotIn("batting", data)
        fetch_json.assert_called_once()
        self.assertIn(f"/api/mcenter/scorecard/{match_id}", fetch_json.call_args.args[0])

    @patch("app.main.parse_cricbuzz_json")
    @patch("app.main.fetch_json")
    def test_result_lookup_cache_avoids_duplicate_provider_fetches(self, fetch_json, parse_score):
        match_id = 151657
        fetch_json.return_value = ({"matchHeader": {"matchId": match_id}}, None)
        parse_score.return_value = {
            "title": "India vs Sri Lanka", "teams": ["India", "Sri Lanka"],
            "status": "India won by 30 runs", "innings": [],
        }
        first = self.client.get(f"/matches/{match_id}/result")
        second = self.client.get(f"/matches/{match_id}/result")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        fetch_json.assert_called_once()

    @patch("app.main.fetch_json", return_value=(None, "http_404"))
    def test_missing_result_is_not_fabricated(self, fetch_json):
        response = self.client.get("/matches/151657/result")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.get_json()["error"]["code"], "RESULT_NOT_AVAILABLE")


if __name__ == "__main__":
    unittest.main()
