import unittest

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

    def test_test_match_prefix_is_not_lost_during_title_cleanup(self):
        matches = self.parse("Test India vs Australia")
        self.assertEqual(matches, [])


if __name__ == "__main__":
    unittest.main()
