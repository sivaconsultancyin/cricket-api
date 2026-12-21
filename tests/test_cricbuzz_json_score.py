import unittest

from app.scraper import parse_cricbuzz_json


class CricbuzzJsonScoreTests(unittest.TestCase):
    def test_live_miniscore_extracts_multiword_team_and_players(self):
        live = {
            "matchHeader": {
                "matchDescription": "Himachal Pradesh vs Chhattisgarh, Group C",
                "team1": {"name": "Himachal Pradesh"},
                "team2": {"name": "Chhattisgarh"},
                "startDate": "1797667200000",
            },
            "miniscore": {
                "batTeam": {"teamName": "Chhattisgarh", "teamScore": 309, "teamWkts": 7, "teamOvers": 50.0},
                "currentRunRate": 6.18,
                "status": "Innings Break",
                "batsmanStriker": {"name": "Player One", "runs": 45, "balls": 38, "fours": 4, "sixes": 2, "strikeRate": 118.42},
                "batsmanNonStriker": {"name": "Player Two", "runs": 22, "balls": 30, "fours": 1, "sixes": 0, "strikeRate": 73.33},
                "bowlerStriker": {"name": "Bowler One", "overs": 10, "maidens": 1, "runs": 52, "wickets": 2, "economy": 5.2},
            },
        }
        data = parse_cricbuzz_json(165821, live)
        self.assertEqual(data["teams"], ["Himachal Pradesh", "Chhattisgarh"])
        self.assertEqual(data["status"], "Innings Break")
        self.assertEqual(data["current_score"], {
            "team": "Chhattisgarh", "runs": 309, "wickets": 7, "overs": 50.0
        })
        self.assertEqual(len(data["batting"]), 2)
        self.assertEqual(data["bowling"][0]["name"], "Bowler One")
        self.assertEqual(data["run_rate"], 6.18)

    def test_scorecard_preserves_last_innings_during_break(self):
        live = {
            "matchHeader": {
                "team1": {"name": "Andhra"},
                "team2": {"name": "Bihar"},
            },
            "miniscore": {"status": "Innings Break"},
        }
        scorecard = {
            "scoreCard": [{
                "scoreDetails": {"runs": 276, "wickets": 8, "overs": 50.0, "runRate": 5.52},
                "batTeamDetails": {
                    "batTeamName": "Andhra",
                    "batsmenData": {
                        "1": {"batName": "Batter", "runs": 72, "balls": 80, "fours": 6, "sixes": 1, "strikeRate": 90.0}
                    },
                },
                "bowlTeamDetails": {
                    "bowlersData": {
                        "1": {"bowlName": "Bowler", "overs": 10, "maidens": 0, "runs": 45, "wickets": 3, "economy": 4.5}
                    }
                },
            }]
        }
        data = parse_cricbuzz_json(165751, live, scorecard)
        self.assertEqual(data["status"], "Innings Break")
        self.assertEqual(data["current_score"]["team"], "Andhra")
        self.assertEqual(data["current_score"]["runs"], 276)
        self.assertEqual(data["batting"][0]["name"], "Batter")
        self.assertEqual(data["bowling"][0]["wickets"], 3)


    def test_miniscore_metadata_aliases_resolve_team_overs_and_start_time(self):
        live = {
            "matchHeader": {
                "team1": {"id": 1, "name": "Andhra"},
                "team2": {"id": 2, "name": "Bihar"},
                "matchStartTimestamp": "1797667200000",
            },
            "miniscore": {
                "batTeam": {"teamId": 2, "teamScore": 48, "teamWkts": 2, "teamOvers": 8.0},
                "currentRunRate": 5.33,
                "status": "Bihar need 328 runs",
            },
        }
        data = parse_cricbuzz_json(165751, live)
        self.assertEqual(data["current_score"], {
            "team": "Bihar", "runs": 48, "wickets": 2, "overs": 8.0
        })
        self.assertEqual(data["start_time"], "2026-12-19T08:00:00+00:00")

    def test_scorecard_fills_only_missing_overs_for_same_team(self):
        live = {
            "matchHeader": {
                "team1": {"name": "Andhra"},
                "team2": {"name": "Bihar"},
            },
            "miniscore": {
                "batTeam": {"teamName": "Bihar", "teamScore": 48, "teamWkts": 2},
                "status": "Bihar need 328 runs",
            },
        }
        scorecard = {"scoreCard": [{
            "scoreDetails": {"runs": 48, "wickets": 2, "overs": 8.0},
            "batTeamDetails": {"batTeamName": "Bihar"},
        }]}
        data = parse_cricbuzz_json(165751, live, scorecard)
        self.assertEqual(data["current_score"], {
            "team": "Bihar", "runs": 48, "wickets": 2, "overs": 8.0
        })

    def test_run_rate_alone_never_creates_fake_score(self):
        live = {
            "matchHeader": {"team1": {"name": "A"}, "team2": {"name": "B"}},
            "miniscore": {"currentRunRate": 6.18, "status": "Live"},
        }
        data = parse_cricbuzz_json(1, live)
        self.assertIsNone(data["current_score"])
        self.assertEqual(data["run_rate"], 6.18)
        self.assertFalse(data["scorecard_available"])


    def test_live_miniscore_is_not_overwritten_by_stale_scorecard(self):
        live = {
            "matchHeader": {"team1": {"name": "A"}, "team2": {"name": "B"}},
            "miniscore": {"batTeam": {"teamName": "B", "teamScore": 101, "teamWkts": 2, "teamOvers": 12.3}},
        }
        scorecard = {"scoreCard": [{
            "scoreDetails": {"runs": 99, "wickets": 2, "overs": 12.0},
            "batTeamDetails": {"batTeamName": "B"},
        }]}
        data = parse_cricbuzz_json(2, live, scorecard)
        self.assertEqual(data["current_score"]["runs"], 101)


    def test_scorecard_exposes_both_innings_and_completed_first_innings(self):
        live = {
            "matchHeader": {
                "team1": {"name": "India"},
                "team2": {"name": "Australia"},
            },
            "miniscore": {
                "status": "Live",
                "batTeam": {"teamName": "Australia", "teamScore": 41, "teamWkts": 1, "teamOvers": 6.2},
            },
        }
        scorecard = {"scoreCard": [
            {
                "scoreDetails": {"runs": 188, "wickets": 10, "overs": 49.3, "extras": 8},
                "batTeamDetails": {"batTeamName": "India"},
                "bowlTeamDetails": {"bowlTeamName": "Australia"},
            },
            {
                "scoreDetails": {"runs": 41, "wickets": 1, "overs": 6.2, "target": 189},
                "batTeamDetails": {"batTeamName": "Australia"},
                "bowlTeamDetails": {"bowlTeamName": "India"},
            },
        ]}
        data = parse_cricbuzz_json(99, live, scorecard)
        self.assertEqual(data["current_innings"], 2)
        self.assertEqual(len(data["innings"]), 2)
        self.assertEqual(data["innings"][0]["batting_team"], "India")
        self.assertEqual(data["innings"][0]["runs"], 188)
        self.assertTrue(data["innings"][0]["completed"])
        self.assertEqual(data["innings"][1]["batting_team"], "Australia")
        self.assertEqual(data["innings"][1]["target"], 189)
        self.assertFalse(data["innings"][1]["completed"])



    def test_cricbuzz_prefixed_player_fields_and_current_miniscore_priority(self):
        live = {
            "matchHeader": {
                "matchDescription": "South Africa vs England, 1st Test",
                "team1": {"name": "South Africa"},
                "team2": {"name": "England"},
            },
            "miniscore": {
                "status": "South Africa 332-10 (92.2)",
                "batTeam": {"teamName": "South Africa", "teamScore": 332, "teamWkts": 10, "teamOvers": 92.2},
                "currentRunRate": 3.6,
                "batsmanStriker": {
                    "batName": "Aiden Markram", "batRuns": 10, "batBalls": 24,
                    "batFours": 1, "batSixes": 0, "batStrikeRate": 41.67,
                },
                "batsmanNonStriker": {
                    "batName": "Marques Ackerman", "batRuns": 124, "batBalls": 122,
                    "batFours": 14, "batSixes": 1, "batStrikeRate": 101.64,
                },
                "bowlerStriker": {
                    "bowlName": "Ollie Robinson", "bowlOvers": 20.2, "bowlMaidens": 5,
                    "bowlRuns": 69, "bowlWickets": 3, "bowlEconomy": 3.4,
                },
            },
        }
        scorecard = {"scoreCard": [{
            "scoreDetails": {"runs": 332, "wickets": 10, "overs": 92.2, "runRate": 3.6},
            "batTeamDetails": {
                "batTeamName": "South Africa",
                "batsmenData": {
                    "1": {"batName": "Other Batter", "batRuns": 8, "batBalls": 15, "batStrikeRate": 53.33},
                },
            },
            "bowlTeamDetails": {
                "bowlTeamName": "England",
                "bowlersData": {
                    "1": {"bowlName": "Ollie Robinson", "bowlOvers": 20.2, "bowlRuns": 69, "bowlWickets": 3, "bowlEconomy": 3.4},
                    "2": {"bowlName": "Gus Atkinson", "bowlOvers": 21.0, "bowlRuns": 51, "bowlWickets": 4, "bowlEconomy": 2.4},
                },
            },
        }]}
        data = parse_cricbuzz_json(148030, live, scorecard)

        self.assertEqual(data["current_score"], {
            "team": "South Africa", "runs": 332, "wickets": 10, "overs": 92.2,
        })
        self.assertEqual(data["run_rate"], 3.6)
        self.assertEqual(data["batting"][0], {
            "name": "Aiden Markram", "runs": 10, "balls": 24,
            "fours": 1, "sixes": 0, "sr": 41.67,
        })
        self.assertEqual(data["batting"][1]["name"], "Marques Ackerman")
        self.assertEqual(data["batting"][1]["runs"], 124)
        self.assertEqual(data["batting"][1]["balls"], 122)
        self.assertEqual(data["bowling"][0]["name"], "Ollie Robinson")
        self.assertEqual(data["bowling"][0]["wickets"], 3)
        self.assertEqual(data["bowling"][1]["name"], "Gus Atkinson")
        self.assertEqual(data["bowling"][1]["wickets"], 4)


    def test_full_scorecard_preserves_each_innings_batting_bowling_extras_and_fall_of_wickets(self):
        live = {
            "matchHeader": {
                "matchDescription": "West Indies Women vs Pakistan Women, 3rd ODI",
                "team1": {"name": "West Indies Women"},
                "team2": {"name": "Pakistan Women"},
            },
            "miniscore": {"status": "Pakistan Women need 164 runs"},
        }
        scorecard = {"scoreCard": [{
            "scoreDetails": {
                "runs": 163, "wickets": 10, "overs": 37.4, "extras": 6,
                "byes": 0, "legByes": 3, "wides": 3, "noBalls": 0, "penalty": 0,
            },
            "batTeamDetails": {
                "batTeamName": "West Indies Women",
                "batsmenData": {
                    "1": {"batName": "Hayley Matthews", "batRuns": 23, "batBalls": 30,
                          "batFours": 3, "batSixes": 0, "batStrikeRate": 76.67,
                          "outDesc": "c Shawaal Zulfiqar b Nashra Sandhu"},
                    "2": {"batName": "Realeanna Grimmond", "batRuns": 4, "batBalls": 9,
                          "batFours": 0, "batSixes": 0, "batStrikeRate": 44.44,
                          "outDesc": "lbw b Umm-e-Hani"},
                },
            },
            "bowlTeamDetails": {
                "bowlTeamName": "Pakistan Women",
                "bowlersData": {
                    "1": {"bowlName": "Fatima Sana", "bowlOvers": 4.0, "bowlMaidens": 0,
                          "bowlRuns": 20, "bowlWickets": 0, "bowlEconomy": 5.0},
                    "2": {"bowlName": "Umm-e-Hani", "bowlOvers": 8.0, "bowlMaidens": 2,
                          "bowlRuns": 21, "bowlWickets": 4, "bowlEconomy": 2.6},
                },
            },
            "wicketsData": {
                "1": {"wktNum": 1, "batsmanName": "Realeanna Grimmond", "wktRuns": 19, "wktOver": 3.4},
                "2": {"wktNum": 2, "batsmanName": "Hayley Matthews", "wktRuns": 37, "wktOver": 8.5},
            },
        }]}
        data = parse_cricbuzz_json(179465, live, scorecard)
        innings = data["innings"][0]
        self.assertEqual(len(innings["batting"]), 2)
        self.assertEqual(innings["batting"][0]["dismissal"], "c Shawaal Zulfiqar b Nashra Sandhu")
        self.assertEqual(len(innings["bowling"]), 2)
        self.assertEqual(innings["extras_detail"]["leg_byes"], 3)
        self.assertEqual(innings["extras_detail"]["wides"], 3)
        self.assertEqual(innings["legal_balls"], 226)
        self.assertEqual(data["extras"]["total"], 6)
        self.assertEqual(data["fall_of_wickets"], innings["fall_of_wickets"])
        self.assertEqual(innings["fall_of_wickets"][0], {
            "wicket": 1, "batter": "Realeanna Grimmond", "score": 19, "overs": 3.4
        })


if __name__ == "__main__":
    unittest.main()
