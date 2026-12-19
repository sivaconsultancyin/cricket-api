import unittest
from unittest.mock import patch
from bs4 import BeautifulSoup

from app.main import fetch_match_detail


class MatchDetailFallbackTests(unittest.TestCase):
    def test_checks_alternate_page_when_first_page_has_no_scorecard(self):
        shell = BeautifulSoup(
            '<h1 class="cb-nav-hdr">Andhra vs Bihar, Group A</h1>'
            '<div>Innings Break</div><div>RR: 7.5</div>',
            "lxml",
        )
        scorecard = BeautifulSoup(
            '<h1 class="cb-nav-hdr">Andhra vs Bihar, Group A</h1>'
            '<div>Innings Break</div><div class="cb-col">Andhra 185-6 (50)</div>',
            "lxml",
        )

        with patch("app.main.fetch_page", side_effect=[(shell, None), (scorecard, None)]) as fetch:
            soup, data, error = fetch_match_detail(165751)

        self.assertIsNone(error)
        self.assertIs(soup, scorecard)
        self.assertEqual(data["status"], "Innings Break")
        self.assertEqual(
            data["current_score"],
            {"team": "Andhra", "runs": 185, "wickets": 6, "overs": 50.0},
        )
        self.assertTrue(data["scorecard_available"])
        self.assertEqual(fetch.call_count, 2)

    def test_continues_after_one_url_variant_times_out(self):
        scorecard = BeautifulSoup(
            '<h1 class="cb-nav-hdr">Andhra vs Bihar, Group A</h1>'
            '<div>Innings Break</div><div class="cb-col">Andhra 185-6 (50)</div>',
            "lxml",
        )

        with patch("app.main.fetch_page", side_effect=[(None, "timeout"), (scorecard, None)]) as fetch:
            soup, data, error = fetch_match_detail(165751)

        self.assertIsNone(error)
        self.assertIs(soup, scorecard)
        self.assertTrue(data["scorecard_available"])
        self.assertEqual(fetch.call_count, 2)


    def test_prefers_innings_break_over_stale_live_badge(self):
        stale = BeautifulSoup(
            '<h1 class="cb-nav-hdr">Andhra vs Bihar, Group A</h1>'
            '<div class="cb-text-live">Live</div>',
            "lxml",
        )
        interval = BeautifulSoup(
            '<h1 class="cb-nav-hdr">Andhra vs Bihar, Group A</h1>'
            '<div>Innings Break</div>',
            "lxml",
        )

        with patch("app.main.fetch_page", side_effect=[(stale, None), (interval, None), (interval, None), (interval, None)]):
            soup, data, error = fetch_match_detail(165751)

        self.assertIsNone(error)
        self.assertIsNotNone(soup)
        self.assertEqual(data["status"], "Innings Break")
        self.assertIsNone(data["current_score"])

    def test_does_not_fabricate_score_when_all_variants_are_unavailable(self):
        shell = BeautifulSoup(
            '<h1 class="cb-nav-hdr">Andhra vs Bihar, Group A</h1>'
            '<div>Innings Break</div><div>RR: 7.5</div>',
            "lxml",
        )

        with patch("app.main.fetch_page", return_value=(shell, None)):
            soup, data, error = fetch_match_detail(165751)

        self.assertIsNone(error)
        self.assertIsNotNone(soup)
        self.assertEqual(data["status"], "Innings Break")
        self.assertEqual(data["run_rate"], 7.5)
        self.assertIsNone(data["current_score"])
        self.assertFalse(data["scorecard_available"])
        self.assertEqual(data["scorecard_status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
