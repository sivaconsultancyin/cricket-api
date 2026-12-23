"""Cricbuzz-only field-level recovery for incomplete cricket match data.

The recovery engine never switches providers. It checks alternate Cricbuzz
match-centre representations and fills only missing fields, preserving valid
primary-source values. It rejects HTML pages whose canonical Match ID differs.
"""
import logging
import re

from bs4 import BeautifulSoup

from . import scraper

logger = logging.getLogger(__name__)

HTML_FALLBACK_PATHS = (
    "/live-cricket-scorecard/{match_id}",
    "/live-cricket-scores/{match_id}",
    "/cricket-match-facts/{match_id}",
)
MOBILE_FALLBACK_PATHS = (
    "https://m.cricbuzz.com/live-cricket-scorecard/{match_id}",
    "https://m.cricbuzz.com/live-cricket-scores/{match_id}",
)


def _missing(value):
    return value is None or value == "" or value == [] or value == {}


def _merge_dict(primary, fallback):
    merged = dict(primary or {})
    for key, value in (fallback or {}).items():
        if key not in merged or _missing(merged.get(key)):
            if not _missing(value):
                merged[key] = value
        elif isinstance(merged.get(key), dict) and isinstance(value, dict):
            merged[key] = _merge_dict(merged[key], value)
    return merged


def _merge_rows(primary, fallback, identity_keys):
    rows = [dict(row) for row in (primary or []) if isinstance(row, dict)]
    positions = {}
    for index, row in enumerate(rows):
        identity = next((str(row.get(key)).strip().casefold()
                         for key in identity_keys if row.get(key) not in (None, "")), None)
        if identity is not None:
            positions[identity] = index

    for row in fallback or []:
        if not isinstance(row, dict):
            continue
        identity = next((str(row.get(key)).strip().casefold()
                         for key in identity_keys if row.get(key) not in (None, "")), None)
        if identity is not None and identity in positions:
            index = positions[identity]
            rows[index] = _merge_dict(rows[index], row)
        else:
            rows.append(dict(row))
            if identity is not None:
                positions[identity] = len(rows) - 1
    return rows


def _merge_match(primary, fallback):
    result = dict(primary or {})
    fallback = fallback or {}
    for key, value in fallback.items():
        if key in ("match_id", "data_recovery") or _missing(value):
            continue
        current = result.get(key)
        if _missing(current):
            result[key] = value
        elif isinstance(current, dict) and isinstance(value, dict):
            result[key] = _merge_dict(current, value)
        elif isinstance(current, list) and isinstance(value, list):
            identities = {
                "batting": ("name", "player_id"),
                "bowling": ("name", "player_id"),
                "innings": ("innings_number", "innings_id"),
                "ball_by_ball": ("event_id", "ball_id", "delivery_id", "id"),
                "probability_timeline": ("event_id", "over", "ball"),
                "fall_of_wickets": ("wicket", "wicket_number"),
            }.get(key, ("id", "name"))
            result[key] = _merge_rows(current, value, identities)
    return result


def _page_matches_requested_id(soup, match_id):
    canonical = soup.find("link", rel="canonical")
    og_url = soup.find("meta", property="og:url")
    page_url = ((canonical.get("href") if canonical else None)
                or (og_url.get("content") if og_url else None) or "")
    found = re.search(
        r"/(?:live-cricket-scorecard|live-cricket-scores|cricket-match-facts)/(\d+)(?:/|$)",
        page_url, re.I,
    )
    if found and str(found.group(1)) != str(match_id):
        logger.warning(
            "Recovery rejected Cricbuzz page with mismatched Match ID requested=%s returned=%s",
            match_id, found.group(1),
        )
        return False
    return True


