import unittest
from unittest.mock import patch

from app.config import Config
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

    @patch("app.main.set_live_match_ids")
    @patch("app.main.fetch_match_detail")
    @patch("app.main.extract_live_matches")
    @patch("app.main.fetch_page")
    def test_live_endpoint_reuses_successful_scrape_for_sixty_seconds(
        self, fetch_page, extract_live_matches, fetch_match_detail, set_live_match_ids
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

        # Discovery runs every 15 seconds; the provider homepage should not
        # be scraped again until the 60-second feed cache expires.
        with patch("app.main.time.time", return_value=1000):
            first = self.client.get("/live-matches")
        with patch("app.main.time.time", return_value=1015):
            second = self.client.get("/live-matches")

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.get_json(), second.get_json())
        # Only the homepage is needed; Test reconciliation no longer triggers schedule or match-centre requests.
        self.assertEqual(fetch_page.call_count, 1)
        self.assertEqual(extract_live_matches.call_count, 1)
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
        # The failed response must not be cached: homepage discovery runs again
        # on the recovery request. Schedule reconciliation may also request the
        # desktop and mobile schedule pages, so assert the homepage specifically
        # rather than coupling this test to the number of fallback requests.
        homepage_url = f"{Config.CRICBUZZ_URL}/"
        homepage_calls = [
            call for call in fetch_page.call_args_list
            if call.args and call.args[0] == homepage_url
        ]
        self.assertEqual(len(homepage_calls), 2)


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
        fetch_match_detail.assert_called_once_with(12345, lightweight=True)


if __name__ == "__main__":
    unittest.main()
