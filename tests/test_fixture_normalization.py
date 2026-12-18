from bs4 import BeautifulSoup

from app.scraper import (
    clean_team_name,
    extract_match_date,
    extract_match_date_from_page,
    extract_match_format,
    is_test_match,
)


def test_team_name_aliases_preserve_valid_spellings():
    assert clean_team_name("Puduchery") == "Puducherry"
    assert clean_team_name("Puducherry") == "Puducherry"
    assert clean_team_name("Asam") == "Assam"
    assert clean_team_name("Assam") == "Assam"
    assert clean_team_name("Utar Pradesh") == "Uttar Pradesh"
    assert clean_team_name("Uttar Pradesh") == "Uttar Pradesh"


def test_match_format_detection():
    assert extract_match_format("India vs Sri Lanka, 3rd ODI") == "ODI"
    assert extract_match_format("India vs Australia, 1st T20I") == "T20I"
    assert extract_match_format("Stars vs Strikers, Big Bash League") == "League/Domestic"
    assert extract_match_format("India A vs England A, unofficial Test") is None


def test_test_match_filter():
    assert is_test_match("India A Women vs England A Women, Only unofficial Test")
    assert not is_test_match("India Women vs England Women, 2nd ODI")


def test_match_date_uses_source_epoch_or_iso_only():
    assert extract_match_date({"startDate": "2026-12-19T04:00:00Z"}) == "2026-12-19"
    assert extract_match_date({"startDate": "1797652800000"}) is not None
    assert extract_match_date({"startDate": "9:30 AM LOCAL, 4:00 AM GMT"}) is None
    assert extract_match_date({}) is None


def test_match_date_parses_cricbuzz_scorecard_date_time_label():
    html = """
    <html><body>
      <h1>India vs Sri Lanka, 3rd ODI, Sri Lanka tour of India, 2026</h1>
      <div>Date &amp; Time: Saturday, December 19, 2:00 PM LOCAL</div>
    </body></html>
    """
    soup = BeautifulSoup(html, "lxml")
    assert extract_match_date_from_page(
        soup,
        title="India vs Sri Lanka, 3rd ODI, Sri Lanka tour of India, 2026",
    ) == "2026-12-19"


def test_match_date_parses_abbreviated_weekday_label_with_colon():
    html = """
    <html><body>
      <h1>South Africa Women vs India Women, 2nd ODI, 2026</h1>
      <div>Date: Sat, December 19</div>
    </body></html>
    """
    soup = BeautifulSoup(html, "lxml")
    assert extract_match_date_from_page(
        soup,
        title="South Africa Women vs India Women, 2nd ODI, 2026",
    ) == "2026-12-19"


def test_match_date_parses_match_starts_at_without_date_label():
    html = """
    <html><body>
      <h1>India vs Sri Lanka, 3rd ODI, Sri Lanka tour of India, 2026</h1>
      <div>Match starts at Dec 19, 08:30 GMT</div>
    </body></html>
    """
    soup = BeautifulSoup(html, "lxml")
    assert extract_match_date_from_page(
        soup,
        title="India vs Sri Lanka, 3rd ODI, Sri Lanka tour of India, 2026",
    ) == "2026-12-19"


def test_match_date_does_not_infer_from_relative_today_label():
    html = """
    <html><body>
      <h1>India vs Sri Lanka, 3rd ODI, Sri Lanka tour of India, 2026</h1>
      <div>Date: Tomorrow</div>
      <div>Time: 2:00 PM LOCAL</div>
    </body></html>
    """
    soup = BeautifulSoup(html, "lxml")
    assert extract_match_date_from_page(
        soup,
        title="India vs Sri Lanka, 3rd ODI, Sri Lanka tour of India, 2026",
    ) is None
