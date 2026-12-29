from bs4 import BeautifulSoup

from app.scraper import (
    clean_team_name, extract_live_matches, extract_match_data,
    extract_match_format, is_excluded_cricket_fixture, is_test_match,
)


def test_filters_unofficial_test_from_title():
    assert is_test_match(
        "India A Women vs England A Women, Only unofficial Test, England A Women tour"
    )


def test_filters_test_from_structured_metadata():
    assert is_test_match(
        "India A Women vs England A Women",
        {"matchDesc": "Only unofficial Test", "matchFormat": "TEST"},
    )


def test_keeps_limited_overs_formats():
    assert not is_test_match(
        "India Women vs England Women, 2nd ODI",
        {"matchFormat": "ODI"},
    )
    assert not is_test_match(
        "India vs Australia, 1st T20I",
        {"matchFormat": "T20"},
    )


def test_preserves_women_in_team_names():
    assert clean_team_name("India A Women") == "India A Women"
    assert clean_team_name("England A Women") == "England A Women"


def test_marks_empty_scorecard_unavailable():
    soup = BeautifulSoup("<html><head><title>India vs Australia</title></head><body></body></html>", "lxml")
    data = extract_match_data(soup)
    assert data["scorecard_available"] is False
    assert data["scorecard_status"] == "unavailable"



def test_team_name_normalization_does_not_collapse_valid_repeated_letters():
    assert clean_team_name("Puducherry") == "Puducherry"
    assert clean_team_name("Assam") == "Assam"
    assert clean_team_name("Uttar Pradesh") == "Uttar Pradesh"


def test_known_cricbuzz_team_spelling_variants_are_corrected():
    assert clean_team_name("Puduchery") == "Puducherry"
    assert clean_team_name("Asam") == "Assam"
    assert clean_team_name("Utar Pradesh") == "Uttar Pradesh"



def test_detects_match_formats():
    assert extract_match_format("India vs Sri Lanka, 3rd ODI") == "ODI"
    assert extract_match_format("Stars vs Strikers, Big Bash League") == "League/Domestic"
    assert extract_match_format("India A vs England A, unofficial Test") == "TEST"



def test_format_detection_does_not_leak_neighbouring_test_badges():
    assert extract_match_format(
        "Thailand vs Uzbekistan, 3rd T20I",
        {"matchFormat": "TEST"},
    ) == "T20I"
    assert extract_match_format(
        "BRH vs ADS, 15th Match",
        {"seriesName": "Big Bash League"},
    ) == "League/Domestic"
    assert extract_match_format(
        "NWEST vs DOL, 28th Match",
        {"matchFormat": "FIRST_CLASS"},
    ) == "FIRST_CLASS"
    assert extract_match_format(
        "Australia vs New Zealand, 3rd Test",
    ) == "TEST"
    assert extract_match_format(
        "Regional Softball League",
        {"sport": "Softball"},
    ) == "SOFTBALL"
    assert is_excluded_cricket_fixture("Regional Softball League", {"sport": "Softball"})
    assert is_excluded_cricket_fixture("India vs Karnataka, Vijay Hazare Trophy Elite")
    assert is_excluded_cricket_fixture("Mumbai vs Tamil Nadu, Vijay Hazare Trophy Plate")
    assert is_excluded_cricket_fixture("Karnataka vs Mumbai, Ranji Trophy Elite")
    assert not is_excluded_cricket_fixture("Mumbai Indians vs Chennai Super Kings, IPL")
    assert not is_excluded_cricket_fixture("Sydney Sixers vs Perth Scorchers, Big Bash League")
    assert not is_excluded_cricket_fixture("Lahore Qalandars vs Karachi Kings, PSL")
    assert not is_excluded_cricket_fixture("Australia vs England, 1st Test")
    assert extract_match_format(
        "Team A vs Team B",
        {"seriesName": "Ranji Trophy"},
    ) == "FIRST_CLASS"


def test_publishes_tests_but_excludes_softball_domestic_and_first_class():
    soup = BeautifulSoup("""
        <html><body>
          <a href="/live-cricket-scores/101" title="India vs Australia, 1st Test">India vs Australia, 1st Test</a>
          <a href="/live-cricket-scores/102" title="Club A vs Club B, Regional Softball League">Club A vs Club B, Regional Softball League</a>
          <a href="/live-cricket-scores/103" title="County A vs County B, Four-Day First-Class Match">County A vs County B, Four-Day First-Class Match</a>
          <a href="/live-cricket-scores/104" title="Karnataka vs Mumbai, Vijay Hazare Trophy Elite">Karnataka vs Mumbai, Vijay Hazare Trophy Elite</a>
          <a href="/live-cricket-scores/105" title="Mumbai Indians vs Chennai Super Kings, IPL">Mumbai Indians vs Chennai Super Kings, IPL</a>
        </body></html>
    """, "lxml")

    matches = {item["id"]: item for item in extract_live_matches(soup)}

    assert matches[101]["match_format"] == "TEST"
    assert 102 not in matches
    assert 103 not in matches
    assert 104 not in matches
    assert 105 in matches
