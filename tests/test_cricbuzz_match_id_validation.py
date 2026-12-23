import unittest

from app.scraper import parse_cricbuzz_json


class CricbuzzMatchIdValidationTests(unittest.TestCase):
    def _payload(self, match_id):
        return {
            "matchHeader": {
                "matchId": str(match_id),
                "matchDescription": "2nd ODI",
                "team1": {"name": "New Zealand Women"},
                "team2": {"name": "Bangladesh Women"},
            }
        }

    def test_scorecard_id_must_match_requested_id(self):
        self.assertIsNone(parse_cricbuzz_json(161454, self._payload(161443)))

    def test_matching_scorecard_id_is_preserved(self):
        result = parse_cricbuzz_json(161443, self._payload(161443))
        self.assertIsNotNone(result)
        self.assertEqual(result["match_id"], 161443)
        self.assertEqual(
            result["teams"],
            ["New Zealand Women", "Bangladesh Women"],
        )


if __name__ == "__main__":
    unittest.main()