def _missing_fields(data):
    fields = []
    for field in (
        "title", "teams", "status", "match_format", "start_time", "current_score",
        "run_rate", "innings", "batting", "bowling", "ball_by_ball",
        "probability_timeline", "extras", "fall_of_wickets",
    ):
        value = data.get(field)
        if _missing(value):
            fields.append(field)

    if data.get("status") == "Unknown" and "status" not in fields:
        fields.append("status")
    teams = data.get("teams")
    if isinstance(teams, list) and len(teams) < 2 and "teams" not in fields:
        fields.append("teams")

    score = data.get("current_score")
    if isinstance(score, dict) and any(_missing(score.get(key)) for key in ("runs", "wickets", "overs")):
        if "current_score" not in fields:
            fields.append("current_score")

    batting = data.get("batting")
    if isinstance(batting, list) and any(
        any(_missing(row.get(key)) for key in ("runs", "balls", "fours", "sixes", "sr"))
        for row in batting if isinstance(row, dict)
    ) and "batting" not in fields:
        fields.append("batting")

    bowling = data.get("bowling")
    if isinstance(bowling, list) and any(
        any(_missing(row.get(key)) for key in ("overs", "maidens", "runs", "wickets", "econ"))
        for row in bowling if isinstance(row, dict)
    ) and "bowling" not in fields:
        fields.append("bowling")
    return fields


def recover_match_data(match_id, primary_data):
    """Recover null/empty fields from Cricbuzz JSON/HTML variants only."""
    try:
        normalized_id = int(match_id)
    except (TypeError, ValueError):
        return primary_data

    data = dict(primary_data or {})
    returned_id = data.get("match_id")
    if returned_id is not None and str(returned_id) != str(normalized_id):
        logger.error("Recovery rejected mismatched primary Match ID requested=%s returned=%s",
                     normalized_id, returned_id)
        return primary_data

    missing = _missing_fields(data)
    if not missing:
        return data

    attempted = []
    recovered = []
    logger.info("Cricbuzz recovery started match_id=%s missing=%s", normalized_id, ",".join(missing))

    if "ball_by_ball" in missing or "probability_timeline" in missing:
        source = "cricbuzz_match_commentary_json"
        attempted.append(source)
        payload, error = scraper.fetch_json(
            f"{scraper.Config.CRICBUZZ_URL}/api/mcenter/comm/{normalized_id}"
        )
        if isinstance(payload, dict):
            parsed = scraper.parse_cricbuzz_json(normalized_id, payload, None) or {}
            before = set(_missing_fields(data))
            data = _merge_match(data, parsed)
            recovered.extend(field for field in before
                             if not _missing(data.get(field)) and field not in recovered)
        elif error:
            logger.warning("Cricbuzz recovery commentary unavailable match_id=%s error=%s",
                           normalized_id, error)

    paths = list(HTML_FALLBACK_PATHS) + [
        url.replace("{match_id}", str(normalized_id))
        for url in MOBILE_FALLBACK_PATHS
    ]
    for path in paths:
        missing = _missing_fields(data)
        if not missing:
            break
        if path.startswith("https://"):
            url = path
        else:
            url = f"{scraper.Config.CRICBUZZ_URL}{path.format(match_id=normalized_id)}"
        source = "cricbuzz_html:" + url.split("cricbuzz.com", 1)[-1]
        attempted.append(source)
        soup, error = scraper.fetch_page(url)
        if soup is None or not callable(getattr(soup, "find", None)):
            logger.debug("Cricbuzz recovery page unavailable match_id=%s source=%s error=%s",
                         normalized_id, source, error)
            continue
        if not _page_matches_requested_id(soup, normalized_id):
            continue
        fallback = scraper.extract_match_data(soup)
        fallback["match_id"] = normalized_id
        before = set(missing)
        data = _merge_match(data, fallback)
        recovered.extend(field for field in before
                         if not _missing(data.get(field)) and field not in recovered)

    data["match_id"] = normalized_id
    unresolved = _missing_fields(data)
    data["data_recovery"] = {
        "provider": "Cricbuzz",
        "attempted_sources": attempted,
        "recovered_fields": recovered,
        "unresolved_fields": unresolved,
    }
    logger.info(
        "Cricbuzz recovery finished match_id=%s recovered=%s unresolved=%s",
        normalized_id, ",".join(recovered) or "none", ",".join(unresolved) or "none",
    )
    return data


__all__ = ["recover_match_data"]
