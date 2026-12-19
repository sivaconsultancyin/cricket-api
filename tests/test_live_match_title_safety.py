import unittest
from bs4 import BeautifulSoup

from app.scraper import extract_live_matches


class LiveMatchTitleSafetyTests(unittest.TestCase):
    def test_next_payload_inside_anchor_is_not_returned_as_match_title(self):
        soup = BeautifulSoup("""
            <div class="match-card">
              <a href="/live-cricket-scores/165821">
                <script>self.__next_f.push([1, "commentaryPageData / _next/static/chunks"])</script>
              </a>
              <span class="team-name">Andhra</span>
              <span class="team-name">Bihar</span>
              <span class="cb-text-live">Live</span>
            </div>
        """, "lxml")

        matches = extract_live_matches(soup)

        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["id"], 165821)
        self.assertEqual(matches[0]["teams"], ["Andhra", "Bihar"])
        self.assertEqual(matches[0]["title"], "Andhra vs Bihar")
        self.assertNotIn("self.__next_f", matches[0]["title"])
        self.assertNotIn("_next/static", matches[0]["title"])


if __name__ == "__main__":
    unittest.main()
