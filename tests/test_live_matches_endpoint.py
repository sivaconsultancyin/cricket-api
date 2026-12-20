import unittest
from unittest.mock import patch

from app.main import create_app


class LiveMatchesEndpointTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.client = self.app.test_client()

    @patch("app.main.fetch_match_detail")
    @patch("app.main.extract_live_matches")
    @patch("app.main.fetch_page")
    def test_live_endpoint_reuses_successful_scrape_for_three_seconds(
        self, fetch_page, extract_live_matches, fetch_match_detail
    ):
        fetch_page.return_value = (object(), None)
        extract_live_matches.return_value = [{
            "id": 12345,
            "teams": ["India", "Australia"],
            "title": "India vs Australia",
            "status": "live",
            "match_format": "T20",
            "start_time": None,
        }]

        first = self.client.get("/live-matches")
        second = self.client.get("/live-matches")

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.get_json(), second.get_json())
        fetch_page.assert_called_once()
        extract_live_matches.assert_called_once()
        fetch_match_detail.assert_not_called()

    @patch("app.main.fetch_page")
    def test_live_endpoint_does_not_cache_upstream_errors(self, fetch_page):
        fetch_page.side_effect = [(None, "timeout"), (object(), None)]

        failed = self.client.get("/live-matches")
        self.assertEqual(failed.status_code, 503)

        fetch_page.side_effect = None
        fetch_page.return_value = (object(), None)
        with patch("app.main.extract_live_matches", return_value=[]):
            recovered = self.client.get("/live-matches")

        self.assertEqual(recovered.status_code, 200)
        self.assertEqual(fetch_page.call_count, 2)


if __name__ == "__main__":
    unittest.main()
