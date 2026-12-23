import unittest

from app.live_status import is_confirmed_live_match


class ConfirmedLiveStatusTests(unittest.TestCase):
    def test_live_match_is_accepted(self):
        self.assertTrue(is_confirmed_live_match({"status": "Live"}))

    def test_in_progress_and_test_day_are_live(self):
        self.assertTrue(is_confirmed_live_match({"status": "In Progress"}))
        self.assertTrue(is_confirmed_live_match({"status": "Day 2: Session 1"}))

    def test_innings_break_remains_live(self):
        self.assertTrue(is_confirmed_live_match({"status": "Innings Break"}))

    def test_upcoming_is_not_live_even_with_scorecard(self):
        self.assertFalse(is_confirmed_live_match(
            {"status": "Preview", "scorecard_available": True},
            {"status": "Upcoming"},
        ))

    def test_completed_wins_over_stale_live_status(self):
        self.assertFalse(is_confirmed_live_match(
            {"status": "Completed"},
            {"status": "Live"},
        ))

    def test_unknown_status_is_not_live(self):
        self.assertFalse(is_confirmed_live_match({"status": "Unknown"}))

    def test_fixture_live_status_can_fill_missing_detail_status(self):
        self.assertTrue(is_confirmed_live_match(
            {"status": "Unknown"},
            {"status": "Live"},
        ))


if __name__ == "__main__":
    unittest.main()
