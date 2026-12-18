from app.scraper import clean_team_name, extract_match_format, is_test_match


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
