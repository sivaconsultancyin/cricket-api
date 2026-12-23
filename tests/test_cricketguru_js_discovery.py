import unittest
from app.cricketguru_js_discovery import (
    _clean_candidate,
    _extract_api_candidates,
    _extract_auth_hints,
    _extract_route_hints,
)


class CricketGuruJavaScriptDiscoveryTests(unittest.TestCase):
    def test_extracts_api_routes_and_base_urls(self):
        source = """
        const baseURL = "https://api.mycricketapi.com/api/";
        fetch("/api/live-matches?token=do-not-leak");
        const route = '/match-detail/123/summary/team-vs-team';
        """
        found = _extract_api_candidates(source)
        self.assertIn("https://api.mycricketapi.com/api/", found)
        self.assertIn("/api/live-matches", found)
        self.assertNotIn("/match-detail/123/summary/team-vs-team", found)

    def test_excludes_video_hosts_and_static_cdn(self):
        source = """
        https://vimeo.com/api/v2/video/123
        https://vzaar.com/api/videos/123
        https://cdn.mycricketapi.com/
        https://api.mycricketapi.com/api/
        """
        found = _extract_api_candidates(source)
        self.assertEqual(found, ["https://api.mycricketapi.com/api/"])

    def test_extracts_cricket_route_hints_without_query_strings(self):
        source = """
        fetch('/live-matches?token=secret');
        axios.get("/matches/123/score?key=hidden");
        const route = '/series/45/fixtures';
        """
        found = _extract_route_hints(source)
        self.assertIn("/live-matches", found)
        self.assertIn("/matches/123/score", found)
        self.assertIn("/series/45/fixtures", found)
        self.assertNotIn("secret", " ".join(found))
        self.assertNotIn("hidden", " ".join(found))

    def test_detects_google_login_and_token_flow_without_returning_secrets(self):
        source = """
        const provider = new GoogleAuthProvider();
        signInWithPopup(auth, provider);
        const token = await user.getIdToken();
        headers.Authorization = "Bearer " + token;
        """
        hints = _extract_auth_hints(source)
        self.assertIn("google_oauth", hints)
        self.assertIn("firebase_auth", hints)
        self.assertIn("identity_token_flow", hints)
        self.assertIn("bearer_authorization", hints)
        serialized_hints = " ".join(hints)
        self.assertNotIn("secret-value", serialized_hints)
        self.assertNotIn("actual-access-token", serialized_hints)
        self.assertNotIn("Bearer ", serialized_hints)

    def test_detects_basic_and_cookie_auth_patterns(self):
        source = """
        headers.Authorization = "Basic " + btoa(user + ":" + pass);
        fetch(url, {credentials: "include"});
        """
        hints = _extract_auth_hints(source)
        self.assertIn("basic_authorization", hints)
        self.assertIn("cookie_or_credentials_mode", hints)

    def test_removes_query_and_fragment_from_candidates(self):
        self.assertEqual(_clean_candidate("/api/matches?token=secret#top"), "/api/matches")
        self.assertEqual(
            _clean_candidate("https://api.mycricketapi.com/v1/live?key=secret"),
            "https://api.mycricketapi.com/v1/live",
        )

    def test_rejects_non_route_strings(self):
        self.assertIsNone(_clean_candidate("javascript:alert(1)"))
        self.assertIsNone(_clean_candidate("not-a-url"))


if __name__ == "__main__":
    unittest.main()
