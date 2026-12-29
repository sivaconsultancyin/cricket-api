import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

from app.main import create_app, clear_schedule_cache


class UpcomingScheduleEndpointTests(unittest.TestCase):
    def setUp(self):
        clear_schedule_cache()
        self.client = create_app().test_client()

    @patch("app.main.extract_live_matches")
    @patch("app.main.fetch_page")
    def test_uses_full_schedule_page_and_keeps_query_pagination_distinct(
        self, fetch_page, extract_live_matches
    ):
        now = datetime.now(timezone.utc)
        first_future = (now + timedelta(days=1)).isoformat()
        second_future = (now + timedelta(days=2)).isoformat()
        fetch_page.return_value = (object(), None)
        extract_live_matches.return_value = [
            {"id": 1, "teams": ["A", "B"], "title": "A vs B", "status": "upcoming",
             "match_format": "TEST", "start_time": first_future},
            {"id": 2, "teams": ["C", "D"], "title": "C vs D", "status": "upcoming",
             "match_format": "T20", "start_time": second_future},
        ]

        first = self.client.get("/upcoming-matches?page=1&per_page=1")
        second = self.client.get("/upcoming-matches?page=2&per_page=1")

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual([row["id"] for row in first.get_json()["data"]["matches"]], [1])
        self.assertEqual([row["id"] for row in second.get_json()["data"]["matches"]], [2])
        self.assertEqual(first.get_json()["data"]["pagination"]["total"], 2)
        self.assertEqual(second.get_json()["data"]["pagination"]["page"], 2)
        self.assertEqual(fetch_page.call_count, 1)
        self.assertEqual(
            fetch_page.call_args_list[0].args[0],
            "https://www.cricbuzz.com/cricket-schedule/upcoming-series/all",
        )

    @patch("app.main.extract_live_matches")
    @patch("app.main.fetch_page")
    def test_rejects_past_incomplete_and_result_fixtures(self, fetch_page, extract_live_matches):
        future_start = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        past_start = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        fetch_page.return_value = (object(), None)
        extract_live_matches.return_value = [
            {"id": 10, "teams": ["A", "B"], "title": "A vs B", "status": "upcoming",
             "match_format": "TEST", "start_time": future_start},
            {"id": 11, "teams": [], "title": "Unknown fixture", "status": "upcoming",
             "match_format": "T20", "start_time": "2026-12-22T00:00:00+00:00"},
            {"id": 12, "teams": ["C", "D"], "title": "C vs D", "status": "upcoming",
             "match_format": "T20", "start_time": None},
            {"id": 13, "teams": ["E", "F"], "title": "E vs F - E Won", "status": "upcoming",
             "match_format": "LIST_A", "start_time": "2026-12-23T00:00:00+00:00"},
            {"id": 14, "teams": ["G", "H"], "title": "G vs H", "status": "upcoming",
             "match_format": "ODI", "start_time": past_start},
        ]

        response = self.client.get("/upcoming-matches?page=1&per_page=50")
        payload = response.get_json()["data"]

        self.assertEqual(response.status_code, 200)
        self.assertEqual([row["id"] for row in payload["matches"]], [10])
        self.assertEqual(payload["pagination"]["total"], 1)

    @patch("app.main.fetch_match_metadata")
    @patch("app.main.extract_live_matches")
    @patch("app.main.fetch_page")
    def test_test_and_franchise_fixtures_are_kept_but_softball_and_domestic_trophies_excluded(
        self, fetch_page, extract_live_matches, fetch_match_metadata
    ):
        fetch_page.return_value = (object(), None)
        started = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        extract_live_matches.return_value = [
            {"id": 201, "teams": ["South Africa", "England"], "title": "South Africa vs England, 1st Test",
             "status": "upcoming", "match_format": "TEST", "start_time": started},
            {"id": 202, "teams": ["Australia", "New Zealand"], "title": "Australia vs New Zealand, 2nd Test",
             "status": "upcoming", "match_format": "TEST", "start_time": started},
            {"id": 203, "teams": ["India", "Sri Lanka"], "title": "India vs Sri Lanka, Test",
             "status": "upcoming", "match_format": "TEST", "start_time": started},
            {"id": 204, "teams": ["Auckland", "Bengal"], "title": "Auckland vs Bengal, First Class",
             "status": "upcoming", "match_format": "FIRST_CLASS", "start_time": started},
            {"id": 205, "teams": ["Club A", "Club B"], "title": "Club A vs Club B, Softball",
             "status": "upcoming", "match_format": "SOFTBALL", "start_time": started},
            {"id": 206, "teams": ["Karnataka", "Mumbai"], "title": "Karnataka vs Mumbai, Vijay Hazare Trophy Elite",
             "status": "upcoming", "match_format": "LIST_A", "tournament": "Vijay Hazare Trophy Elite",
             "start_time": started},
            {"id": 207, "teams": ["Mumbai Indians", "Chennai Super Kings"], "title": "Mumbai Indians vs Chennai Super Kings, IPL",
             "status": "upcoming", "match_format": "T20", "tournament": "IPL", "start_time": started},
        ]
        response = self.client.get("/upcoming-matches?page=1&per_page=50")
        payload = response.get_json()["data"]

        self.assertEqual(response.status_code, 200)
        # International Tests and IPL remain; softball, first-class and state trophies are excluded.
        self.assertEqual({row["id"] for row in payload["matches"]}, {201, 202, 203, 207})
        fetch_match_metadata.assert_not_called()

    @patch("app.main.extract_live_matches")
    @patch("app.main.fetch_page")
    def test_falls_back_to_mobile_all_schedule_when_desktop_has_no_cards(
        self, fetch_page, extract_live_matches
    ):
        future_start = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        desktop_soup = object()
        mobile_soup = object()
        fixture = {
            "id": 151228,
            "teams": ["Australia", "New Zealand"],
            "title": "Australia vs New Zealand, 2nd T20I",
            "status": "upcoming",
            "match_format": "T20",
            "start_time": future_start,
        }
        fetch_page.side_effect = [(desktop_soup, None), (mobile_soup, None)]
        extract_live_matches.side_effect = [[], [fixture]]

        response = self.client.get("/upcoming-matches?page=1&per_page=50")
        payload = response.get_json()

        self.assertEqual(response.status_code, 200)
        self.assertEqual([row["id"] for row in payload["data"]["matches"]], [151228])
        self.assertEqual(payload["data"]["pagination"]["total"], 1)
        self.assertEqual(fetch_page.call_count, 2)
        self.assertEqual(
            fetch_page.call_args_list[1].args[0],
            "https://m.cricbuzz.com/cricket-schedule/upcoming-series/all",
        )


    @patch("app.main.fetch_match_metadata")
    @patch("app.main.extract_live_matches")
    @patch("app.main.fetch_page")
    def test_live_feed_keeps_test_and_franchise_but_excludes_softball_and_domestic_trophies(
        self, fetch_page, extract_live_matches, fetch_match_metadata
    ):
        fetch_page.return_value = (object(), None)
        extract_live_matches.return_value = [
            {"id": 90, "teams": ["X", "Y"], "title": "X vs Y, T20I",
             "status": "live", "match_format": "T20", "start_time": None},
            {"id": 201, "teams": ["South Africa", "England"],
             "title": "South Africa vs England, 1st Test", "status": "live",
             "match_format": "TEST", "start_time": None},
            {"id": 204, "teams": ["Auckland", "Bengal"], "title": "Auckland vs Bengal, First Class",
             "status": "innings break", "match_format": "FIRST_CLASS", "start_time": None},
            {"id": 205, "teams": ["Club A", "Club B"], "title": "Club A vs Club B Softball",
             "status": "live", "match_format": "SOFTBALL", "start_time": None},
            {"id": 206, "teams": ["Karnataka", "Mumbai"], "title": "Karnataka vs Mumbai, Vijay Hazare Trophy Elite",
             "status": "live", "match_format": "LIST_A", "tournament": "Vijay Hazare Trophy Elite"},
            {"id": 207, "teams": ["Mumbai Indians", "Chennai Super Kings"], "title": "Mumbai Indians vs Chennai Super Kings, IPL",
             "status": "live", "match_format": "T20", "tournament": "IPL"},
        ]

        response = self.client.get("/live-matches")
        payload = response.get_json()["data"]

        self.assertEqual(response.status_code, 200)
        self.assertEqual({row["id"] for row in payload["matches"]}, {90, 201, 207})
        fetch_match_metadata.assert_not_called()
        self.assertEqual(fetch_page.call_count, 1)


if __name__ == "__main__":
    unittest.main()
