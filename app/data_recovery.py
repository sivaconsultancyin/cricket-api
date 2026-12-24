"""Cricbuzz-only field-level recovery for incomplete cricket match data."""
import logging
import re
import time
from threading import Lock

from . import scraper

logger = logging.getLogger(__name__)

# Recovery endpoints are much heavier than primary score JSON. Prevent
# persistently absent optional fields from triggering several provider
# requests on every score refresh.
_RECOVERY_COOLDOWN_SECONDS = 120.0
_recovery_lock = Lock()
_last_recovery_attempt = {}

HTML_FALLBACK_PATHS = (
    "/live-cricket-scorecard/{match_id}",
    "/live-cricket-scores/{match_id}",
    "/cricket-match-facts/{match_id}",
)
MOBILE_FALLBACK_PATHS = (
    "https://m.cricbuzz.com/live-cricket-scorecard/{match_id}",
    "https://m.cricbuzz.com/live-cricket-scores/{match_id}",
)

PLAYER_BATTING_FIELDS = ("runs", "balls", "fours", "sixes", "sr")
PLAYER_BOWLING_FIELDS = ("overs", "maidens", "runs", "wickets", "econ")


def _missing(value):
    return value is None or value == "" or value == [] or value == {}


def _identity(row, keys):
    return next((str(row.get(key)).strip().casefold()
                 for key in keys if row.get(key) not in (None, "")), None)


def _row_keys(field):
    return {
        "batting": ("name", "player_id"),
        "bowling": ("name", "player_id"),
        "batsmen": ("name", "player_id"),
        "bowlers": ("name", "player_id"),
        "innings": ("innings_number", "innings_id"),
        "ball_by_ball": ("event_id", "ball_id", "delivery_id", "id"),
        "probability_timeline": ("event_id", "over", "ball"),
        "fall_of_wickets": ("wicket", "wicket_number"),
    }.get(field, ("id", "name"))


def _merge_value(primary, fallback, field=None):
    if _missing(primary):
        return fallback if not _missing(fallback) else primary
    if isinstance(primary, dict) and isinstance(fallback, dict):
        return _merge_dict(primary, fallback)
    if isinstance(primary, list) and isinstance(fallback, list):
        return _merge_rows(primary, fallback, _row_keys(field))
    return primary


def _merge_dict(primary, fallback):
    merged = dict(primary or {})
    for key, value in (fallback or {}).items():
        if key not in merged or _missing(merged.get(key)):
            if not _missing(value):
                merged[key] = value
        else:
            merged[key] = _merge_value(merged[key], value, key)
    return merged


def _merge_rows(primary, fallback, identity_keys):
    rows = [dict(row) for row in (primary or []) if isinstance(row, dict)]
    positions = {}
    for index, row in enumerate(rows):
        identity = _identity(row, identity_keys)
        if identity is not None:
            positions[identity] = index

    for row in fallback or []:
        if not isinstance(row, dict):
            continue
        identity = _identity(row, identity_keys)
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
    for key, value in (fallback or {}).items():
        if key in ("match_id", "data_recovery") or _missing(value):
            continue
        if key not in result or _missing(result.get(key)):
            result[key] = value
        else:
            result[key] = _merge_value(result[key], value, key)
    return result


def _page_matches_requested_id(soup, match_id):
    """Require an explicit canonical/OG Cricbuzz Match ID; fail closed."""
    canonical = soup.find("link", rel="canonical")
    og_url = soup.find("meta", property="og:url")
    page_url = ((canonical.get("href") if canonical else None)
                or (og_url.get("content") if og_url else None) or "")
    found = re.search(
        r"/(?:live-cricket-scorecard|live-cricket-scores|cricket-match-facts)/(\d+)(?:/|$)",
        page_url, re.I,
    )
    if not found or str(found.group(1)) != str(match_id):
        logger.warning(
            "Recovery rejected Cricbuzz page without matching canonical Match ID requested=%s url=%s",
            match_id, page_url or "missing",
        )
        return False
    return True


def _payload_matches_requested_id(payload, match_id):
    """Find and validate an explicit Match ID in Cricbuzz JSON structures."""
    found_ids = set()

    def walk(value):
        if isinstance(value, dict):
            for key in ("matchId", "match_id", "matchID"):
                candidate = value.get(key)
                if candidate not in (None, ""):
                    found_ids.add(str(candidate))
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(payload)
    return found_ids == {str(match_id)}


