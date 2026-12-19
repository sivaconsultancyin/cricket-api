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


if __name__ == "__main__":
    unittest.main()
