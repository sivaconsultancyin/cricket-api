import unittest
from unittest.mock import patch

from app.main import create_app, clear_schedule_cache


class LiveMatchesEndpointTests(unittest.TestCase):
    def setUp(self):
        clear_schedule_cache()
        self.app = create_app()
        self.client = self.app.test_client()
        from app import main
        with main._live_match_ids_lock:
            self.previous_live_ids = list(main._live_match_ids)
            main._live_match_ids[:] = [12345]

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
        # Homepage plus the all-categories schedule are both scraped once;
        # the route response itself is still cached for three seconds.
        self.assertEqual(fetch_page.call_count, 2)
        self.assertEqual(extract_live_matches.call_count, 2)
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
        # First request fails on the homepage; retry fetches homepage and schedule.
        self.assertEqual(fetch_page.call_count, 4)


    def tearDown(self):
        from app import main
        with main._live_match_ids_lock:
            main._live_match_ids[:] = self.previous_live_ids

    @patch("app.main.fetch_match_detail")
    def test_match_live_reuses_provider_score_with_short_cache(self, fetch_match_detail):
        fetch_match_detail.return_value = (
            object(),
            {
                "title": "India vs Australia",
                "teams": ["India", "Australia"],
                "status": "Live",
                "scorecard_available": True,
                "scorecard_status": "available",
                "current_score": {"runs": 100, "wickets": 2, "overs": 12.0},
                "batting": [],
                "bowling": [],
            },
            None,
        )

        first = self.client.get("/matches/12345/live")
        second = self.client.get("/matches/12345/live")

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.get_json(), second.get_json())
        fetch_match_detail.assert_called_once_with(12345)


if __name__ == "__main__":
    unittest.main()
