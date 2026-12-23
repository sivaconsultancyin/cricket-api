import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup

from app import data_recovery


class CricbuzzRecoveryTests(unittest.TestCase):
    def test_fills_only_missing_fields_and_preserves_primary_values(self):
        primary = {
            "match_id": 123,
            "title": "Alpha vs Beta",
            "current_score": {"team": "Alpha", "runs": 90, "wickets": 2, "overs": 10.0},
            "batting": [{"name": "Batter A", "runs": 40}],
        }
        fallback = {
            "title": "Wrong fallback title",
            "current_score": {"runs": 91, "overs": 10.1},
            "batting": [{"name": "Batter A", "balls": 25}, {"name": "Batter B", "runs": 20}],
            "bowling": [{"name": "Bowler A", "wickets": 1}],
            "run_rate": 9.0,
        }
        merged = data_recovery._merge_match(primary, fallback)
        self.assertEqual(merged["title"], "Alpha vs Beta")
        self.assertEqual(merged["current_score"]["runs"], 90)
        self.assertEqual(merged["current_score"]["overs"], 10.0)
        self.assertEqual(merged["batting"][0]["runs"], 40)
        self.assertEqual(merged["batting"][0]["balls"], 25)
        self.assertEqual(len(merged["batting"]), 2)
        self.assertEqual(merged["bowling"][0]["name"], "Bowler A")
        self.assertEqual(merged["run_rate"], 9.0)

    def test_does_not_call_fallback_when_payload_is_complete(self):
        complete = {
            "match_id": 123, "title": "Alpha vs Beta", "teams": ["Alpha", "Beta"],
            "status": "Live", "match_format": "T20", "start_time": "2026-12-23T10:00:00Z",
            "current_score": {"runs": 10, "wickets": 0, "overs": 1.0},
            "run_rate": 10.0, "innings": [{"innings_number": 1}],
            "batting": [{"name": "A", "runs": 1, "balls": 1, "fours": 0, "sixes": 0, "sr": 100}],
            "bowling": [{"name": "B", "overs": 1, "maidens": 0, "runs": 1, "wickets": 0, "econ": 1}],
            "ball_by_ball": [{"event_id": "1"}], "probability_timeline": [{"over": 1}],
            "extras": {"total": 0}, "fall_of_wickets": [{"wicket": 1}],
        }
        with patch.object(data_recovery.scraper, "fetch_json") as fetch_json, \
             patch.object(data_recovery.scraper, "fetch_page") as fetch_page:
            result = data_recovery.recover_match_data(123, complete)
        fetch_json.assert_not_called()
        fetch_page.assert_not_called()
        self.assertEqual(result["title"], "Alpha vs Beta")

    def test_recovery_uses_cricbuzz_html_and_marks_recovered_fields(self):
        html = BeautifulSoup(
            '<link rel="canonical" href="https://www.cricbuzz.com/live-cricket-scorecard/123">'
            '<h1 class="cb-nav-hdr">Alpha vs Beta</h1>', "lxml"
        )
        with patch.object(data_recovery.scraper, "fetch_json", return_value=(None, "no_content")), \
             patch.object(data_recovery.scraper, "fetch_page", return_value=(html, None)), \
             patch.object(data_recovery.scraper, "extract_match_data", return_value={
                 "title": "Alpha vs Beta", "teams": ["Alpha", "Beta"], "status": "Live",
                 "current_score": {"runs": 50, "wickets": 1, "overs": 7.0},
             }):
            result = data_recovery.recover_match_data(123, {"match_id": 123})
        self.assertEqual(result["current_score"]["runs"], 50)
        self.assertIn("current_score", result["data_recovery"]["recovered_fields"])
        self.assertEqual(result["data_recovery"]["provider"], "Cricbuzz")

    def test_rejects_html_page_for_different_match_id(self):
        html = BeautifulSoup(
            '<link rel="canonical" href="https://www.cricbuzz.com/live-cricket-scorecard/999">',
            "lxml"
        )
        with patch.object(data_recovery.scraper, "fetch_json", return_value=(None, "no_content")), \
             patch.object(data_recovery.scraper, "fetch_page", return_value=(html, None)), \
             patch.object(data_recovery.scraper, "extract_match_data") as extract:
            result = data_recovery.recover_match_data(123, {"match_id": 123})
        extract.assert_not_called()
        self.assertEqual(result["match_id"], 123)
        self.assertIn("current_score", result["data_recovery"]["unresolved_fields"])


if __name__ == "__main__":
    unittest.main()
