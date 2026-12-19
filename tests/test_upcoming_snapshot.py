from bs4 import BeautifulSoup

import app.main as main


def test_upcoming_pages_share_one_snapshot_and_stable_total(monkeypatch):
    homepage = BeautifulSoup("<html></html>", "lxml")
    fixtures = [
        {
            "id": 301,
            "teams": ["A", "B"],
            "title": "A vs B, 1st ODI, 2026",
            "status": "Upcoming",
            "match_format": "ODI",
            "start_time": "9:00 AM LOCAL",
            "match_date": "2026-12-19",
        },
        {
            "id": 302,
            "teams": ["C", "D"],
            "title": "C vs D, Big Bash League 2026",
            "status": "Upcoming",
            "match_format": "League/Domestic",
            "start_time": "10:00 AM LOCAL",
            "match_date": "2026-12-19",
        },
        {
            "id": 303,
            "teams": ["E", "F"],
            "title": "E vs F, 2nd ODI, 2026",
            "status": "Upcoming",
            "match_format": "ODI",
            "start_time": "11:00 AM LOCAL",
            "match_date": "2026-12-19",
        },
        {
            "id": 304,
            "teams": ["G", "H"],
            "title": "G vs H, T20 League 2026",
            "status": "Upcoming",
            "match_format": "T20",
            "start_time": "12:00 PM LOCAL",
            "match_date": "2026-12-19",
        },
        {
            "id": 399,
            "teams": ["Softball A", "Softball B"],
            "title": "Softball A vs Softball B, Indian Softball Cricket League 2026",
            "status": "Upcoming",
            "match_format": None,
            "start_time": "1:00 PM LOCAL",
            "match_date": "2026-12-19",
        },
    ]
    fetch_calls = []
    monkeypatch.setattr(main, "_upcoming_snapshot", None)
    monkeypatch.setattr(main, "_upcoming_snapshot_at", 0.0)
    monkeypatch.setattr(main, "fetch_page", lambda url: (fetch_calls.append(url) or homepage, None))
    monkeypatch.setattr(main, "extract_live_matches", lambda _soup: fixtures)

    client = main.create_app().test_client()
    page1 = client.get("/upcoming-matches?page=1&per_page=2").get_json()["data"]
    page2 = client.get("/upcoming-matches?page=2&per_page=2").get_json()["data"]

    assert page1["pagination"]["total"] == page2["pagination"]["total"] == 4
    assert page1["pagination"]["total_pages"] == page2["pagination"]["total_pages"] == 2
    assert [item["id"] for item in page1["matches"]] == [301, 302]
    assert [item["id"] for item in page2["matches"]] == [303, 304]
    assert all(item["id"] != 399 for item in page1["matches"] + page2["matches"])
    assert len(fetch_calls) == 1


def test_softball_filter_is_case_insensitive_and_does_not_match_regular_cricket():
    from app.scraper import is_softball_match

    assert is_softball_match("Jharkhand Vanguard vs Hima Hawks, Indian Softball Cricket League")
    assert is_softball_match("Team A vs Team B", {"seriesName": "National SOFTBALL Cup"})
    assert not is_softball_match("India vs Sri Lanka, 3rd ODI")
    assert not is_softball_match("Melbourne Stars vs Sydney Sixers, Big Bash League")
