import unittest
from unittest.mock import Mock, patch

from app.cricketguru_js_discovery import _clean_candidate, _extract_api_candidates


class CricketGuruJavaScriptDiscoveryTests(unittest.TestCase):
    def test_extracts_api_routes_and_base_urls(self):
        source = """
        const baseURL = "https://api.cricketguru.com/v2/";
        fetch("/api/live-matches?token=do-not-leak");
        const route = '/match-detail/123/summary/team-vs-team';
        """
        found = _extract_api_candidates(source)
        self.assertIn("https://api.cricketguru.com/v2/", found)
        self.assertIn("/api/live-matches", found)
        self.assertNotIn("/match-detail/123/summary/team-vs-team", found)

    def test_removes_query_and_fragment_from_candidates(self):
        self.assertEqual(_clean_candidate("/api/matches?token=secret#top"), "/api/matches")
        self.assertEqual(
            _clean_candidate("https://api.cricketguru.com/v1/live?key=secret"),
            "https://api.cricketguru.com/v1/live",
        )

    def test_rejects_non_route_strings(self):
        self.assertIsNone(_clean_candidate("javascript:alert(1)"))
        self.assertIsNone(_clean_candidate("not-a-url"))


if __name__ == "__main__":
    unittest.main()
