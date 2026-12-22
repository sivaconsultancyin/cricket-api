import unittest
from unittest.mock import patch

from app.main import enrich_missing_team_metadata


class MissingUpcomingTeamEnrichmentTests(unittest.TestCase):
    @patch("app.main.fetch_match_detail")
    def test_missing_teams_are_filled_before_validation(self, fetch_detail):
        fetch_detail.return_value = (
            None,
            {"teams": ["New Zealand Women", "Bangladesh Women"]},
            None,
        )
        matches = [
            {"id": 161454, "teams": [], "title": "3rd ODI", "status": "Upcoming"},
            {"id": 167491, "teams": ["Adelaide Strikers", "Sydney Thunder"], "status": "Upcoming"},
            {"id": 167492, "teams": [], "title": "Completed match", "status": "Completed"},
        ]

        result = enrich_missing_team_metadata(matches)

        self.assertEqual(
            result[0]["teams"],
            ["New Zealand Women", "Bangladesh Women"],
        )
        self.assertEqual(
            result[1]["teams"],
            ["Adelaide Strikers", "Sydney Thunder"],
        )
        fetch_detail.assert_called_once_with(161454)

    @patch("app.main.fetch_match_detail")
    def test_mismatched_provider_match_id_is_rejected(self, fetch_detail):
        fetch_detail.return_value = (
            None,
            {"match_id": 161443, "teams": ["New Zealand Women", "Bangladesh Women"]},
            None,
        )
        matches = [{"id": 161454, "teams": [], "title": "3rd ODI", "status": "Upcoming"}]

        result = enrich_missing_team_metadata(matches)

        self.assertEqual(result[0]["teams"], [])
        self.assertEqual(result[0]["title"], "3rd ODI")
        fetch_detail.assert_called_once_with(161454)

    @patch("app.main.fetch_match_detail")
    def test_provider_failure_keeps_original_record_without_guessing(self, fetch_detail):
        fetch_detail.return_value = (None, None, "timeout")
        matches = [{"id": 161454, "teams": [], "title": "3rd ODI", "status": "Upcoming"}]

        result = enrich_missing_team_metadata(matches)

        self.assertEqual(result[0]["teams"], [])
        self.assertEqual(result[0]["title"], "3rd ODI")
        fetch_detail.assert_called_once_with(161454)

    @patch("app.main.fetch_match_detail")
    def test_completed_matches_do_not_consume_enrichment_limit(self, fetch_detail):
        fetch_detail.return_value = (None, None, "timeout")
        matches = [
            {"id": 1, "teams": [], "status": "Completed"},
            {"id": 2, "teams": [], "status": "Upcoming"},
        ]

        enrich_missing_team_metadata(matches, limit=1)

        fetch_detail.assert_called_once_with(2)

    @patch("app.main.fetch_match_detail")
    def test_enrichment_is_bounded(self, fetch_detail):
        fetch_detail.return_value = (None, None, "timeout")
        matches = [{"id": index, "teams": [], "status": "Upcoming"} for index in range(1, 26)]

        enrich_missing_team_metadata(matches, limit=5)

        self.assertEqual(fetch_detail.call_count, 5)


if __name__ == "__main__":
    unittest.main()
