import unittest
from unittest.mock import patch

from app.espn_provider import espn_blueprint, extract_espn_matches, _match_format


class ESPNProviderTests(unittest.TestCase):
    def setUp(self):
        from flask import Flask
        app = Flask(__name__)
        app.register_blueprint(espn_blueprint)
        self.client = app.test_client()

    def test_match_format_classifies_long_form_cricket(self):
        self.assertEqual(_match_format("Test India vs Australia"), "TEST")
        self.assertEqual(_match_format("Only Test Championship"), "TEST")
        self.assertEqual(_match_format("Unofficial Test Match"), "TEST")
        self.assertEqual(_match_format("First-Class Championship"), "FIRST_CLASS")
        self.assertEqual(_match_format("First Class Match"), "FIRST_CLASS")
        self.assertEqual(_match_format("Four-Day Match"), "FIRST_CLASS")

    def test_extracts_matches_from_multiple_leagues_including_tests(self):
        payload = {
            "sports": [{
                "leagues": [
                    {
                        "id": "100",
                        "name": "Global T20 League",
                        "events": [
                            {
                                "id": "9001",
                                "name": "Alpha vs Beta",
                                "date": "2026-12-19T10:00:00Z",
                                "status": {"type": {"state": "in", "detail": "Live"}},
                                "competitions": [{
                                    "competitors": [
                                        {"team": {"displayName": "Alpha"}},
                                        {"team": {"displayName": "Beta"}},
                                    ]
                                }],
                            },
                            {
                                "id": "9002",
                                "name": "Gamma vs Delta",
                                "status": {"type": {"state": "pre", "detail": "Scheduled"}},
                            },
                        ],
                    },
                    {
                        "id": "200",
                        "name": "Test Championship",
                        "events": [{
                            "id": "9003",
                            "name": "Epsilon vs Zeta",
                            "status": {"type": {"state": "pre"}},
                        }],
                    },
                ]
            }]
        }

        matches = extract_espn_matches(payload)

        self.assertEqual([match["id"] for match in matches], ["9001", "9002", "9003"])
        self.assertEqual(matches[0]["status"], "Live")
        self.assertEqual(matches[0]["teams"], ["Alpha", "Beta"])
        self.assertEqual(matches[0]["league_id"], "100")
        self.assertEqual(matches[1]["status"], "Upcoming")
        self.assertEqual(matches[2]["status"], "Upcoming")
        self.assertEqual(matches[2]["match_format"], "TEST")

    @patch("app.espn_provider.fetch_espn_header")
    def test_matches_endpoint_filters_live(self, mock_header):
        mock_header.return_value = {
            "sports": [{
                "leagues": [{
                    "id": "100",
                    "name": "T20 League",
                    "events": [
                        {"id": "1", "name": "A vs B", "status": {"type": {"state": "in"}}},
                        {"id": "2", "name": "C vs D", "status": {"type": {"state": "pre"}}},
                    ],
                }]
            }]
        }

        response = self.client.get("/providers/espn/matches?status=live")

        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["matches"][0]["id"], "1")

    def test_matches_endpoint_rejects_invalid_status(self):
        response = self.client.get("/providers/espn/matches?status=invalid")
        self.assertEqual(response.status_code, 400)

    def test_summary_endpoint_requires_numeric_ids(self):
        response = self.client.get("/providers/espn/summary?league_id=x&event_id=1")
        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
