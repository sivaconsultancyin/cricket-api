import unittest
from bs4 import BeautifulSoup

from app.scraper import extract_current_score, extract_match_data, extract_status


class InningsBreakScoreTests(unittest.TestCase):
    def test_detects_innings_break_status(self):
        soup = BeautifulSoup(
            '<div class="cb-text-live">Live</div><div>Innings Break</div>',
            "lxml",
        )
        self.assertEqual(extract_status(soup), "Innings Break")

    def test_keeps_previous_innings_score_during_break(self):
        soup = BeautifulSoup(
            '<div class="cb-text-complete">India 185-6 (20)</div>'
            '<div class="cb-text-live">Innings Break</div>',
            "lxml",
        )
        data = extract_match_data(soup)
        self.assertEqual(data["status"], "Innings Break")
        self.assertEqual(data["current_score"], {
            "team": "India", "runs": 185, "wickets": 6, "overs": 20.0
        })
        self.assertTrue(data["scorecard_available"])

    def test_reads_score_from_alternate_score_summary_node(self):
        soup = BeautifulSoup(
            '<div class="cb-col">New Zealand 92-3 (11.4)</div>',
            "lxml",
        )
        self.assertEqual(extract_current_score(soup), {
            "team": "New Zealand", "runs": 92, "wickets": 3, "overs": 11.4
        })

    def test_score_unavailable_is_not_fabricated(self):
        soup = BeautifulSoup('<div>Innings Break</div>', "lxml")
        data = extract_match_data(soup)
        self.assertEqual(data["status"], "Innings Break")
        self.assertIsNone(data["current_score"])
        self.assertFalse(data["scorecard_available"])


if __name__ == "__main__":
    unittest.main()
