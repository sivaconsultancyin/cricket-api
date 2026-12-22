import unittest
from unittest.mock import patch

from app.main import create_app


class SeparateLiveAndScorecardEndpointTests(unittest.TestCase):
    def setUp(self):
        self.client = create_app().test_client()
        self.detail = (
            object(),
            {
                "title": "Karnataka vs Kerala",
                "teams": ["Karnataka", "Kerala"],
                "status": "Karnataka won by 6 wkts",
                "start_time": "2026-12-21T03:15:00+00:00",
                "current_score": {"team": "Karnataka", "runs": 225, "wickets": 4, "overs": 47.2},
                "current_innings": 2,
                "run_rate": 4.75,
                "scorecard_available": True,
                "scorecard_status": "available",
                "batting": [{"name": "Nikin Jose"}, {"name": "Mayank Agarwal"}, {"name": "Devdutt Padikkal"}],
                "bowling": [{"name": "Nikhil Muraleedharan"}, {"name": "Eden Apple Tom"}, {"name": "Akhil Scaria"}],
                "innings": [
                    {"innings_number": 1, "batting_team": "Kerala", "batting": [{"name": "Krishna Prasad"}]},
                    {"innings_number": 2, "batting_team": "Karnataka", "batting": [{"name": "Nikin Jose"}]},
                ],
                "extras": {"wides": 3, "leg_byes": 2},
                "fall_of_wickets": [{"batter": "Mayank Agarwal", "wicket": 1}],
            },
            None,
        )

    @patch("app.main.fetch_json")
    def test_graph_endpoint_returns_only_raw_cricbuzz_payloads(self, mock_fetch):
        mock_fetch.side_effect = [
            ({"overs": [{"over": 1, "runs": 8}]}, None),
            ([{"ballNbr": 1, "totalRuns": 1}], None),
            ([{"partnershipDataDTO": []}], None),
        ]
        response = self.client.get("/matches/165981/graphs?iid=2")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()["data"]
        self.assertEqual(data["source"], "cricbuzz")
        self.assertTrue(data["source_data_only"])
        self.assertEqual(data["graphs"]["overs"], {"overs": [{"over": 1, "runs": 8}]})
        self.assertEqual(data["graphs"]["balls"], [{"ballNbr": 1, "totalRuns": 1}])
        self.assertEqual(data["graphs"]["partnerships"], [{"partnershipDataDTO": []}])
        self.assertEqual(mock_fetch.call_count, 3)
        self.assertTrue(all(call.kwargs.get("allow_list") is True for call in mock_fetch.call_args_list))
        self.assertIn("/api/mcenter/v1/165981/oversGraph", mock_fetch.call_args_list[0].args[0])
        self.assertIn("/api/mcenter/v1/165981/ballsGraph?iid=2", mock_fetch.call_args_list[1].args[0])
        self.assertIn("/api/mcenter/v1/165981/partnershipGraph", mock_fetch.call_args_list[2].args[0])

    def test_graph_endpoint_rejects_invalid_innings_id(self):
        response = self.client.get("/matches/165981/graphs?iid=9")
        self.assertEqual(response.status_code, 400)

    @patch("app.main.get_polled_match_detail")
    def test_live_endpoint_returns_compact_summary_only(self, mock_detail):
        mock_detail.return_value = self.detail
        response = self.client.get("/matches/165981/live")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()["data"]
        self.assertEqual(data["current_score"]["runs"], 225)
        self.assertEqual(len(data["batting"]), 2)
        self.assertEqual(len(data["bowling"]), 2)
        self.assertNotIn("innings", data)
        self.assertNotIn("extras", data)
        self.assertNotIn("fall_of_wickets", data)
        self.assertNotIn("scorecard_available", data)

    @patch("app.main.get_polled_match_detail")
    def test_score_endpoint_returns_full_scorecard(self, mock_detail):
        mock_detail.return_value = self.detail
        response = self.client.get("/matches/165981/score")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()["data"]
        self.assertEqual(len(data["innings"]), 2)
        self.assertEqual(len(data["batting"]), 3)
        self.assertEqual(len(data["bowling"]), 3)
        self.assertEqual(data["extras"]["wides"], 3)
        self.assertEqual(data["fall_of_wickets"][0]["batter"], "Mayank Agarwal")
        self.assertTrue(data["scorecard_available"])


if __name__ == "__main__":
    unittest.main()
