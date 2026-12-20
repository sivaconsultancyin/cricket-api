import unittest
from datetime import datetime, timezone

from bs4 import BeautifulSoup

from app.scraper import extract_live_matches


class UpcomingMatchMetadataTests(unittest.TestCase):
    def parse(self, title, text=None, match_id=12345):
        anchor_text = text if text is not None else title
        html = (
            f'<a href="/live-cricket-scores/{match_id}" title="{title}">'
            f'{anchor_text}</a>'
        )
        return extract_live_matches(BeautifulSoup(html, "html.parser"))

    def test_format_is_preserved_before_display_title_cleanup(self):
        matches = self.parse("T20 7th Match")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["match_format"], "T20")

    def test_completed_status_is_detected_from_original_title_attribute(self):
        matches = self.parse(
            "Baroda vs Railways, Group A - BRD Won",
            text="Baroda vs Railways, Group A",
        )
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["status"], "Completed")

    def test_test_match_is_included_and_format_is_preserved(self):
        matches = self.parse("Test India vs Australia")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["match_format"], "TEST")

    def test_schedule_date_timestamp_is_converted_to_iso_start_time(self):
        timestamp = int(datetime(2026, 12, 20, 8, 15, tzinfo=timezone.utc).timestamp() * 1000)
        html = (
            '<div class="match-card">'
            f'<div class="cb-col-25 schedule-date" timestamp="{timestamp}"></div>'
            '<a href="/live-cricket-scores/12346" title="T20 7th Match">7th Match</a>'
            '</div>'
        )
        matches = extract_live_matches(BeautifulSoup(html, "html.parser"))
        self.assertEqual(matches[0]["start_time"], "2026-12-20T08:15:00+00:00")

    def test_one_day_competition_context_maps_to_list_a(self):
        html = (
            '<div class="match-card">CSA Provincial One-Day Challenge '
            '<a href="/live-cricket-scores/12347" title="15th Match">15th Match</a>'
            '</div>'
        )
        matches = extract_live_matches(BeautifulSoup(html, "html.parser"))
        self.assertEqual(matches[0]["match_format"], "LIST_A")


if __name__ == "__main__":
    unittest.main()
