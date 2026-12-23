import unittest
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from app.crex_provider import (
    _extract_full_teams,
    _extract_series,
    _format_from_text,
    _slug_id,
    parse_crex_schedule,
)


class CrexUpcomingProviderTests(unittest.TestCase):
    def test_schedule_parses_match_id_date_time_and_format(self):
        html = """
        <h2>Wed, 23 Dec 2026</h2>
        <a href="/cricket-live-score/ads-vs-syt-10th-t20-big-bash-league-2026-27-match-updates-130A">
          Adelaide Strikers 8:15 AM 10th T20, BBL 2026-27 Sydney Thunder
        </a>
        """
        now = datetime(2026, 12, 22, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
        rows = parse_crex_schedule(html, now=now)

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "CREX-130A")
        self.assertEqual(rows[0]["provider_match_id"], "130A")
        self.assertEqual(rows[0]["match_date"], "2026-12-23")
        self.assertEqual(rows[0]["start_time"], "2026-12-23T08:15:00+05:30")
        self.assertEqual(rows[0]["match_format"], "T20")
        self.assertEqual(rows[0]["source"], "CREX")

    def test_duplicate_match_links_are_removed(self):
        html = """
        <h2>Wed, 23 Dec 2026</h2>
        <a href="/cricket-live-score/a-vs-b-match-130A">A vs B 8:15 AM 1st T20</a>
        <a href="/cricket-live-score/a-vs-b-match-130A">A vs B 8:15 AM 1st T20</a>
        """
        rows = parse_crex_schedule(
            html,
            now=datetime(2026, 12, 22, tzinfo=ZoneInfo("Asia/Kolkata")),
        )
        self.assertEqual(len(rows), 1)

    def test_full_names_are_extracted_from_match_page_title(self):
        soup = BeautifulSoup(
            '<meta property="og:title" content="Adelaide Strikers vs Sydney Thunder 10th-Match Big Bash League 2026-27 Live Score, Match Info">',
            "lxml",
        )
        self.assertEqual(
            _extract_full_teams(soup),
            ["Adelaide Strikers", "Sydney Thunder"],
        )

    def test_formats_and_series(self):
        self.assertEqual(_format_from_text("65th List A, Vijay Hazare Trophy"), "LIST_A")
        self.assertEqual(_format_from_text("2nd Test Match"), "TEST")
        self.assertEqual(_extract_series("10th T20, BBL 2026-27"), "BBL 2026-27")

    def test_match_slug_id(self):
        self.assertEqual(
            _slug_id("https://crex.com/cricket-live-score/ads-vs-syt-match-130A"),
            "130A",
        )


if __name__ == "__main__":
    unittest.main()
