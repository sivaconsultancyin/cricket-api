from app.scraper import parse_cricbuzz_json


def test_parse_cricbuzz_win_probability_from_provider_payload():
    teams = ["Punjab Golden Fighters", "Coral Strikers Lakshadweep"]
    payload = {
        "matchHeader": {
            "matchDescription": "108th Match, Group D",
            "matchFormat": "T20",
            "team1": {"name": teams[0]},
            "team2": {"name": teams[1]},
        },
        "miniscore": {"status": "Punjab Golden Fighters need 37 runs in 34 balls"},
        "matchCommentary": {
            "winProbability": {
                teams[0]: "64.2%",
                teams[1]: "35.8%",
            },
            "probabilityTimeline": [
                {"over": 3.2, "team1": 64.2, "team2": 35.8},
            ],
        },
    }

    parsed = parse_cricbuzz_json(179280, payload, payload)

    assert parsed["win_probability"] == {teams[0]: 64.2, teams[1]: 35.8}
    assert parsed["probability_timeline"] == [{"over": 3.2, "team1": 64.2, "team2": 35.8}]


def test_parse_cricbuzz_keeps_probability_null_when_provider_omits_it():
    payload = {
        "matchHeader": {
            "matchDescription": "108th Match, Group D",
            "matchFormat": "T20",
            "team1": {"name": "Punjab Golden Fighters"},
            "team2": {"name": "Coral Strikers Lakshadweep"},
        },
        "miniscore": {},
    }

    parsed = parse_cricbuzz_json(179280, payload, payload)

    assert parsed["win_probability"] is None
    assert parsed["probability_timeline"] == []
