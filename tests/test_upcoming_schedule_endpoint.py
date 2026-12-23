import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

from app.main import create_app, clear_schedule_cache


class UpcomingScheduleEndpointTests(unittest.TestCase):
    def setUp(self):
        clear_schedule_cache()
        self.crex_provider_patch = patch("app.main.fetch_crex_upcoming", return_value=[])
        self.crex_provider_patch.start()
        self.client = create_app().test_client()

    def tearDown(self):
        self.crex_provider_patch.stop()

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
        self.assertEqual(first.get_json()["data"]["matches"][0]["id"], 1)
        self.assertEqual(second.get_json()["data"]["matches"][0]["id"], 2)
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

    @patch("app.main.fetch_match_detail")
    @patch("app.main.extract_live_matches")
    @patch("app.main.fetch_page")
    def test_past_test_matches_are_checked_against_match_centre_not_date_only(
        self, fetch_page, extract_live_matches, fetch_match_detail
    ):
        fetch_page.return_value = (object(), None)
        extract_live_matches.return_value = [
            {"id": 201, "teams": ["South Africa", "England"], "title": "South Africa vs England, 1st Test",
             "status": "upcoming", "match_format": "TEST", "start_time": "2026-12-19T08:00:00+00:00"},
            {"id": 202, "teams": ["Australia", "New Zealand"], "title": "Australia vs New Zealand, 2nd Test",
             "status": "upcoming", "match_format": "TEST", "start_time": "2026-12-19T08:00:00+00:00"},
            {"id": 203, "teams": ["India", "Sri Lanka"], "title": "India vs Sri Lanka, Test",
             "status": "upcoming", "match_format": "TEST", "start_time": "2026-12-19T08:00:00+00:00"},
            {"id": 204, "teams": ["A", "B"], "title": "A vs B, First Class",
             "status": "upcoming", "match_format": "FIRST_CLASS", "start_time": "2026-12-19T08:00:00+00:00"},
        ]
        fetch_match_detail.side_effect = [
            (object(), {"status": "Day 2: South Africa batting", "scorecard_available": True,
                        "current_score": {"runs": 100}}, None),
            (object(), {"status": "Match drawn", "scorecard_available": False}, None),
            (None, None, "timeout"),
            (object(), {"status": "Day 3", "scorecard_available": True}, None),
        ]

        response = self.client.get("/upcoming-matches?page=1&per_page=50")
        payload = response.get_json()["data"]

        self.assertEqual(response.status_code, 200)
        # Live, completed and unverifiable Tests must never be mislabeled Upcoming.
        self.assertEqual(payload["matches"], [])
        self.assertEqual(fetch_match_detail.call_count, 4)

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
            "title": "Australia vs New Zealand, 2nd Test",
            "status": "upcoming",
            "match_format": "TEST",
            "start_time": future_start,
        }
        fetch_page.side_effect = [(desktop_soup, None), (mobile_soup, None)]
        extract_live_matches.side_effect = [[], [fixture]]

        response = self.client.get("/upcoming-matches?page=1&per_page=50")
        payload = response.get_json()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload["data"]["matches"][0]["id"], 151228)
        self.assertEqual(payload["data"]["matches"][0]["match_format"], "TEST")
        self.assertEqual(payload["data"]["pagination"]["total"], 1)
        self.assertEqual(fetch_page.call_count, 2)
        self.assertEqual(
            fetch_page.call_args_list[1].args[0],
            "https://m.cricbuzz.com/cricket-schedule/upcoming-series/all",
        )


    @patch("app.main.fetch_match_detail")
    @patch("app.main.extract_live_matches")
    @patch("app.main.fetch_page")
    def test_live_feed_includes_verified_long_running_tests_only(
        self, fetch_page, extract_live_matches, fetch_match_detail
    ):
        homepage = object()
        schedule = object()
        fetch_page.side_effect = [(homepage, None), (schedule, None)]
        live_homepage = {
            "id": 90, "teams": ["X", "Y"], "title": "X vs Y",
            "status": "live", "match_format": "T20",
            "start_time": "2026-12-20T08:00:00+00:00",
        }
        test_live = {
            "id": 201, "teams": ["South Africa", "England"],
            "title": "South Africa vs England, 1st Test", "status": "upcoming",
            "match_format": "TEST", "start_time": "2026-12-19T08:00:00+00:00",
        }
        test_done = {
            "id": 202, "teams": ["Australia", "New Zealand"],
            "title": "Australia vs New Zealand, 2nd Test", "status": "upcoming",
            "match_format": "TEST", "start_time": "2026-12-19T08:00:00+00:00",
        }
        test_unknown = {
            "id": 203, "teams": ["India", "Sri Lanka"],
            "title": "India vs Sri Lanka, Test", "status": "upcoming",
            "match_format": "TEST", "start_time": "2026-12-19T08:00:00+00:00",
        }
        first_class_live = {
            "id": 204, "teams": ["A", "B"], "title": "A vs B, First Class", "status": "upcoming",
            "match_format": "FIRST_CLASS", "start_time": "2026-12-19T08:00:00+00:00",
        }
        extract_live_matches.side_effect = [[live_homepage], [test_live, test_done, test_unknown, first_class_live]]

        def detail(match_id):
            if match_id == 201:
                return object(), {
                    "title": test_live["title"], "teams": test_live["teams"],
                    "status": "Day 2: South Africa batting",
                    "scorecard_available": True, "current_score": {"runs": 100},
                }, None
            if match_id == 202:
                return object(), {"title": test_done["title"], "status": "Match drawn"}, None
            if match_id == 204:
                return object(), {"title": first_class_live["title"], "teams": first_class_live["teams"],
                                  "status": "Day 3", "scorecard_available": True}, None
            return object(), {"title": test_unknown["title"], "status": "Unknown"}, None

        fetch_match_detail.side_effect = detail
        response = self.client.get("/live-matches")
        payload = response.get_json()["data"]

        self.assertEqual(response.status_code, 200)
        self.assertEqual({row["id"] for row in payload["matches"]}, {90, 201, 204})
        test_row = next(row for row in payload["matches"] if row["id"] == 201)
        self.assertEqual(test_row["status"], "Live")
        self.assertEqual(test_row["match_format"], "TEST")
        self.assertNotIn(202, {row["id"] for row in payload["matches"]})
        self.assertNotIn(203, {row["id"] for row in payload["matches"]})


if __name__ == "__main__":
    unittest.main()
