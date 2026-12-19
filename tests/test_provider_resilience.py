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
    def test_empty_live_feed_falls_back_to_scorecard_json(self, mock_fetch, mock_parse):
        scorecard_payload = {
            "matchHeader": {"matchDescription": "A vs B"},
            "scoreCard": [{"scoreDetails": {"runs": 120, "wickets": 3, "overs": 15.2}}],
        }
        mock_fetch.side_effect = [
            (None, "invalid_json"),
            (scorecard_payload, None),
        ]

        data, error = scraper.fetch_cricbuzz_match_json(179221)

        self.assertIsNone(error)
        self.assertEqual(data["current_score"]["runs"], 120)
        self.assertEqual(mock_fetch.call_count, 2)
        self.assertIn("/comm/179221", mock_fetch.call_args_list[0].args[0])
        self.assertIn("/scorecard/179221", mock_fetch.call_args_list[1].args[0])
        mock_parse.assert_called_once_with(179221, scorecard_payload, scorecard_payload)

    @patch.object(scraper, "parse_cricbuzz_json", return_value={"title": "A vs B"})
    @patch.object(scraper, "fetch_json")
    def test_live_total_does_not_trigger_heavy_scorecard_request(self, mock_fetch, _parse):
        mock_fetch.return_value = ({
            "miniscore": {
                "batTeam": {
                    "teamScore": 100,
                    "teamWkts": 2,
                    "teamOvers": "12.3",
                }
            }
        }, None)

        data, error = scraper.fetch_cricbuzz_match_json(12345)

        self.assertIsNone(error)
        self.assertEqual(data["title"], "A vs B")
        self.assertEqual(mock_fetch.call_count, 1)
        self.assertIn("/comm/12345", mock_fetch.call_args.args[0])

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


if __name__ == "__main__":
    unittest.main()
