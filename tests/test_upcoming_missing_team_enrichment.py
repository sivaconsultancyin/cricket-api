import unittest
from unittest.mock import patch

from app.main import enrich_missing_team_metadata


class MissingUpcomingTeamEnrichmentTests(unittest.TestCase):
    @patch("app.main.fetch_match_metadata")
    def test_missing_teams_are_filled_before_validation(self, fetch_detail):
        def detail(match_id):
            if match_id == 161454:
                return (
                    None,
                    {"match_id": 161454, "teams": ["New Zealand Women", "Bangladesh Women"]},
                    None,
                )
            return (
                None,
                {"match_id": 999999, "teams": ["Wrong Team A", "Wrong Team B"]},
                None,
            )
        fetch_detail.side_effect = detail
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
        self.assertEqual(fetch_detail.call_args_list, [unittest.mock.call(161454), unittest.mock.call(167492)])

    @patch("app.main.fetch_match_metadata")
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

    @patch("app.main.fetch_match_metadata")
    def test_unknown_placeholders_are_enriched_for_every_match_not_just_first_twenty(self, fetch_detail):
        def detail(match_id):
            return (
                None,
                {"match_id": match_id, "teams": [f"Team {match_id} A", f"Team {match_id} B"]},
                None,
            )
        fetch_detail.side_effect = detail
        matches = [
            {"id": index, "teams": ["Unknown", "Unknown"], "title": "Unknown vs Unknown", "status": "Upcoming"}
            for index in range(1, 26)
        ]

        result = enrich_missing_team_metadata(matches)

        self.assertEqual(fetch_detail.call_count, 25)
        self.assertEqual(result[0]["teams"], ["Team 1 A", "Team 1 B"])
        self.assertEqual(result[-1]["teams"], ["Team 25 A", "Team 25 B"])
        self.assertEqual(result[0]["title"], "Team 1 A vs Team 1 B")

    @patch("app.main.fetch_match_metadata")
    def test_unknown_teams_are_enriched_for_live_and_completed_statuses_too(self, fetch_detail):
        fetch_detail.side_effect = lambda match_id: (
            None, {"match_id": match_id, "teams": ["India", "Australia"]}, None
        )
        matches = [
            {"id": 31, "teams": ["TBC", "TBD"], "status": "Live"},
            {"id": 32, "teams": ["Unknown", "Sydney Thunder"], "status": "Completed"},
        ]

        result = enrich_missing_team_metadata(matches)

        self.assertEqual(result[0]["teams"], ["India", "Australia"])
        self.assertEqual(result[1]["teams"], ["India", "Australia"])
        self.assertEqual(fetch_detail.call_count, 2)

    @patch("app.main.fetch_match_metadata")
    def test_provider_failure_keeps_original_record_without_guessing(self, fetch_detail):
        fetch_detail.return_value = (None, None, "timeout")
        matches = [{"id": 161454, "teams": [], "title": "3rd ODI", "status": "Upcoming"}]

        result = enrich_missing_team_metadata(matches)

        self.assertEqual(result[0]["teams"], [])
        self.assertEqual(result[0]["title"], "3rd ODI")
        fetch_detail.assert_called_once_with(161454)

    @patch("app.main.fetch_match_metadata")
    def test_unknown_completed_matches_are_also_looked_up_by_id(self, fetch_detail):
        fetch_detail.return_value = (None, None, "timeout")
        matches = [
            {"id": 1, "teams": [], "status": "Completed"},
            {"id": 2, "teams": [], "status": "Upcoming"},
        ]

        enrich_missing_team_metadata(matches, limit=1)

        fetch_detail.assert_called_once_with(1)

    @patch("app.main.fetch_match_metadata")
    def test_enrichment_is_bounded(self, fetch_detail):
        fetch_detail.return_value = (None, None, "timeout")
        matches = [{"id": index, "teams": [], "status": "Upcoming"} for index in range(1, 26)]

        enrich_missing_team_metadata(matches, limit=5)

        self.assertEqual(fetch_detail.call_count, 5)


    @patch("app.main.fetch_match_metadata")
    def test_valid_teams_with_conflicting_title_are_verified_and_corrected(self, fetch_detail):
        fetch_detail.return_value = (
            None,
            {
                "match_id": 167491,
                "teams": ["Adelaide Strikers", "Sydney Thunder"],
                "title": "Adelaide Strikers vs Sydney Thunder, 10th Match",
            },
            None,
        )
        matches = [{
            "id": 167491,
            "teams": ["Adelaide Strikers", "Sydney Thunder"],
            "title": "Melbourne Renegades vs Sydney Sixers",
            "status": "Upcoming",
        }]

        result = enrich_missing_team_metadata(matches)

        self.assertEqual(result[0]["teams"], ["Adelaide Strikers", "Sydney Thunder"])
        self.assertEqual(result[0]["title"], "Adelaide Strikers vs Sydney Thunder, 10th Match")
        fetch_detail.assert_called_once_with(167491)

    @patch("app.main.fetch_match_metadata")
    def test_reverse_title_team_order_is_not_a_mismatch(self, fetch_detail):
        matches = [{
            "id": 167491,
            "teams": ["Adelaide Strikers", "Sydney Thunder"],
            "title": "Sydney Thunder vs Adelaide Strikers",
            "status": "Upcoming",
        }]

        enrich_missing_team_metadata(matches)

        fetch_detail.assert_not_called()

    @patch("app.main.fetch_match_metadata")
    def test_generic_title_does_not_trigger_unnecessary_lookup(self, fetch_detail):
        matches = [{
            "id": 167491,
            "teams": ["Adelaide Strikers", "Sydney Thunder"],
            "title": "3rd ODI - Final",
            "status": "Upcoming",
        }]

        enrich_missing_team_metadata(matches)

        fetch_detail.assert_not_called()

    @patch("app.main.fetch_match_metadata")
    def test_conflicting_title_is_unchanged_when_provider_id_mismatches(self, fetch_detail):
        fetch_detail.return_value = (
            None,
            {"match_id": 167490, "teams": ["Adelaide Strikers", "Sydney Thunder"]},
            None,
        )
        matches = [{
            "id": 167491,
            "teams": ["Melbourne Renegades", "Sydney Sixers"],
            "title": "Melbourne Renegades vs Sydney Sixers",
            "status": "Upcoming",
        }]

        result = enrich_missing_team_metadata(matches)

        self.assertEqual(result[0]["teams"], ["Melbourne Renegades", "Sydney Sixers"])
        self.assertEqual(result[0]["title"], "Melbourne Renegades vs Sydney Sixers")


if __name__ == "__main__":
    unittest.main()
