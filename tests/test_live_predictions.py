import unittest

from app.predictions import (
    overs_to_balls,
    estimate_chase_probability,
    extract_ball_events,
    build_probability_timeline,
)


class LivePredictionTests(unittest.TestCase):
    def test_cricket_overs_not_decimal_arithmetic(self):
        self.assertEqual(overs_to_balls("19.3"), 117)
        self.assertEqual(overs_to_balls(20.0), 120)
        self.assertIsNone(overs_to_balls("19.7"))

    def test_chase_prediction_returns_two_opposing_percentages(self):
        innings = [{
            "innings_number": 2, "batting_team": "India", "bowling_team": "Australia",
            "runs": 100, "wickets": 3, "overs": 12.0, "legal_balls": 72, "target": 180,
        }]
        result = estimate_chase_probability(
            ["India", "Australia"], innings,
            {"team": "India", "runs": 100, "wickets": 3, "overs": 12.0}, "T20"
        )
        self.assertEqual(result["status"], "estimated")
        self.assertEqual(sum(result["probabilities"].values()), 100.0)
        self.assertEqual(result["balls_remaining"], 48)
        self.assertEqual(result["required_run_rate"], 10.0)

    def test_first_innings_has_low_confidence_estimate(self):
        innings = [{"innings_number": 1, "batting_team": "India", "bowling_team": "Australia",
                    "runs": 80, "wickets": 2, "overs": 10.0, "legal_balls": 60}]
        result = estimate_chase_probability(["India", "Australia"], innings,
            {"team": "India", "runs": 80, "wickets": 2, "overs": 10.0}, "T20")
        self.assertEqual(result["status"], "estimated")
        self.assertEqual(result["model"], "limited_overs_first_innings_v1")
        self.assertEqual(sum(result["probabilities"].values()), 100.0)
    def test_no_prediction_for_test_or_missing_target(self):
        innings = [{"innings_number": 2, "batting_team": "A", "bowling_team": "B",
                    "runs": 20, "wickets": 1, "overs": 5.0}]
        self.assertIsNone(estimate_chase_probability(
            ["A", "B"], innings, {"team": "A", "runs": 20, "wickets": 1, "overs": 5.0}, "Test"
        ))
        self.assertIsNone(estimate_chase_probability(
            ["A", "B"], innings, {"team": "A", "runs": 20, "wickets": 1, "overs": 5.0}, "T20"
        ))

    def test_commentary_events_are_deduplicated_and_normalized(self):
        payload = {"matchCommentary": {"commentaryList": [
            {"eventId": "e1", "overNumber": 4, "ballNumber": 2, "commText": "FOUR"},
            {"eventId": "e1", "overNumber": 4, "ballNumber": 2, "commText": "FOUR"},
        ]}}
        events = extract_ball_events(payload, 123)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_id"], "e1")
        self.assertEqual(events[0]["match_id"], 123)

    def test_cricbuzz_comwrapper_extracts_cumulative_score(self):
        payload = {"comwrapper": [{
            "commentary": {
                "commtxt": "FOUR", "overnum": 5, "ballnbr": 2,
                "batteamscore": "42/1", "inningsid": 2,
                "timestamp": 1700000000000,
            }
        }]}
        events = extract_ball_events(payload, 321)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["runs"], 42)
        self.assertEqual(events[0]["wickets"], 1)
        self.assertEqual(events[0]["over"], 5)
        self.assertEqual(events[0]["ball"], 2)
    def test_timeline_uses_only_cumulative_ball_scores(self):
        innings = [{"innings_number": 2, "batting_team": "A", "bowling_team": "B",
                    "runs": 40, "wickets": 1, "overs": 5.0, "legal_balls": 30, "target": 150}]
        events = [
            {"innings": 2, "over": 5, "ball": 1, "runs": 41, "wickets": 1},
            {"innings": 2, "over": 5, "ball": 2, "text": "dot"},
        ]
        points = build_probability_timeline(events, ["A", "B"], innings, "T20")
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0]["over"], 5)


if __tests__ == "__main__":
    unittest.main()
