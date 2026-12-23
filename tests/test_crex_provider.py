import unittest
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from app.crex_provider import (
    _extract_full_teams,
    _enrich_match,
    fetch_crex_upcoming,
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
        self.assertEqual(_extract_series("10th T20, BBL 2026-27 Sydney Thunder", "Sydney Thunder"), "BBL 2026-27")

    def test_match_page_enrichment_returns_full_teams_and_series(self):
        class FakeResponse:
            text = '<meta property="og:title" content="Adelaide Strikers vs Sydney Thunder 10th-Match Big Bash League 2026-27 Live Score, Match Info">'
            def raise_for_status(self):
                return None

        row = {
            "id": "CREX-130A",
            "provider_match_id": "130A",
            "match_url": "https://crex.com/cricket-live-score/ads-vs-syt-match-130A",
            "card_text": "Adelaide Strikers 8:15 AM 10th T20, BBL 2026-27 Sydney Thunder",
            "match_format": "T20",
            "start_time": "2026-12-23T08:15:00+05:30",
        }
        with patch("app.crex_provider.requests.get", return_value=FakeResponse()):
            enriched = _enrich_match(row)
        self.assertEqual(enriched["teams"], ["Adelaide Strikers", "Sydney Thunder"])
        self.assertEqual(enriched["series"], "BBL 2026-27")

    def test_series_label_excludes_away_team_name(self):
        self.assertEqual(
            _extract_series("10th T20, BBL 2026-27 Sydney Thunder", "Sydney Thunder"),
            "BBL 2026-27",
        )

    def test_fetch_reads_schedule_without_environment_flag(self):
        class FakeResponse:
            text = "<html><body>No fixtures</body></html>"
            def raise_for_status(self):
                return None

        with patch.dict("os.environ", {}, clear=True):
            with patch("app.crex_provider.requests.get", return_value=FakeResponse()) as get:
                self.assertEqual(fetch_crex_upcoming(), [])
                get.assert_called_once()
                self.assertEqual(get.call_args.args[0], "https://crex.com/schedule")

    def test_december_schedule_heading_rolls_january_date_into_next_year(self):
        html = """
        <h2>Fri, 1 Jan</h2>
        <a href="/cricket-live-score/team-a-vs-team-b-match-jan01">
          Team A 9:00 AM 1st T20, League Team B
        </a>
        """
        rows = parse_crex_schedule(
            html,
            now=datetime(2026, 12, 23, tzinfo=ZoneInfo("Asia/Kolkata")),
        )
        self.assertEqual(rows[0]["match_date"], "2027-01-01")
        self.assertEqual(rows[0]["start_time"], "2027-01-01T09:00:00+05:30")

    def test_match_slug_id(self):
        self.assertEqual(
            _slug_id("https://crex.com/cricket-live-score/ads-vs-syt-match-130A"),
            "130A",
        )


if __name__ == "__main__":
    unittest.main()
