import json
import unittest
from datetime import datetime, timezone, timedelta
from bs4 import BeautifulSoup

from app.scraper import extract_live_matches, extract_start_time_from_match_page


class LiveMatchMetadataTests(unittest.TestCase):
    def test_schedule_mode_ignores_unrelated_completed_ancestor_text(self):
        html = """
        <div class="schedule-page">
          <span>Previous match completed</span>
          <div class="schedule-card">
            <a href="/live-cricket-scores/151228/test-match">Australia vs New Zealand, 2nd Test</a>
            <span class="schedule-date" timestamp="1797813000000"></span>
          </div>
        </div>
        """
        soup = BeautifulSoup(html, "lxml")

        normal = extract_live_matches(soup)
        scheduled = extract_live_matches(soup, schedule_mode=True)

        self.assertEqual(normal[0]["status"], "Completed")
        self.assertEqual(scheduled[0]["status"], "Upcoming")
        self.assertEqual(scheduled[0]["id"], 151228)
        self.assertEqual(scheduled[0]["match_format"], "TEST")

    def test_uses_embedded_team_names_and_start_time(self):
        payload = {
            "matchInfo": {
                "matchId": 12345,
                "team1": {"teamName": "India A Women"},
                "team2": {"teamName": "England A Women"},
                "startDate": "1797654600000",
                "state": "In Progress",
            }
        }
        html = f"""
        <script type="application/json">{json.dumps(payload)}</script>
        <div class="cb-mtch-crd">
          <a href="/live-cricket-scores/12345/test-match">India A Women England A Women</a>
          <span class="hmscg-tm-nm">India A Women</span>
          <span class="hmscg-tm-nm">England A Women</span>
          <span class="cb-text-live">Live</span>
        </div>
        """
        matches = extract_live_matches(BeautifulSoup(html, "lxml"))
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["status"], "Live")
        self.assertEqual(matches[0]["teams"], ["India A Women", "England A Women"])
        self.assertTrue(matches[0]["start_time"].startswith("2026-12-"))

    def test_completed_status_overrides_live_badge(self):
        html = """
        <div class="cb-mtch-crd">
          <a href="/live-cricket-scores/54321/test-match">Team A Team B</a>
          <span class="cb-text-live">Live</span>
          <span>Team A won by 20 runs</span>
        </div>
        """
        matches = extract_live_matches(BeautifulSoup(html, "lxml"))
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["status"], "Completed")



    def test_embedded_in_progress_state_marks_live_without_badge(self):
        payload = {
            "matchInfo": {
                "matchId": 24680,
                "team1": {"teamName": "India"},
                "team2": {"teamName": "Australia"},
                "state": "In Progress",
            }
        }
        html = f"""
        <script type="application/json">{json.dumps(payload)}</script>
        <div class="cb-mtch-crd">
          <a href="/live-cricket-scores/24680/odi">India vs Australia</a>
        </div>
        """
        matches = extract_live_matches(BeautifulSoup(html, "lxml"))
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["status"], "Live")

    def test_embedded_completed_state_is_not_live(self):
        payload = {
            "matchInfo": {
                "matchId": 24681,
                "team1": {"teamName": "India"},
                "team2": {"teamName": "Australia"},
                "state": "Complete",
            }
        }
        html = f"""
        <script type="application/json">{json.dumps(payload)}</script>
        <div class="cb-mtch-crd">
          <a href="/live-cricket-scores/24681/odi">India vs Australia</a>
        </div>
        """
        matches = extract_live_matches(BeautifulSoup(html, "lxml"))
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["status"], "Completed")

    def test_collapses_repeated_team_labels_in_card_title(self):
        html = """
        <div class="cb-mtch-crd">
          <a href="/live-cricket-scores/67890/t20">India A WomenIndia A WomenEngland A WomenEngland A Women</a>
          <span class="cb-text-live">Live</span>
        </div>
        """
        matches = extract_live_matches(BeautifulSoup(html, "lxml"))
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["title"], "India A Women England A Women")


    def test_test_match_is_included_and_format_is_preserved(self):
        payload = {
            "matchInfo": {
                "matchId": 98765,
                "team1": {"teamName": "Limpopo"},
                "team2": {"teamName": "Mpumalanga Rhinos"},
                "matchFormat": "TEST",
                "state": "In Progress",
            }
        }
        html = f"""
        <script type="application/json">{json.dumps(payload)}</script>
        <div class="cb-mtch-crd">
          <a href="/live-cricket-scores/98765/test-match">Only unofficial Test</a>
        </div>
        """
        matches = extract_live_matches(BeautifulSoup(html, "lxml"))
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["status"], "Live")
        self.assertEqual(matches[0]["match_format"], "TEST")

    def test_first_class_match_is_retained_for_admin_selection(self):
        payload = {
            "matchInfo": {
                "matchId": 98766,
                "team1": {"teamName": "Team A"},
                "team2": {"teamName": "Team B"},
                "matchFormat": "FIRST CLASS",
                "state": "In Progress",
            }
        }
        html = f"""
        <script type="application/json">{json.dumps(payload)}</script>
        <div class="cb-mtch-crd">
          <a href="/live-cricket-scores/98766/first-class">Team A vs Team B</a>
        </div>
        """
        matches = extract_live_matches(BeautifulSoup(html, "lxml"))
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["id"], 98766)
        self.assertEqual(matches[0]["match_format"], "FIRST_CLASS")


    def test_extracts_teams_from_provider_match_title_when_card_nodes_are_missing(self):
        html = """
        <div class="cb-mtch-crd">
          <a href="/live-cricket-scores/178387/test">Nepal vs Kuwait, 27th Match - Upcoming Match</a>
          <span class="cb-text-live">Live</span>
        </div>
        """
        matches = extract_live_matches(BeautifulSoup(html, "lxml"))
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["teams"], ["Nepal", "Kuwait"])
        self.assertEqual(matches[0]["status"], "Upcoming")

    def test_explicit_upcoming_title_wins_over_unrelated_live_badge(self):
        html = """
        <div class="cb-mtch-crd">
          <a href="/live-cricket-scores/178391/test">Canada vs Uganda, 28th Match - Preview</a>
          <span class="cb-text-live">Live</span>
        </div>
        """
        matches = extract_live_matches(BeautifulSoup(html, "lxml"))
        self.assertEqual(matches[0]["status"], "Upcoming")
        self.assertEqual(matches[0]["teams"], ["Canada", "Uganda"])


    def test_extracts_provider_gmt_start_time_from_match_page(self):
        html = """
        <div>
          <span>Date &amp; Time:</span>
          <span>Match starts at Dec 21, 03:15 GMT</span>
        </div>
        """
        start_time = extract_start_time_from_match_page(BeautifulSoup(html, "lxml"))
        self.assertIsNotNone(start_time)
        self.assertTrue(start_time.endswith("T03:15:00+00:00"))


    def test_schedule_mode_attaches_provider_date_heading_to_match(self):
        html = """
        <section>
          <h3>SUN, DEC 20 2026</h3>
          <a href="/live-cricket-scores/10001/first">Team A vs Team B, Match 1</a>
          <h3>MON, DEC 21 2026</h3>
          <a href="/live-cricket-scores/10002/second">Team C vs Team D, Match 2</a>
        </section>
        """
        matches = extract_live_matches(BeautifulSoup(html, "lxml"), schedule_mode=True)
        by_id = {item["id"]: item for item in matches}
        self.assertEqual(by_id[10001]["match_date"], "2026-12-20")
        self.assertEqual(by_id[10002]["match_date"], "2026-12-21")


    def test_future_test_schedule_date_overrides_stale_live_state_and_day_label(self):
        future_day = datetime.now(timezone.utc).date() + timedelta(days=1)
        future_heading = future_day.strftime('%a, %b %d %Y').upper()
        payload = {
            "matchInfo": {
                "matchId": 22222,
                "team1": {"teamName": "Australia"},
                "team2": {"teamName": "New Zealand"},
                "matchFormat": "TEST",
                "state": "In Progress",
            }
        }
        html = f"""
        <script type="application/json">{json.dumps(payload)}</script>
        <section>
          <h3>{future_heading}</h3>
          <a href="/live-cricket-scores/22222/test-match">Australia vs New Zealand, 1st Test, Day 1</a>
        </section>
        """
        matches = extract_live_matches(BeautifulSoup(html, "lxml"), schedule_mode=True)

        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["status"], "Upcoming")
        self.assertEqual(matches[0]["match_date"], future_day.isoformat())
        self.assertEqual(matches[0]["match_format"], "TEST")

    def test_future_schedule_timestamp_overrides_stale_live_badge(self):
        html = """
        <section>
          <div class="schedule-card">
            <a href="/live-cricket-scores/22223/odi">India vs Australia, ODI</a>
            <span class="schedule-date" timestamp="1797894000000"></span>
            <span class="cb-text-live">Live</span>
          </div>
        </section>
        """
        matches = extract_live_matches(BeautifulSoup(html, "lxml"), schedule_mode=True)

        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["status"], "Upcoming")

    def test_logs_details_for_each_unique_extracted_match(self):
        html = """
        <div class="cb-mtch-crd">
          <a href="/live-cricket-scores/543210/odi">India vs Australia, 1st ODI</a>
          <span class="cb-text-live">Live</span>
          <a href="/live-cricket-scores/543210/odi">India vs Australia, 1st ODI</a>
        </div>
        """
        with self.assertLogs("app.scraper", level="INFO") as captured:
            matches = extract_live_matches(BeautifulSoup(html, "lxml"))

        self.assertEqual(len(matches), 1)
        match_logs = [line for line in captured.output if "MATCH_EXTRACTED" in line]
        self.assertEqual(len(match_logs), 1)
        self.assertIn("id=543210", match_logs[0])
        self.assertIn("India vs Australia", match_logs[0])
        self.assertIn("status=Live", match_logs[0])
        self.assertTrue(any("MATCH_EXTRACTION_SUMMARY" in line for line in captured.output))

if __name__ == "__main__":
    unittest.main()
