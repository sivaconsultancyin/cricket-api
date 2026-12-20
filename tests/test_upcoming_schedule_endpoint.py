import unittest
from unittest.mock import patch

from app.main import create_app


class UpcomingScheduleEndpointTests(unittest.TestCase):
    def setUp(self):
        self.client = create_app().test_client()

    @patch("app.main.extract_live_matches")
    @patch("app.main.fetch_page")
    def test_uses_full_schedule_page_and_keeps_query_pagination_distinct(
        self, fetch_page, extract_live_matches
    ):
        fetch_page.return_value = (object(), None)
        extract_live_matches.return_value = [
            {"id": 1, "teams": ["A", "B"], "title": "A vs B", "status": "upcoming",
             "match_format": "TEST", "start_time": "2026-12-21T00:00:00+00:00"},
            {"id": 2, "teams": ["C", "D"], "title": "C vs D", "status": "upcoming",
             "match_format": "T20", "start_time": "2026-12-22T00:00:00+00:00"},
        ]

        first = self.client.get("/upcoming-matches?page=1&per_page=1")
        second = self.client.get("/upcoming-matches?page=2&per_page=1")

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.get_json()["data"]["matches"][0]["id"], 1)
        self.assertEqual(second.get_json()["data"]["matches"][0]["id"], 2)
        self.assertEqual(first.get_json()["data"]["pagination"]["total"], 2)
        self.assertEqual(second.get_json()["data"]["pagination"]["page"], 2)
        self.assertEqual(fetch_page.call_count, 2)
        self.assertEqual(
            fetch_page.call_args_list[0].args[0],
            "https://www.cricbuzz.com/cricket-schedule/upcoming-series/all",
        )


if __name__ == "__main__":
    unittest.main()
