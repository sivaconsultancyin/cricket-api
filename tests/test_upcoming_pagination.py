from bs4 import BeautifulSoup

import app.main as main


import pytest


@pytest.fixture(autouse=True)
def reset_upcoming_snapshot_between_tests():
    main._upcoming_snapshot = None
    main._upcoming_snapshot_at = 0.0
    yield
    main._upcoming_snapshot = None
    main._upcoming_snapshot_at = 0.0


def test_upcoming_pagination_cache_isolated_by_query_parameters(monkeypatch):
    homepage = BeautifulSoup("<html></html>", "lxml")
    fixtures = [
        {
            "id": match_id,
            "teams": [],
            "title": f"Team {match_id} vs Opponent {match_id}",
            "status": "Upcoming",
            "match_format": None,
            "start_time": None,
            "match_date": None,
        }
        for match_id in range(101, 108)
    ]

    monkeypatch.setattr(main, "fetch_page", lambda _url: (homepage, None))
    monkeypatch.setattr(main, "extract_live_matches", lambda _soup: fixtures)

    def fake_detail(match_id):
        detail = {
            "title": f"Team {match_id} vs Opponent {match_id}, 1st ODI, 2026",
            "teams": [f"Team {match_id}", f"Opponent {match_id}"],
            "start_time": "9:00 AM LOCAL",
            "match_date": "2026-12-19",
        }
        return homepage, detail, None

    monkeypatch.setattr(main, "fetch_match_detail", fake_detail)
    client = main.create_app().test_client()

    first = client.get("/upcoming-matches?page=1&per_page=5").get_json()
    second = client.get("/upcoming-matches?page=2&per_page=5").get_json()

    assert first["data"]["pagination"]["page"] == 1
    assert second["data"]["pagination"]["page"] == 2
    assert first["data"]["pagination"]["per_page"] == 5
    assert second["data"]["pagination"]["per_page"] == 5
    assert [item["id"] for item in first["data"]["matches"]] == [101, 102, 103, 104, 105]
    assert [item["id"] for item in second["data"]["matches"]] == [106, 107]
    assert all(len(item["teams"]) == 2 for item in first["data"]["matches"])
    assert all(item["match_date"] == "2026-12-19" for item in first["data"]["matches"])


def test_upcoming_enrichment_processes_all_incomplete_fixtures_on_page(monkeypatch):
    homepage = BeautifulSoup("<html></html>", "lxml")
    fixtures = [
        {
            "id": match_id,
            "teams": [],
            "title": f"Team {match_id} vs Opponent {match_id}",
            "status": "Upcoming",
            "match_format": None,
            "start_time": None,
            "match_date": None,
        }
        for match_id in range(201, 209)
    ]

    monkeypatch.setattr(main, "fetch_page", lambda _url: (homepage, None))
    monkeypatch.setattr(main, "extract_live_matches", lambda _soup: fixtures)

    def fake_detail(match_id):
        return homepage, {
            "title": f"Team {match_id} vs Opponent {match_id}, 1st ODI, 2026",
            "teams": [f"Team {match_id}", f"Opponent {match_id}"],
            "start_time": "9:00 AM LOCAL",
            "match_date": "2026-12-19",
        }, None

    monkeypatch.setattr(main, "fetch_match_detail", fake_detail)
    client = main.create_app().test_client()
    response = client.get("/upcoming-matches?page=1&per_page=8").get_json()

    matches = response["data"]["matches"]
    assert len(matches) == 8
    assert all(len(item["teams"]) == 2 for item in matches)
    assert all(item["match_format"] == "ODI" for item in matches)
    assert all(item["match_date"] == "2026-12-19" for item in matches)
