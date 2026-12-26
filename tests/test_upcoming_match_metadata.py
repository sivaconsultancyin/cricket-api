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

    def test_neighbouring_test_card_does_not_override_t20i_format(self):
        html = (
            '<div class="match-card"><a href="/live-cricket-scores/12360" '
            'title="Australia vs New Zealand, 3rd Test">Test</a></div>'
            '<div class="match-card"><a href="/live-cricket-scores/12361" '
            'title="Thailand vs Uzbekistan, 3rd T20I">T20I</a></div>'
        )
        matches = extract_live_matches(BeautifulSoup(html, "html.parser"))
        by_id = {item["id"]: item["match_format"] for item in matches}
        self.assertEqual(by_id[12360], "TEST")
        self.assertEqual(by_id[12361], "T20I")

    def test_schedule_date_heading_accepts_full_weekday_and_month(self):
        html = (
            '<div>Wednesday, December 23, 2026</div>'
            '<a href="/live-cricket-scores/12348" title="India vs Sri Lanka, 1st T20I">Match</a>'
        )
        matches = extract_live_matches(BeautifulSoup(html, "html.parser"), schedule_mode=True)
        self.assertEqual(matches[0]["match_date"], "2026-12-23")

    def test_womens_team_abbreviations_are_expanded_without_guessing(self):
        html = '<a href="/live-cricket-scores/12349" title="NZW vs BANW, 1st ODI">Match</a>'
        matches = extract_live_matches(BeautifulSoup(html, "html.parser"))
        self.assertEqual(matches[0]["teams"], ["New Zealand Women", "Bangladesh Women"])
        self.assertEqual(matches[0]["match_format"], "ODI")


    def test_bbl_team_abbreviations_expand_to_full_names(self):
        matches = self.parse("STR vs THU, 12th Match", match_id=12351)
        self.assertEqual(matches[0]["teams"], ["Adelaide Strikers", "Sydney Thunder"])

    def test_provider_metadata_bbl_abbreviations_expand_to_full_names(self):
        import json
        payload = {
            "matchInfo": {
                "matchId": 12354,
                "team1": {"teamName": "STR"},
                "team2": {"teamName": "THU"},
                "startDate": "2026-12-24T08:00:00Z"
            }
        }
        html = (
            f'<script type="application/json">{json.dumps(payload)}</script>'
            '<a href="/live-cricket-scores/12354/bbl" title="BBL 21st Match">Match</a>'
        )
        matches = extract_live_matches(BeautifulSoup(html, "html.parser"))
        self.assertEqual(matches[0]["teams"], ["Adelaide Strikers", "Sydney Thunder"])

    def test_homepage_card_timestamp_populates_match_date(self):
        timestamp = int(datetime(2026, 12, 23, 9, 30, tzinfo=timezone.utc).timestamp() * 1000)
        html = (
            '<div class="match-card">'
            f'<span class="schedule-date" timestamp="{timestamp}"></span>'
            '<a href="/live-cricket-scores/12352" title="Adelaide Strikers vs Sydney Thunder">Match</a>'
            '</div>'
        )
        matches = extract_live_matches(BeautifulSoup(html, "html.parser"))
        self.assertEqual(matches[0]["match_date"], "2026-12-23")
        self.assertEqual(matches[0]["start_time"], "2026-12-23T09:30:00+00:00")

    def test_embedded_metadata_iso_start_date_populates_match_date(self):
        import json
        payload = {
            "matchInfo": {
                "matchId": 12353,
                "team1": {"teamFullName": "Adelaide Strikers"},
                "team2": {"fullName": "Sydney Thunder"},
                "startDate": "2026-12-24T08:00:00Z"
            }
        }
        html = (
            f'<script type="application/json">{json.dumps(payload)}</script>'
            '<a href="/live-cricket-scores/12353/bbl" title="BBL 20th Match">Match</a>'
        )
        matches = extract_live_matches(BeautifulSoup(html, "html.parser"))
        self.assertEqual(matches[0]["teams"], ["Adelaide Strikers", "Sydney Thunder"])
        self.assertEqual(matches[0]["match_date"], "2026-12-24")

    def test_t10_and_franchise_competitions_keep_format_metadata(self):
        html = '<div>SA20 <a href="/live-cricket-scores/12350" title="T10 4th Match">Match</a></div>'
        matches = extract_live_matches(BeautifulSoup(html, "html.parser"))
        self.assertEqual(matches[0]["match_format"], "T10")


if __name__ == "__main__":
    unittest.main()
