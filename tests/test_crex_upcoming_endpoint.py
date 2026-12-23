import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app.main import clear_schedule_cache, create_app


class CrexUpcomingEndpointTests(unittest.TestCase):
    def setUp(self):
        clear_schedule_cache()
        self.client = create_app().test_client()

    @patch("app.main.fetch_crex_upcoming")
    @patch("app.main.get_schedule_snapshot")
    def test_crex_fixture_is_included_with_provider_id(self, get_schedule, fetch_crex):
        future = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        get_schedule.return_value = (object(), [], None)
        fetch_crex.return_value = [{
            "id": "CREX-130A",
            "provider_match_id": "130A",
            "teams": ["Adelaide Strikers", "Sydney Thunder"],
            "title": "Adelaide Strikers vs Sydney Thunder",
            "status": "Upcoming",
            "match_format": "T20",
            "start_time": future,
            "match_date": future[:10],
            "series": "BBL 2026-27",
            "source": "CREX",
            "match_url": "https://crex.com/cricket-live-score/ads-vs-syt-match-130A",
        }]

        response = self.client.get("/upcoming-matches?page=1&per_page=50")
        self.assertEqual(response.status_code, 200)
        matches = response.get_json()["data"]["matches"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["id"], "CREX-130A")
        self.assertEqual(matches[0]["provider_match_id"], "130A")
        self.assertEqual(matches[0]["source"], "CREX")
        self.assertEqual(matches[0]["series"], "BBL 2026-27")
        self.assertEqual(matches[0]["teams"], ["Adelaide Strikers", "Sydney Thunder"])

    @patch("app.main.fetch_crex_upcoming")
    @patch("app.main.get_schedule_snapshot")
    def test_same_fixture_from_cricbuzz_and_crex_is_not_duplicated(self, get_schedule, fetch_crex):
        future = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        get_schedule.return_value = (object(), [{
            "id": 98765,
            "teams": ["Adelaide Strikers", "Sydney Thunder"],
            "title": "Adelaide Strikers vs Sydney Thunder",
            "status": "upcoming",
            "match_format": "T20",
            "start_time": future,
            "match_date": future[:10],
            "source": "Cricbuzz",
        }], None)
        fetch_crex.return_value = [{
            "id": "CREX-130A",
            "provider_match_id": "130A",
            "teams": ["Sydney Thunder", "Adelaide Strikers"],
            "title": "Sydney Thunder vs Adelaide Strikers",
            "status": "Upcoming",
            "match_format": "T20",
            "start_time": future,
            "match_date": future[:10],
            "series": "BBL 2026-27",
            "source": "CREX",
            "match_url": "https://crex.com/cricket-live-score/ads-vs-syt-match-130A",
        }]

        response = self.client.get("/upcoming-matches?page=1&per_page=50")
        self.assertEqual(response.status_code, 200)
        matches = response.get_json()["data"]["matches"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["id"], 98765)
        self.assertEqual(matches[0]["crex_match_id"], "130A")
        self.assertEqual(matches[0]["source"], "Cricbuzz")


if __name__ == "__main__":
    unittest.main()
