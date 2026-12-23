import unittest

from bs4 import BeautifulSoup

from app.cricketguru_details import _safe_match_parts
from app.cricketguru_provider import (
    _extract_match_links,
    discover_series_fixtures,
)


class CricketGuruProviderTests(unittest.TestCase):
    def test_extracts_match_id_and_title_from_public_fixture_link(self):
        html = """
        <div class="match-card">
          <span>LIVE</span>
          <a href="/match-detail/rsaw_vs_indw_2026_2_3o/commentary/south-africa-women-vs-india-women-3rd-odi-match">
            South Africa Women vs India Women, 3rd ODI Match
          </a>
        </div>
        """
        matches = _extract_match_links(BeautifulSoup(html, "lxml"))
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["match_id"], "rsaw_vs_indw_2026_2_3o")
        self.assertEqual(
            matches[0]["teams"], ["South Africa Women", "India Women"]
        )
        self.assertEqual(matches[0]["status"], "live")

    def test_match_page_path_validation_allows_public_tabs(self):
        self.assertTrue(_safe_match_parts("rsaw_vs_indw_2026_2_1t", "south-africa-women-vs-india-women-1st-t20-match", "info"))
        self.assertTrue(_safe_match_parts("rsaw_vs_indw_2026_2_1t", "south-africa-women-vs-india-women-1st-t20-match", "squad"))

    def test_match_page_path_validation_rejects_invalid_values(self):
        self.assertFalse(_safe_match_parts("../private", "valid-match-slug", "info"))
        self.assertFalse(_safe_match_parts("valid_id", "../private", "info"))
        self.assertFalse(_safe_match_parts("valid_id", "valid-match-slug", "private-api"))

    def test_rejects_invalid_series_id_without_network_request(self):
        result = discover_series_fixtures("../private")
        self.assertFalse(result["success"])
        self.assertEqual(result["error"], "invalid_series_id")
        self.assertEqual(result["matches"], [])


if __name__ == "__main__":
    unittest.main()
