from bs4 import BeautifulSoup

from app.scraper import clean_team_name, extract_match_data, extract_match_format, is_test_match
from app.main import _is_softball_match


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


def test_excludes_softball_but_keeps_womens_cricket():
    assert _is_softball_match({
        "title": "India vs Australia Softball Championship",
        "teams": ["India", "Australia"],
        "match_format": "T20",
    })
    assert _is_softball_match({
        "title": "Regional Soft Ball League",
        "teams": ["Club A", "Club B"],
        "match_format": "T20",
    })
    assert _is_softball_match({
        "title": "City League",
        "sport": "Softball",
        "teams": ["A", "B"],
    })
    assert not _is_softball_match({
        "title": "India Women vs Australia Women, 2nd T20I",
        "teams": ["India Women", "Australia Women"],
        "match_format": "T20",
    })
