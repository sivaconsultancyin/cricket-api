import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup

from app import main


class LegacyPlayerStatsEnrichmentTests(unittest.TestCase):
    def setUp(self):
        # fetch_match_detail is wrapped by wsgi when its worker is imported;
        # these parser tests must not write into a local PostgreSQL database.
        self._database_configured_patcher = patch(
            "wsgi.postgres_store.database_configured", return_value=False
        )
        self._database_configured_patcher.start()
        self.addCleanup(self._database_configured_patcher.stop)

    @patch.object(main, "extract_match_data")
    @patch.object(main, "fetch_page")
    @patch.object(main, "fetch_cricbuzz_match_json")
    def test_partial_json_is_enriched_with_html_batting_and_bowling(
        self, mock_json, mock_page, mock_extract
    ):
        mock_json.return_value = ({
            "title": "West Indies Women vs Pakistan Women, 3rd ODI",
            "teams": ["West Indies Women", "Pakistan Women"],
            "current_score": {
                "team": "West Indies Women", "runs": 68, "wickets": 2, "overs": 13.4
            },
            "run_rate": 4.98,
            "batting": [],
            "bowling": [],
        }, None)
        soup = BeautifulSoup("<html><body>scorecard</body></html>", "lxml")
        mock_page.return_value = (soup, None)
        mock_extract.return_value = {
            "title": "West Indies Women vs Pakistan Women",
            "teams": ["West Indies Women", "Pakistan Women"],
            "current_score": None,
            "run_rate": None,
            "batting": [
                {"name": "Hayley Matthews", "runs": 23, "balls": 30, "sr": 76.67},
                {"name": "Realeanna Grimmond", "runs": 4, "balls": 9, "sr": 44.44},
            ],
            "bowling": [
                {"name": "Fatima Sana", "overs": 4.0, "runs": 20, "wickets": 0, "econ": 5.0},
                {"name": "Umm-e-Hani", "overs": 5.0, "runs": 19, "wickets": 1, "econ": 3.8},
            ],
        }

        soup_result, data, error = main.fetch_match_detail(179465)

        self.assertIsNone(error)
        self.assertIsNotNone(soup_result)
        self.assertEqual(data["current_score"]["runs"], 68)
        self.assertEqual(data["batting"][0]["name"], "Hayley Matthews")
        self.assertEqual(data["batting"][1]["balls"], 9)
        self.assertEqual(data["bowling"][0]["name"], "Fatima Sana")
        self.assertEqual(data["bowling"][1]["wickets"], 1)
        mock_page.assert_called_once_with(
            f"{main.Config.CRICBUZZ_URL}/live-cricket-scorecard/179465"
        )


    @patch.object(main, "fetch_page")
    @patch.object(main, "fetch_cricbuzz_match_json")
    def test_lightweight_live_poll_skips_commentary_and_html_enrichment(self, mock_json, mock_page):
        mock_json.return_value = ({
            "title": "A vs B",
            "teams": ["A", "B"],
            "status": "Live",
            "current_score": {"team": "A", "runs": 25, "wickets": 1, "overs": 3.2},
            "batting": [],
            "bowling": [],
        }, None)

        soup, data, error = main.fetch_match_detail(123, lightweight=True)

        self.assertIsNone(error)
        self.assertIsNotNone(soup)
        self.assertEqual(data["current_score"]["runs"], 25)
        mock_json.assert_called_once()
        args, kwargs = mock_json.call_args
        self.assertEqual(args, (123,))
        self.assertFalse(kwargs["include_commentary"])
        self.assertTrue(callable(kwargs.get("on_score")))
        mock_page.assert_not_called()

    @patch.object(main, "fetch_page")
    @patch.object(main, "fetch_cricbuzz_match_json")
    def test_complete_json_does_not_make_extra_html_request(self, mock_json, mock_page):
        mock_json.return_value = ({
            "title": "A vs B",
            "teams": ["A", "B"],
            "batting": [{"name": "Batter"}],
            "bowling": [{"name": "Bowler"}],
            "current_score": {"team": "A", "runs": 10, "wickets": 0, "overs": 1.0},
        }, None)

        _, data, error = main.fetch_match_detail(123)

        self.assertIsNone(error)
        self.assertEqual(data["batting"][0]["name"], "Batter")
        mock_page.assert_not_called()


if __name__ == "__main__":
    unittest.main()
