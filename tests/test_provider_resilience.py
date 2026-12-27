import unittest
from unittest.mock import patch

import requests

from app import scraper


class ProviderResilienceTests(unittest.TestCase):
    @patch.object(scraper.time, "sleep")
    @patch.object(scraper.requests, "get")
    def test_fetch_json_retries_transient_timeout(self, mock_get, _sleep):
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"ok": true}'
        mock_get.side_effect = [requests.exceptions.Timeout(), response]

        payload, error = scraper.fetch_json("https://example.test/live")

        self.assertIsNone(error)
        self.assertEqual(payload, {"ok": True})
        self.assertEqual(mock_get.call_count, 2)

    @patch.object(scraper.time, "sleep")
    @patch.object(scraper.requests, "get")
    def test_fetch_json_does_not_retry_non_transient_http_error(self, mock_get, _sleep):
        response = requests.Response()
        response.status_code = 404
        error = requests.exceptions.HTTPError(response=response)
        mock_get.side_effect = error

        payload, result_error = scraper.fetch_json("https://example.test/missing")

        self.assertIsNone(payload)
        self.assertEqual(result_error, "http_404")
        self.assertEqual(mock_get.call_count, 1)

    @patch.object(scraper, "parse_cricbuzz_json", return_value={
        "title": "A vs B", "current_score": {"runs": 120, "wickets": 3, "overs": 15.2}
    })
    @patch.object(scraper, "fetch_json")
    def test_live_score_uses_scorecard_and_optional_commentary(self, mock_fetch, mock_parse):
        scorecard_payload = {
            "matchHeader": {"matchDescription": "A vs B"},
            "scoreCard": [{"scoreDetails": {"runs": 120, "wickets": 3, "overs": 15.2}}],
        }
        mock_fetch.return_value = (scorecard_payload, None)

        data, error = scraper.fetch_cricbuzz_match_json(179221)

        self.assertIsNone(error)
        self.assertEqual(data["current_score"]["runs"], 120)
        self.assertEqual(mock_fetch.call_count, 2)
        requested_urls = [call.args[0] for call in mock_fetch.call_args_list]
        self.assertIn("https://www.cricbuzz.com/api/mcenter/scorecard/179221", requested_urls)
        self.assertIn("https://www.cricbuzz.com/api/mcenter/comm/179221", requested_urls)
        mock_parse.assert_called_once_with(179221, scorecard_payload, scorecard_payload)

    @patch.object(scraper, "parse_cricbuzz_json", return_value={
        "title": "A vs B", "current_score": {"runs": 12, "wickets": 0, "overs": 1.2}
    })
    @patch.object(scraper, "fetch_json")
    def test_lightweight_live_score_fetches_only_scorecard_json(self, mock_fetch, mock_parse):
        payload = {"matchHeader": {"matchDescription": "A vs B"}}
        mock_fetch.return_value = (payload, None)
        early_score = {"title": "A vs B", "current_score": {"runs": 12, "wickets": 0, "overs": 1.2}}
        published = []

        data, error = scraper.fetch_cricbuzz_match_json(
            179221, on_score=published.append, include_commentary=False
        )

        self.assertIsNone(error)
        self.assertEqual(data, early_score)
        self.assertEqual(published, [early_score])
        mock_fetch.assert_called_once_with(
            "https://www.cricbuzz.com/api/mcenter/scorecard/179221"
        )
        mock_parse.assert_called_once_with(179221, payload, payload)

    @patch.object(scraper.time, "sleep")
    @patch.object(scraper.requests, "get")
    def test_fetch_json_retries_empty_response_then_recovers(self, mock_get, _sleep):
        empty = requests.Response()
        empty.status_code = 200
        empty.headers["Content-Type"] = "text/html"
        empty._content = b""
        valid = requests.Response()
        valid.status_code = 200
        valid.headers["Content-Type"] = "application/json"
        valid._content = b'{"miniscore": {"runs": 42}}'
        mock_get.side_effect = [empty, valid]

        payload, error = scraper.fetch_json("https://example.test/live")

        self.assertIsNone(error)
        self.assertEqual(payload, {"miniscore": {"runs": 42}})
        self.assertEqual(mock_get.call_count, 2)

    @patch.object(scraper.time, "sleep")
    @patch.object(scraper.requests, "get")
    def test_fetch_json_bounds_retries_for_html_block_page(self, mock_get, _sleep):
        html = requests.Response()
        html.status_code = 200
        html.headers["Content-Type"] = "text/html"
        html._content = b"<html>temporarily unavailable</html>"
        mock_get.return_value = html

        payload, error = scraper.fetch_json("https://example.test/live")

        self.assertIsNone(payload)
        self.assertEqual(error, "invalid_json")
        self.assertEqual(mock_get.call_count, scraper.Config.JSON_RETRIES + 1)

    @patch.object(scraper.time, "sleep")
    @patch.object(scraper.requests, "get")
    def test_fetch_json_does_not_retry_http_204_no_content(self, mock_get, _sleep):
        empty = requests.Response()
        empty.status_code = 204
        empty._content = b""
        mock_get.return_value = empty

        payload, error = scraper.fetch_json("https://example.test/commentary")

        self.assertIsNone(payload)
        self.assertEqual(error, "no_content")
        self.assertEqual(mock_get.call_count, 1)

    @patch.object(scraper.requests, "get")
    def test_fetch_page_strips_next_rsc_redirect_query(self, mock_get):
        redirect = requests.Response()
        redirect.status_code = 302
        redirect.headers["Location"] = "https://www.cricbuzz.com/cricket-schedule/upcoming-series/all?_rsc=abc123"
        mock_get.return_value = redirect

        soup, error = scraper.fetch_page("https://www.cricbuzz.com/cricket-schedule/upcoming-series/all")

        self.assertIsNone(soup)
        self.assertEqual(error, "redirect_loop")
        self.assertEqual(mock_get.call_count, 1)

    @patch.object(scraper.time, "sleep")
    @patch.object(scraper.requests, "get")
    def test_fetch_json_rejects_non_object_json(self, mock_get, _sleep):
        response = requests.Response()
        response.status_code = 200
        response.headers["Content-Type"] = "application/json"
        response._content = b'[]'
        mock_get.return_value = response

        payload, error = scraper.fetch_json("https://example.test/live")

        self.assertIsNone(payload)
        self.assertEqual(error, "invalid_json")
        self.assertEqual(mock_get.call_count, scraper.Config.JSON_RETRIES + 1)

    @patch.object(scraper.requests, "get")
    def test_fetch_page_stops_provider_redirect_loop(self, mock_get):
        redirect = requests.Response()
        redirect.status_code = 302
        redirect.headers["Location"] = "https://www.cricbuzz.com/cricket-schedule/upcoming-series/all"
        mock_get.return_value = redirect

        soup, error = scraper.fetch_page("https://www.cricbuzz.com/cricket-schedule/upcoming-series/all")

        self.assertIsNone(soup)
        self.assertEqual(error, "redirect_loop")
        self.assertEqual(mock_get.call_count, 1)
        self.assertFalse(mock_get.call_args.kwargs["allow_redirects"])

    @patch.object(scraper.requests, "get")
    def test_fetch_page_caps_unique_redirect_hops(self, mock_get):
        redirects = []
        for index, host in enumerate(("www.cricbuzz.com", "m.cricbuzz.com", "www.cricbuzz.com", "m.cricbuzz.com")):
            response = requests.Response()
            response.status_code = 302
            response.headers["Location"] = f"https://{host}/next/{index}"
            redirects.append(response)
        mock_get.side_effect = redirects

        soup, error = scraper.fetch_page("https://www.cricbuzz.com/start")

        self.assertIsNone(soup)
        self.assertEqual(error, "redirect_limit")
        self.assertEqual(mock_get.call_count, 4)

    @patch.object(scraper.requests, "get")
    def test_fetch_page_blocks_redirects_outside_cricbuzz(self, mock_get):
        redirect = requests.Response()
        redirect.status_code = 302
        redirect.headers["Location"] = "https://example.com/away"
        mock_get.return_value = redirect

        soup, error = scraper.fetch_page("https://www.cricbuzz.com/start")

        self.assertIsNone(soup)
        self.assertEqual(error, "redirect_blocked")
        self.assertEqual(mock_get.call_count, 1)


if __name__ == "__main__":
    unittest.main()