def _player_rows_incomplete(rows, required):
    return isinstance(rows, list) and any(
        isinstance(row, dict) and any(_missing(row.get(key)) for key in required)
        for row in rows
    )


def _innings_incomplete(innings):
    if not isinstance(innings, list):
        return False
    for item in innings:
        if not isinstance(item, dict):
            continue
        if any(_missing(item.get(key)) for key in ("runs", "wickets", "overs")):
            return True
        if _player_rows_incomplete(item.get("batting"), PLAYER_BATTING_FIELDS):
            return True
        if _player_rows_incomplete(item.get("bowling"), PLAYER_BOWLING_FIELDS):
            return True
        extras = item.get("extras_detail")
        if isinstance(extras, dict) and any(
            _missing(extras.get(key)) for key in ("byes", "leg_byes", "wides", "no_balls", "penalty", "total")
        ):
            return True
    return False


def _missing_fields(data):
    fields = []
    for field in (
        "title", "teams", "status", "match_format", "start_time", "current_score",
        "run_rate", "innings", "batting", "bowling", "ball_by_ball",
        "probability_timeline", "extras", "fall_of_wickets",
    ):
        if _missing(data.get(field)):
            fields.append(field)

    if data.get("status") == "Unknown" and "status" not in fields:
        fields.append("status")
    teams = data.get("teams")
    if isinstance(teams, list) and len(teams) < 2 and "teams" not in fields:
        fields.append("teams")

    score = data.get("current_score")
    if isinstance(score, dict) and any(
        _missing(score.get(key)) for key in ("runs", "wickets", "overs")
    ) and "current_score" not in fields:
        fields.append("current_score")

    batting = data.get("batting")
    if _player_rows_incomplete(batting, PLAYER_BATTING_FIELDS) and "batting" not in fields:
        fields.append("batting")
    bowling = data.get("bowling")
    if _player_rows_incomplete(bowling, PLAYER_BOWLING_FIELDS) and "bowling" not in fields:
        fields.append("bowling")
    if _innings_incomplete(data.get("innings")) and "innings" not in fields:
        fields.append("innings")

    extras = data.get("extras")
    if isinstance(extras, dict) and any(
        _missing(value) for value in extras.values()
    ) and "extras" not in fields:
        fields.append("extras")
    return fields


def recover_match_data(match_id, primary_data):
    """Recover missing fields from verified Cricbuzz JSON/HTML variants only."""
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

    now = time.monotonic()
    with _recovery_lock:
        last_attempt = _last_recovery_attempt.get(normalized_id, 0.0)
        if last_attempt and now - last_attempt < _RECOVERY_COOLDOWN_SECONDS:
            return data
        _last_recovery_attempt[normalized_id] = now

    attempted = []
    recovered = []
    logger.info("Cricbuzz recovery started match_id=%s missing=%s", normalized_id, ",".join(missing))

    if "ball_by_ball" in missing or "probability_timeline" in missing or "innings" in missing:
        source = "cricbuzz_match_commentary_json"
        attempted.append(source)
        payload, error = scraper.fetch_json(
            f"{scraper.Config.CRICBUZZ_URL}/api/mcenter/comm/{normalized_id}"
        )
        if isinstance(payload, dict) and _payload_matches_requested_id(payload, normalized_id):
            parsed = scraper.parse_cricbuzz_json(normalized_id, payload, None) or {}
            before = set(_missing_fields(data))
            data = _merge_match(data, parsed)
            recovered.extend(field for field in before
                             if field not in _missing_fields(data) and field not in recovered)
        elif payload:
            logger.warning("Cricbuzz commentary rejected: Match ID missing/mismatched requested=%s",
                           normalized_id)
        elif error:
            logger.warning("Cricbuzz recovery commentary unavailable match_id=%s error=%s",
                           normalized_id, error)

    paths = list(HTML_FALLBACK_PATHS) + [
        url.replace("{match_id}", str(normalized_id)) for url in MOBILE_FALLBACK_PATHS
    ]
    for path in paths:
        missing = _missing_fields(data)
        if not missing:
            break
        url = path if path.startswith("https://") else (
            f"{scraper.Config.CRICBUZZ_URL}{path.format(match_id=normalized_id)}"
        )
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
                         if field not in _missing_fields(data) and field not in recovered)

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
