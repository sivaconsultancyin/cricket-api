import unittest
from unittest.mock import patch

from app import main as cricket_main


class LiveOnlyScorecardScopeTests(unittest.TestCase):
    def test_upcoming_fixture_uses_metadata_not_scorecard_enrichment(self):
        fixtures = [{
            "id": 179371,
            "teams": ["Unknown", "TBC"],
            "title": "UPK vs TBC, Qualifier 1",
            "status": "Upcoming",
        }]

        detail = {"match_id": 179371, "teams": ["Team A", "Team B"]}
        with patch.object(cricket_main, "fetch_match_detail") as fetch_scorecard, patch.object(
            cricket_main, "fetch_match_metadata", return_value=(object(), detail, None)
        ) as fetch_metadata:
            result = cricket_main.enrich_missing_team_metadata(fixtures)

        fetch_scorecard.assert_not_called()
        fetch_metadata.assert_called_once_with(179371)
        self.assertEqual(result[0]["status"], "Upcoming")

    def test_live_fixture_can_use_scorecard_to_resolve_missing_teams(self):
        fixtures = [{
            "id": 12345,
            "teams": ["Unknown", "TBC"],
            "title": "Team A vs TBC",
            "status": "Live",
        }]
        detail = {
            "match_id": 12345,
            "title": "Team A vs Team B",
            "teams": ["Team A", "Team B"],
        }

        with patch.object(
            cricket_main, "fetch_match_metadata", return_value=(object(), detail, None)
        ) as fetch_metadata, patch.object(cricket_main, "fetch_match_detail") as fetch_scorecard:
            result = cricket_main.enrich_missing_team_metadata(fixtures)

        fetch_metadata.assert_called_once_with(12345)
        fetch_scorecard.assert_not_called()
        self.assertEqual(result[0]["teams"], ["Team A", "Team B"])

    def test_score_endpoint_rejects_match_not_in_live_discovery(self):
        match_id = 987654
        with cricket_main._live_match_ids_lock:
            previous_ids = list(cricket_main._live_match_ids)
            cricket_main._live_match_ids[:] = []
        try:
            with patch.object(cricket_main, "fetch_match_detail") as fetch_detail:
                result = cricket_main.get_polled_match_detail(match_id)
            self.assertEqual(result, (None, None, "match_not_live"))
            fetch_detail.assert_not_called()
        finally:
            with cricket_main._live_match_ids_lock:
                cricket_main._live_match_ids[:] = previous_ids


if __name__ == "__main__":
    unittest.main()
