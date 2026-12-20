"""Read-only adapter for ESPN's publicly exposed cricket web data.

This adapter is isolated from the existing Cricbuzz routes so ESPN coverage
can be validated before changing player-facing match IDs or score contracts.
"""
import logging
import re

import requests
from flask import Blueprint, jsonify, request

logger = logging.getLogger(__name__)

ESPN_HEADER_URL = "https://site.api.espn.com/apis/personalized/v2/scoreboard/header"
ESPN_SUMMARY_URL = "https://site.web.api.espn.com/apis/site/v2/sports/cricket/{league_id}/summary"
REQUEST_TIMEOUT = 6
USER_AGENT = "BigDaddyCricketAPI/1.0 (+public ESPN data adapter)"

espn_blueprint = Blueprint("espn_provider", __name__, url_prefix="/providers/espn")


def _status_for(event):
    status = event.get("status") or {}
    status_type = status.get("type") or {}
    state = str(status_type.get("state") or "").lower()
    label = str(
        status_type.get("detail")
        or status_type.get("shortDetail")
        or status_type.get("description")
        or status.get("displayName")
        or ""
    )
    if status_type.get("completed") or state == "post":
        return "Completed"
    if state == "in" or re.search(r"\b(live|in progress|innings break)\b", label, re.I):
        return "Live"
    if state == "pre":
        return "Upcoming"
    return label or "Unknown"


def _team_names(event):
    competitions = event.get("competitions") or []
    competition = competitions[0] if competitions and isinstance(competitions[0], dict) else {}
    competitors = competition.get("competitors") or event.get("competitors") or []
    names = []
    for competitor in competitors:
        if not isinstance(competitor, dict):
            continue
        team = competitor.get("team") or {}
        name = (
            team.get("displayName")
            or team.get("name")
            or competitor.get("displayName")
            or competitor.get("name")
        )
        if name and str(name) not in names:
            names.append(str(name))
    return names[:2]


def _is_test_match(text):
    return bool(re.search(
        r"\b(?:only\s+)?(?:unofficial\s+)?test\b|\bfirst[- ]class\b|\bfour[- ]day\b",
        text or "",
        re.I,
    ))


def _match_format(text):
    if re.search(r"\b(?:only\s+)?(?:unofficial\s+)?test\b", text or "", re.I):
        return "TEST"
    if re.search(r"\b(first[- ]class|four[- ]day)\b", text or "", re.I):
        return "FIRST_CLASS"
    match = re.search(r"\b(T20I|ODI|T20|OD|THE HUNDRED|100)\b", text or "", re.I)
    if not match:
        return None
    value = match.group(1).upper()
    return "ODI" if value == "OD" else ("HUNDRED" if value in ("100", "THE HUNDRED") else value)


def extract_espn_matches(payload):
    """Normalize match cards from the personalized cricket scoreboard header."""
    result = []
    sports = payload.get("sports") if isinstance(payload, dict) else None
    if not isinstance(sports, list):
        return result

    seen = set()
    for sport in sports:
        if not isinstance(sport, dict):
            continue
        for league in sport.get("leagues") or []:
            if not isinstance(league, dict):
                continue
            league_id = league.get("id") or league.get("slug")
            league_name = league.get("name") or league.get("shortName") or "Cricket"
            events = league.get("events") or []
            if isinstance(events, dict):
                events = list(events.values())
            for event in events:
                if not isinstance(event, dict):
                    continue
                event_id = event.get("id") or event.get("eventId")
                if event_id is None or str(event_id) in seen:
                    continue
                teams = _team_names(event)
                title = event.get("name") or event.get("shortName")
                if not title and len(teams) == 2:
                    title = f"{teams[0]} vs {teams[1]}"
                title = str(title or league_name)
                context = " ".join((title, str(league_name), str(event.get("format") or "")))
                seen.add(str(event_id))
                result.append({
                    "id": str(event_id),
                    "league_id": str(league_id) if league_id is not None else None,
                    "league": str(league_name),
                    "title": title,
                    "teams": teams,
                    "status": _status_for(event),
                    "start_time": event.get("date") or event.get("startDate"),
                    "match_format": _match_format(context),
                    "source": "ESPN",
                })
    return result


def fetch_espn_header():
    response = requests.get(
        ESPN_HEADER_URL,
        params={"sport": "cricket", "region": "in", "tz": "Asia/Calcutta"},
        headers={"Accept": "application/json", "User-Agent": USER_AGENT},
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("ESPN returned a non-object response")
    return payload


def fetch_espn_summary(league_id, event_id):
    response = requests.get(
        ESPN_SUMMARY_URL.format(league_id=league_id),
        params={"contentorigin": "espn", "event": event_id, "lang": "en", "region": "in"},
        headers={"Accept": "application/json", "User-Agent": USER_AGENT},
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("ESPN returned a non-object match summary")
    return payload


@espn_blueprint.get("/matches")
def espn_matches():
    """Diagnostic listing endpoint; does not replace existing player routes."""
    status_filter = request.args.get("status", "all").strip().lower()
    if status_filter not in {"all", "live", "upcoming", "completed"}:
        return jsonify({
            "success": False,
            "error": "INVALID_STATUS",
            "message": "status must be all, live, upcoming, or completed",
        }), 400
    try:
        matches = extract_espn_matches(fetch_espn_header())
        if status_filter != "all":
            matches = [match for match in matches if match["status"].lower() == status_filter]
        return jsonify({
            "success": True,
            "source": "ESPN",
            "count": len(matches),
            "matches": matches,
            "note": (
                "Public ESPN web data; coverage and fields vary by competition. "
                "This diagnostic endpoint is not yet wired into player-facing routes."
            ),
        })
    except (requests.RequestException, ValueError) as exc:
        logger.warning("ESPN cricket header unavailable: %s", exc)
        return jsonify({
            "success": False,
            "source": "ESPN",
            "error": "PROVIDER_UNAVAILABLE",
            "message": "ESPN cricket match discovery is temporarily unavailable",
        }), 502


@espn_blueprint.get("/summary")
def espn_summary():
    """Fetch an ESPN match summary using its ESPN league and event identifiers."""
    league_id = request.args.get("league_id", "").strip()
    event_id = request.args.get("event_id", "").strip()
    if not league_id.isdigit() or not event_id.isdigit():
        return jsonify({
            "success": False,
            "error": "INVALID_IDS",
            "message": "league_id and event_id must be numeric ESPN identifiers",
        }), 400
    try:
        payload = fetch_espn_summary(league_id, event_id)
        return jsonify({
            "success": True,
            "source": "ESPN",
            "league_id": league_id,
            "event_id": event_id,
            "data": payload,
        })
    except (requests.RequestException, ValueError) as exc:
        logger.warning("ESPN cricket summary unavailable for %s/%s: %s", league_id, event_id, exc)
        return jsonify({
            "success": False,
            "source": "ESPN",
            "error": "PROVIDER_UNAVAILABLE",
            "message": "ESPN match summary is temporarily unavailable",
        }), 502
