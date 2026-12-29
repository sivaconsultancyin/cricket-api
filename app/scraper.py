import re
import json
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse, parse_qsl, urlencode, urlunparse
import random
import time
import requests
import logging
from bs4 import BeautifulSoup
from .config import Config
from .predictions import extract_ball_events

logger = logging.getLogger(__name__)

def get_random_agent():
    return random.choice(Config.USER_AGENTS)


def _strip_next_data_query(url):
    """Remove Next.js transport-only _rsc query values from HTML page URLs."""
    parsed = urlparse(url)
    query = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True)
             if key.lower() != "_rsc"]
    return urlunparse(parsed._replace(query=urlencode(query, doseq=True)))


def fetch_page(url):
    """Fetch one Cricbuzz HTML page with bounded, same-site redirects.

    requests follows redirects by default and can spend many hops in a
    provider redirect loop. Follow at most three unique HTTPS Cricbuzz URLs.
    """
    headers = {
        'User-Agent': get_random_agent(),
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.5',
        'Cache-Control': 'no-cache'
    }
    current_url = _strip_next_data_query(url)
    visited = set()
    try:
        for hop in range(4):
            parsed = urlparse(current_url)
            host = (parsed.hostname or "").lower()
            if parsed.scheme != "https" or not (host == "cricbuzz.com" or host.endswith(".cricbuzz.com")):
                logger.warning("Blocked non-Cricbuzz or non-HTTPS redirect target: %s", current_url)
                return None, "redirect_blocked"
            canonical_url = _strip_next_data_query(current_url)
            if canonical_url in visited:
                logger.warning("Cricbuzz redirect loop detected for %s", canonical_url)
                return None, "redirect_loop"
            visited.add(canonical_url)
            current_url = canonical_url

            resp = requests.get(
                current_url,
                headers=headers,
                timeout=Config.HTML_REQUEST_TIMEOUT,
                allow_redirects=False,
            )
            if resp.is_redirect or resp.is_permanent_redirect:
                location = resp.headers.get("Location")
                if not location or hop >= 3:
                    logger.warning("Cricbuzz redirect limit reached for %s", url)
                    return None, "redirect_limit"
                current_url = _strip_next_data_query(urljoin(current_url, location))
                continue

            resp.raise_for_status()
            logger.debug("Fetched %s, status %s", current_url, resp.status_code)
            return BeautifulSoup(resp.content, 'lxml'), None

        return None, "redirect_limit"
    except requests.exceptions.Timeout:
        logger.error("Timeout fetching %s", current_url)
        return None, "timeout"
    except requests.exceptions.ConnectionError:
        logger.error("Connection error fetching %s", current_url)
        return None, "connection_error"
    except requests.exceptions.HTTPError as e:
        status = e.response.status_code if e.response is not None else 0
        logger.error("HTTP error %s fetching %s", status, current_url)
        return None, f"http_{status}"
    except requests.exceptions.RequestException as e:
        logger.error("Request error fetching %s: %s", current_url, e)
        return None, "request_error"
    except Exception as e:
        logger.exception("Unexpected error fetching %s: %s", current_url, e)
        return None, "unknown"


# ----------------------------------------------------------------------
# Cricbuzz match-centre JSON extraction (primary live-score source)
# ----------------------------------------------------------------------
def fetch_json(url, allow_list=False):
    """Fetch Cricbuzz JSON with a short timeout and bounded transient retries."""
    headers = {
        "User-Agent": get_random_agent(),
        "Accept": "application/json,text/plain,*/*",
        "Referer": "https://www.cricbuzz.com/",
    }
    attempts = max(1, int(Config.JSON_RETRIES) + 1)
    last_error = "unknown"
    for attempt in range(attempts):
        try:
            response = requests.get(
                url, headers=headers, timeout=Config.JSON_REQUEST_TIMEOUT
            )
            # 204 is an explicit provider response meaning there is no payload.
            # Retrying it cannot produce a score and only amplifies load/log noise.
            if response.status_code == 204:
                logger.debug("Cricbuzz returned HTTP 204 (no content) for %s", url)
                return None, "no_content"
            response.raise_for_status()
            try:
                payload = response.json()
            except ValueError:
                payload = None

            if isinstance(payload, dict) or (allow_list and isinstance(payload, list)):
                return payload, None

            # Cricbuzz sometimes answers with an empty body or an HTML block/
            # rate-limit page even when the HTTP status is 200. Treat that as
            # a bounded transient provider failure, not as usable score data.
            content_type = response.headers.get("Content-Type", "")
            body_size = len(response.content or b"")
            last_error = "invalid_json"
            logger.warning(
                "Non-JSON Cricbuzz response status=%s content_type=%r bytes=%s for %s",
                response.status_code, content_type, body_size, url
            )
        except requests.exceptions.Timeout:
            last_error = "timeout"
        except requests.exceptions.ConnectionError:
            last_error = "connection_error"
        except requests.exceptions.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else 0
            last_error = f"http_{status}"
            if status not in (502, 503, 504):
                logger.warning("Non-retryable Cricbuzz HTTP error %s for %s", status, url)
                return None, last_error
        except requests.exceptions.RequestException as exc:
            logger.warning("Cricbuzz JSON request failed for %s: %s", url, exc)
            return None, "request_error"

        if attempt + 1 < attempts:
            delay = Config.RETRY_BACKOFF_SECONDS * (2 ** attempt)
            logger.warning(
                "Transient Cricbuzz failure %s for %s; retry %s/%s in %.2fs",
                last_error, url, attempt + 1, attempts - 1, delay
            )
            time.sleep(delay)

    logger.warning("Cricbuzz JSON fetch exhausted retries for %s: %s", url, last_error)
    return None, last_error


def _as_number(value, cast=float):
    try:
        if value is None or value == "":
            return None
        return cast(value)
    except (TypeError, ValueError, OverflowError):
        return None

def _first(mapping, *keys):
    if not isinstance(mapping, dict):
        return None
    for key in keys:
        value = mapping.get(key)
        if value is not None and value != "":
            return value
    return None


def _score_from_miniscore(miniscore, header=None):
    if not isinstance(miniscore, dict):
        return None
    bat = miniscore.get("batTeam") or miniscore.get("battingTeam") or {}
    runs = _as_number(_first(bat, "teamScore", "runs", "score"), int)
    wickets = _as_number(_first(bat, "teamWkts", "wickets", "wkts"), int)
    overs = _as_number(_first(
        bat, "teamOvers", "overs", "over", "oversFaced", "oversPlayed"
    ) or _first(miniscore, "teamOvers", "overs", "over"), float)
    team = _first(
        bat, "teamName", "name", "team", "teamSName", "teamShortName"
    ) or _first(miniscore, "batTeamName", "battingTeamName")
    if not team and isinstance(header, dict):
        bat_id = _first(bat, "teamId", "id", "batTeamId") or _first(miniscore, "batTeamId")
        if bat_id is not None:
            for key in ("team1", "team2"):
                candidate = header.get(key)
                if isinstance(candidate, dict) and str(_first(candidate, "id", "teamId")) == str(bat_id):
                    team = _first(candidate, "name", "teamName", "teamSName", "shortName")
                    break
    if runs is None or wickets is None:
        return None
    return {"team": clean_team_name(team) if team else None,
            "runs": runs, "wickets": wickets, "overs": overs}


def _player_rows(raw, kind):
    """Normalize Cricbuzz scorecard and miniscore player-stat field variants."""
    if isinstance(raw, dict):
        rows = list(raw.values())
    elif isinstance(raw, list):
        rows = raw
    else:
        return []

    result = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = _first(row, "batName", "bowlName", "name", "fullName", "playerName")
        if not name:
            continue

        if kind == "batting":
            item = {
                "name": str(name),
                "runs": _as_number(_first(row, "batRuns", "runs", "r"), int),
                "balls": _as_number(_first(row, "batBalls", "balls", "b"), int),
                "fours": _as_number(_first(row, "batFours", "fours", "4s"), int),
                "sixes": _as_number(_first(row, "batSixes", "sixes", "6s"), int),
                "sr": _as_number(_first(row, "batStrikeRate", "strikeRate", "sr"), float),
                "dismissal": _first(row, "outDesc", "dismissal", "outDescription", "wicketDesc"),
            }
        else:
            item = {
                "name": str(name),
                "overs": _as_number(_first(row, "bowlOvers", "overs", "o"), float),
                "maidens": _as_number(_first(row, "bowlMaidens", "maidens", "m"), int),
                "runs": _as_number(_first(row, "bowlRuns", "runs", "r"), int),
                "wickets": _as_number(_first(row, "bowlWickets", "wickets", "wkts", "w"), int),
                "econ": _as_number(_first(row, "bowlEconomy", "economy", "econ"), float),
            }

        result.append({key: value for key, value in item.items() if value is not None})
    return result


def _probability_number(value):
    """Parse an explicit provider percentage without inventing a forecast."""
    if isinstance(value, dict):
        value = _first(value, "percentage", "percent", "probability", "winPercent", "win_percentage", "value")
    if isinstance(value, str):
        value = value.strip().replace("%", "")
    number = _as_number(value, float)
    if number is None or number < 0 or number > 100:
        return None
    return round(number, 1)


def _extract_provider_probability(payload, teams):
    """Find explicitly supplied win probabilities and graph points in nested provider payloads."""
    probability = None
    timeline = []
    probability_keys = {"winprobability", "winprob", "winpercentage", "winpercent", "win_probability", "win_percentage", "win_percent"}
    normalized_probability_keys = {re.sub(r"[^a-z]", "", key.lower()) for key in probability_keys}

    def walk(node):
        nonlocal probability, timeline
        if isinstance(node, dict):
            for key, value in node.items():
                normalized = re.sub(r"[^a-z]", "", str(key).lower())
                if normalized not in normalized_probability_keys:
                    continue
                if isinstance(value, list):
                    if not timeline:
                        timeline.extend(point for point in value if isinstance(point, dict))
                elif isinstance(value, dict):
                    mapped = {}
                    for team in teams:
                        raw = _first(value, team, team.lower(), team.upper())
                        parsed = _probability_number(raw)
                        if parsed is not None:
                            mapped[team] = parsed
                    if len(mapped) == 2:
                        probability = mapped
                    elif probability is None:
                        parsed_values = {str(name): parsed for name, raw in value.items() if (parsed := _probability_number(raw)) is not None}
                        if parsed_values:
                            probability = parsed_values
                else:
                    parsed = _probability_number(value)
                    if parsed is not None and probability is None:
                        probability = parsed
            if any(key in node for key in ("over", "innings", "team1", "team2")):
                point = {key: node[key] for key in ("over", "innings", "team1", "team2", "team1_wicket", "team2_wicket") if key in node}
                for key in ("winPercent", "win_percent", "winProbability", "win_probability"):
                    if key in node:
                        point["win_probability"] = node[key]
                if len(point) > 2 and point not in timeline:
                    timeline.append(point)
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(payload)
    return probability, timeline

def parse_cricbuzz_json(match_id, live_payload, scorecard_payload=None):
    """Normalize Cricbuzz match-centre JSON without inventing missing values."""
    if not isinstance(live_payload, dict):
        return None
    header = live_payload.get("matchHeader") or live_payload.get("matchInfo") or {}
    provider_match_id = _first(header, "matchId", "match_id", "matchID")
    if provider_match_id is not None and str(provider_match_id) != str(match_id):
        logger.warning(
            "Rejected Cricbuzz scorecard ID mismatch requested=%s returned=%s",
            match_id, provider_match_id
        )
        return None
    mini = live_payload.get("miniscore") or live_payload.get("miniScore") or {}
    commentary = live_payload.get("matchCommentary") or {}
    title = _first(header, "matchDescription", "matchDesc", "title")
    team1 = header.get("team1") if isinstance(header.get("team1"), dict) else {}
    team2 = header.get("team2") if isinstance(header.get("team2"), dict) else {}
    teams = [
        clean_team_name(name) for name in (
            _first(team1, "name", "teamName", "teamSName"),
            _first(team2, "name", "teamName", "teamSName"),
        ) if name
    ]
    if not title and len(teams) == 2:
        title = f"{teams[0]} vs {teams[1]}"
    if not title:
        title = _first(header, "seriesName", "matchName")
    if title and len(teams) < 2:
        found = re.search(r"(.+?)\s+vs\s+(.+?)(?:,|$)", str(title), flags=re.I)
        if found:
            teams = [clean_team_name(found.group(1)), clean_team_name(found.group(2))]

    status = (
        _first(mini, "status", "matchStatus") or
        _first(header, "status", "state", "statusText") or
        _first(commentary, "status") or "Unknown"
    )
    current_score = _score_from_miniscore(mini, header)
    match_format = _first(header, "matchFormat", "format", "matchType")
    run_rate = _as_number(_first(mini, "currentRunRate", "runRate", "rr"), float)
    probability_payload = {"live": live_payload, "scorecard": scorecard_payload if isinstance(scorecard_payload, dict) else {}}
    win_probability, probability_timeline = _extract_provider_probability(probability_payload, teams)
    batting = []
    bowling = []
    innings_scores = []

    if isinstance(scorecard_payload, dict):
        cards = scorecard_payload.get("scoreCard") or scorecard_payload.get("scorecard") or []
        if isinstance(cards, dict):
            cards = [cards]
        innings_cards = cards if isinstance(cards, list) else []
        for card_index, card in enumerate(innings_cards):
            if not isinstance(card, dict):
                continue
            details = card.get("scoreDetails") or {}
            bat_team = card.get("batTeamDetails") or {}
            bowl_team = card.get("bowlTeamDetails") or {}
            batting_team = _first(bat_team, "batTeamName", "teamName", "teamSName", "teamShortName")
            bowling_team = _first(bowl_team, "bowlTeamName", "teamName", "teamSName", "teamShortName")
            runs = _as_number(_first(details, "runs", "score", "teamScore"), int)
            wickets = _as_number(_first(details, "wickets", "wkts", "teamWkts"), int)
            overs = _as_number(_first(details, "overs", "over", "oversFaced", "oversPlayed"), float)
            overs_text = str(overs) if overs is not None else ""
            over_parts = re.match(r"^(\d+)(?:\.(\d))?$", overs_text)
            legal_balls = None
            if over_parts:
                ball_part = int(over_parts.group(2) or 0)
                if ball_part <= 5:
                    legal_balls = int(over_parts.group(1)) * 6 + ball_part
            innings_number = _as_number(_first(card, "inningsNumber", "innings_number", "inningsId"), int) or (card_index + 1)
            explicit_complete = any(card.get(key) is True or details.get(key) is True for key in (
                "isCompleted", "isInningsComplete", "inningsComplete", "isDeclared"
            ))
            completed = explicit_complete or card_index < len(innings_cards) - 1 or bool(
                re.search(r"complete|result|won|draw|abandon|innings\s+break", str(status), flags=re.I)
            )
            extras = _as_number(_first(details, "extras", "totalExtras"), int)
            target = _as_number(_first(details, "target", "targetRuns") or _first(card, "target", "targetRuns"), int)
            if runs is not None and wickets is not None and batting_team:
                innings_scores.append({
                    "innings_number": int(innings_number),                    "batting_team": clean_team_name(str(batting_team)),
                    "bowling_team": clean_team_name(str(bowling_team)) if bowling_team else None,
                    "runs": runs,
                    "wickets": wickets,
                    "overs": overs,
                    "legal_balls": legal_balls,
                    "extras": extras,
                    "extras_detail": {
                        "byes": _as_number(_first(details, "byes") or _first(card.get("extrasData") or {}, "byes", "b"), int),
                        "leg_byes": _as_number(_first(details, "legByes", "leg_byes") or _first(card.get("extrasData") or {}, "legByes", "leg_byes", "lb"), int),
                        "wides": _as_number(_first(details, "wides") or _first(card.get("extrasData") or {}, "wides", "wd"), int),
                        "no_balls": _as_number(_first(details, "noBalls", "noballs") or _first(card.get("extrasData") or {}, "noBalls", "noballs", "nb"), int),
                        "penalty": _as_number(_first(details, "penalty") or _first(card.get("extrasData") or {}, "penalty", "p"), int),
                        "total": extras,
                    },
                    "batting": _player_rows(bat_team.get("batsmenData") or bat_team.get("batsmen"), "batting"),
                    "bowling": _player_rows(bowl_team.get("bowlersData") or bowl_team.get("bowlers"), "bowling"),
                    "fall_of_wickets": [
                        {
                            "wicket": _as_number(_first(wicket, "wktNum", "wicketNumber", "number"), int) or index + 1,
                            "batter": _first(wicket, "batsmanName", "batName", "name", "playerName"),
                            "score": _as_number(_first(wicket, "wktRuns", "score", "runs"), int),
                            "overs": _as_number(_first(wicket, "wktOver", "over", "overs"), float),
                        }
                        for index, wicket in enumerate(
                            (list((card.get("wicketsData") or {}).values())
                             if isinstance(card.get("wicketsData"), dict)
                             else (card.get("wicketsData") or []))
                        )
                        if isinstance(wicket, dict)
                    ],
                    "target": target,
                    "completed": completed,
                })
        if len(innings_scores) >= 2 and innings_scores[1].get("target") is None:
            first_innings_runs = innings_scores[0].get("runs")
            if isinstance(first_innings_runs, int):
                innings_scores[1]["target"] = first_innings_runs + 1
        # Prefer the latest innings with a valid score; preserve earlier innings
        # totals during innings breaks if the live miniscore is temporarily empty.
        # Cricbuzz lists innings chronologically; the last entry is the
        # most recent innings and therefore the best live-score candidate.
        ordered_cards = list(reversed(cards)) if isinstance(cards, list) else []
        for card in ordered_cards:
            if not isinstance(card, dict):
                continue
            details = card.get("scoreDetails") or {}
            bat_team = card.get("batTeamDetails") or {}
            bowl_team = card.get("bowlTeamDetails") or {}
            score = {
                "team": _first(bat_team, "batTeamName", "teamName", "teamSName", "teamShortName") or _first(details, "batTeamName", "teamName"),
                "runs": _as_number(_first(details, "runs", "score", "teamScore"), int),
                "wickets": _as_number(_first(details, "wickets", "wkts", "teamWkts"), int),
                "overs": _as_number(_first(details, "overs", "over", "oversFaced", "oversPlayed"), float),
            }
            if score["runs"] is not None and score["wickets"] is not None:
                if current_score is None:
                    current_score = score
                    rr = _as_number(_first(details, "runRate", "rr"), float)
                    if rr is not None:
                        run_rate = rr
                elif current_score.get("team") and score.get("team") and (
                    clean_team_name(current_score["team"]).lower() == clean_team_name(score["team"]).lower()
                ):
                    # Fill only missing metadata for the same batting innings;
                    # never replace the live runs/wickets with scorecard values.
                    if current_score.get("overs") is None and score.get("overs") is not None:
                        current_score["overs"] = score["overs"]
                    if current_score.get("team") is None and score.get("team"):
                        current_score["team"] = clean_team_name(score["team"])
            if not batting:
                batting = _player_rows(bat_team.get("batsmenData") or bat_team.get("batsmen"), "batting")
            if not bowling:
                bowling = _player_rows(bowl_team.get("bowlersData") or bowl_team.get("bowlers"), "bowling")

    # Miniscore is the authoritative source for the players currently at
    # the crease. Put those rows first for legacy clients that consume the
    # first two batters, then retain the complete scorecard player list.
    # Merge by player name so current figures replace stale scorecard figures
    # without dropping fields that are only present in the full scorecard.
    current_batting = _player_rows([
        mini.get("batsmanStriker") or mini.get("striker") or {},
        mini.get("batsmanNonStriker") or mini.get("nonStriker") or {},
    ], "batting")
    current_bowling = _player_rows([
        mini.get("bowlerStriker") or mini.get("bowler") or {},
        mini.get("bowlerNonStriker") or {},
    ], "bowling")

    def merge_current_players(current_rows, scorecard_rows):
        merged = []
        positions = {}
        for row in current_rows + scorecard_rows:
            key = str(row.get("name") or "").strip().casefold()
            if not key:
                continue
            if key in positions:
                index = positions[key]
                # Current miniscore values win; scorecard fills missing fields.
                merged[index] = {**row, **merged[index]}
            else:
                positions[key] = len(merged)
                merged.append(dict(row))
        return merged

    batting = merge_current_players(current_batting, batting)
    bowling = merge_current_players(current_bowling, bowling)

    scorecard_available = bool(current_score or batting or bowling)
    start_time = _first(
        header, "matchStartTimestamp", "startTimestamp", "matchStartTime",
        "startDate", "startTime", "start_time"
    )
    if start_time is not None:
        numeric = _as_number(start_time, int)
        if numeric and numeric > 10_000_000_000:
            start_time = datetime.fromtimestamp(numeric / 1000, tz=timezone.utc).isoformat()
        elif numeric and numeric > 1_000_000_000:
            start_time = datetime.fromtimestamp(numeric, tz=timezone.utc).isoformat()
        else:
            start_time = str(start_time).strip() or None
    return {
        "match_id": int(match_id),
        "title": str(title) if title else None,
        "teams": teams[:2],
        "status": str(status),
        "match_format": str(match_format) if match_format else None,
        "ball_by_ball": extract_ball_events(live_payload, match_id),
        "scorecard_available": scorecard_available,
        "scorecard_status": "available" if scorecard_available else "unavailable",
        "start_time": start_time,
        "current_score": current_score,
        "current_innings": innings_scores[-1]["innings_number"] if innings_scores else None,
        "innings": innings_scores,
        "run_rate": run_rate,
        "win_probability": win_probability,
        "probability_timeline": probability_timeline,
        "batting": batting,
        "bowling": bowling,
        "extras": innings_scores[-1].get("extras_detail") if innings_scores else None,
        "fall_of_wickets": innings_scores[-1].get("fall_of_wickets", []) if innings_scores else [],
    }


def fetch_cricbuzz_match_json(match_id, on_score=None, include_commentary=True):
    """Fetch Cricbuzz scorecard first, optionally enrich it with commentary.

    The optional callback receives the first usable scorecard snapshot before
    the separate commentary request starts. Callback failures are isolated
    from provider fetching and the final enriched response remains unchanged.
    """
    url = f"{Config.CRICBUZZ_URL}/api/mcenter/scorecard/{match_id}"
    commentary_url = f"{Config.CRICBUZZ_URL}/api/mcenter/comm/{match_id}"
    scorecard, error = fetch_json(url)
    if scorecard is None:
        logger.info("Match %s scorecard JSON unavailable: %s", match_id, error)
        return None, error or "scorecard_unavailable"

    early_data = None
    if callable(on_score):
        early_data = parse_cricbuzz_json(match_id, scorecard, scorecard)
        if early_data and early_data.get("title"):
            try:
                on_score(early_data)
            except Exception:
                logger.exception("Early live-score callback failed match_id=%s", match_id)

    # With commentary disabled, the early parse is already the complete
    # lightweight snapshot; do not parse the same scorecard a second time.
    if not include_commentary and early_data and early_data.get("title"):
        logger.info("Match %s lightweight scorecard JSON parsed", match_id)
        return early_data, None

    # The 3-second live poll needs only scorecard JSON. Commentary is fetched
    # on demand with the full scorecard, not on every live-score refresh.
    live_payload = dict(scorecard)
    if include_commentary:
        commentary, commentary_error = fetch_json(commentary_url)
        if isinstance(commentary, dict):
            live_payload.update(commentary)
        elif commentary_error:
            logger.debug("Match %s commentary feed unavailable: %s", match_id, commentary_error)
    data = parse_cricbuzz_json(match_id, live_payload, scorecard)
    if data and data.get("title"):
        logger.info("Match %s scorecard JSON parsed", match_id)
        return data, None

    logger.info("Match %s scorecard JSON did not contain usable match data", match_id)
    return None, "scorecard_unavailable"

# ----------------------------------------------------------------------
# Live matches extraction with title cleaning
# ----------------------------------------------------------------------
def _walk_match_metadata(value, match_id):
    """Find structured Cricbuzz match metadata embedded in homepage scripts."""
    if isinstance(value, dict):
        info = value.get("matchInfo") if isinstance(value.get("matchInfo"), dict) else value
        candidate_id = info.get("matchId") or info.get("match_id") or info.get("matchID")
        if str(candidate_id or "") == str(match_id):
            return info
        for child in value.values():
            found = _walk_match_metadata(child, match_id)
            if found:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _walk_match_metadata(child, match_id)
            if found:
                return found
    return None


def _homepage_match_metadata(soup, match_id):
    """Read structured match details without issuing per-match HTTP requests."""
    for script in soup.find_all("script"):
        raw = script.string or script.get_text()
        if not raw or not any(key in raw for key in ("matchId", "match_id", "matchID")):
            continue
        candidates = [raw.strip()]
        # Some server-rendered payloads wrap JSON in a JavaScript assignment.
        first = raw.find("{")
        last = raw.rfind("}")
        if first >= 0 and last > first:
            candidates.append(raw[first:last + 1])
        for candidate in candidates:
            try:
                payload = json.loads(candidate)
            except (TypeError, ValueError):
                continue
            found = _walk_match_metadata(payload, match_id)
            if found:
                return found
    return None


def _metadata_team_name(team):
    if isinstance(team, dict):
        value = _first(team, "teamName", "teamFullName", "fullName", "name",
                       "teamSName", "shortName", "team_name", "teamShortName",
                       "teamDisplayName", "displayName", "team_name_full")
        return str(value).strip() if value else None
    return team.strip() if isinstance(team, str) and team.strip() else None


def _metadata_start_time(metadata):
    if not isinstance(metadata, dict):
        return None
    value = _first(
        metadata, "matchStartTimestamp", "startTimestamp", "matchStartTime",
        "startDate", "startTime", "start_time", "matchDate", "match_date",
        "matchStartDate", "date", "dateTime", "datetime", "timestamp",
        "start_date", "scheduledStartTime", "scheduledTime"
    )
    if isinstance(value, dict):
        value = _first(value, "timestamp", "date", "dateTime", "datetime", "startTime", "value")
    if value is None:
        return None
    try:
        numeric = int(value)
        if numeric > 10_000_000_000:
            return datetime.fromtimestamp(numeric / 1000, tz=timezone.utc).isoformat()
        if numeric > 1_000_000_000:
            return datetime.fromtimestamp(numeric, tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.isoformat()
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d", "%d %b %Y", "%b %d, %Y", "%d %B %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc).isoformat()
        except ValueError:
            continue
    return text


def _teams_from_match_title(title):
    """Extract two provider-named teams from a conventional 'A vs B' title."""
    if not title:
        return []
    cleaned = re.sub(
        r"\s*[-|]\s*(?:upcoming match|preview|live|innings? break|day\s*[1-5].*)$",
        "",
        str(title),
        flags=re.I,
    )
    found = re.search(r"^\s*(.+?)\s+vs\.?\s+(.+?)(?:,|$)", cleaned, flags=re.I)
    if not found:
        return []
    teams = [clean_team_name(found.group(1)), clean_team_name(found.group(2))]
    if any(not team or team.casefold() in {"tbc", "to be confirmed"} for team in teams):
        return []
    return teams


def _card_team_names(card):
    """Extract both team labels from the match card's dedicated team nodes."""
    names = []
    selectors = (
        "[class*='hmscg-tm-nm']",
        "[class*='team-name']",
        "[data-testid*='team-name']",
    )
    for selector in selectors:
        for element in card.select(selector):
            name = re.sub(r"\s+", " ", element.get_text(" ", strip=True)).strip()
            if name and name not in names:
                names.append(name)
            if len(names) == 2:
                return names
    return names


def is_test_match(title, metadata=None):
    """Identify Test labels in provider metadata; Test fixtures remain publishable."""
    parts = [title or ""]
    if isinstance(metadata, dict):
        for key in ("matchFormat", "match_format", "format", "matchType", "match_type", "matchDesc", "match_desc", "seriesName", "series_name", "matchDescription", "match_description"):
            value = metadata.get(key)
            if isinstance(value, (str, int)):
                parts.append(str(value))
    text = " ".join(parts)
    return bool(re.search(
        r"\b(?:only\s+)?(?:unofficial\s+)?test\b|\bfirst[- _]class\b|\bfour[- _]day\b",
        text,
        flags=re.I
    ))


def extract_match_format(title, metadata=None):
    """Classify a fixture from its own title and match-specific metadata.

    Do not classify from broad ancestor/card text: Cricbuzz schedule cards can
    share containers, so a neighbouring Test badge can otherwise mark a T20I
    or BBL fixture as TEST.
    """
    title_text = str(title or "")
    if re.search(r"\bsoft\s*ball\b", title_text, re.I):
        return "SOFTBALL"
    if isinstance(metadata, dict):
        sport = " ".join(str(metadata.get(key) or "") for key in
                         ("sport", "sportName", "sport_name", "category"))
        if re.search(r"\bsoft\s*ball\b", sport, re.I):
            return "SOFTBALL"
    # The fixture's own title is the strongest evidence. Check limited-overs
    # tokens before generic competition metadata to avoid cross-card leakage.
    match = re.search(r"\b(T20I|T20|T10|ODI|OD)\b", title_text, flags=re.I)
    if match:
        value = match.group(1).upper()
        return "ODI" if value == "OD" else value
    if re.search(r"\b(?:only\s+)?(?:unofficial\s+)?test\b", title_text, flags=re.I):
        return "TEST"
    if re.search(r"\b(first[- ]class|four[- ]day)\b", title_text, flags=re.I):
        return "FIRST_CLASS"
    if re.search(r"\b(one[- ]day|list[- ]a|50[- ]over|fifty[- ]over)\b", title_text, re.I):
        return "LIST_A"

    if isinstance(metadata, dict):
        # These are match-specific format fields, unlike ancestor text.
        for key in ("matchFormat", "match_format", "format", "matchType", "match_type"):
            value = metadata.get(key)
            if isinstance(value, str) and value.strip():
                normalized = re.sub(r"\s+", " ", value.strip().upper())
                if normalized in ("TEST", "TEST MATCH"):
                    return "TEST"
                if "FIRST" in normalized or "FOUR DAY" in normalized:
                    return "FIRST_CLASS"
                if normalized in ("OD", "ODI"):
                    return "ODI"
                if normalized in ("T20", "T20I", "T10", "LIST_A"):
                    return normalized
                if normalized not in ("UNKNOWN", "N/A", "NONE"):
                    return normalized

        # Series/competition names may identify domestic formats, but must
        # never be searched for the word "Test" (e.g. a neighbouring card).
        series = " ".join(str(metadata.get(key) or "") for key in
                          ("seriesName", "series_name", "tournamentName", "competitionName"))
        if re.search(
            r"\b(ranji trophy|duleep trophy|irani cup|county championship|sheffield shield|plunket shield|pura cup|four[- ]day championship)\b",
            series, re.I,
        ):
            return "FIRST_CLASS"
        if re.search(r"\b(big bash|ipl|premier league|vijay hazare|super smash|the hundred|sa20|ilt20|psl|cpl|lpl|bpl|mlc|marsh cup|t20 blast|t20 league)\b", series, re.I):
            return "League/Domestic"

    # A competition name in this fixture's own title is safe fallback evidence.
    if re.search(r"\b(big bash|ipl|premier league|vijay hazare|ranji|super smash|the hundred|sa20|ilt20|psl|cpl|lpl|bpl|mlc|county championship|sheffield shield|marsh cup|t20 blast|t20 league)\b", title_text, re.I):
        return "League/Domestic"
    return None


def _schedule_dates_by_match_id(soup):
    """Associate provider date headings with following schedule match links."""
    dates = {}
    current_date = None
    heading = re.compile(
        r"^(?:(?:MONDAY|TUESDAY|WEDNESDAY|THURSDAY|FRIDAY|SATURDAY|SUNDAY|MON|TUE|WED|THU|FRI|SAT|SUN),?\s+)?"
        r"([A-Z]{3,9})\s+(\d{1,2})(?:,?\s+(\d{4}))?$", re.I
    )
    for node in soup.descendants:
        if isinstance(node, str):
            value = re.sub(r"\s+", " ", str(node)).strip().strip(" ,")
            found = heading.fullmatch(value)
            if found:
                month_text, day_text, year_text = found.groups()
                try:
                    if year_text:
                        parsed_date = datetime.strptime(
                            f"{month_text[:3]} {int(day_text)} {int(year_text)}", "%b %d %Y"
                        ).date()
                    else:
                        today = datetime.now(timezone.utc).date()
                        candidates = [
                            datetime.strptime(f"{year} {month_text[:3]} {int(day_text)}", "%Y %b %d").date()
                            for year in (today.year - 1, today.year, today.year + 1)
                        ]
                        parsed_date = min(candidates, key=lambda item: abs((item - today).days))
                    current_date = parsed_date.isoformat()
                except ValueError:
                    current_date = None
        elif getattr(node, "name", None) == "a":
            href = node.get("href", "")
            match = re.search(r"/live-cricket-scores/(\d+)", href)
            if match and current_date:
                dates[int(match.group(1))] = current_date
    return dates


def is_excluded_cricket_fixture(title, metadata=None):
    """Reject softball and Indian state-association competitions, not franchise leagues."""
    values = [str(title or "")]
    if isinstance(metadata, dict):
        for key in ("sport", "sportName", "sport_name", "category", "seriesName",
                    "series_name", "tournamentName", "tournament_name",
                    "competitionName", "competition_name", "matchDesc", "match_desc"):
            if metadata.get(key) is not None:
                values.append(str(metadata[key]))
    text = " ".join(values)
    if re.search(r"\bsoft\s*ball\b", text, re.I):
        return True
    return bool(re.search(
        r"\b(?:vijay\s+hazare(?:\s+trophy)?|ranji\s+trophy|"
        r"syed\s+mushtaq\s+ali(?:\s+trophy)?|duleep\s+trophy|deodhar\s+trophy|"
        r"irani\s+cup|ck\s+nayudu(?:\s+trophy)?|cooch\s+behar(?:\s+trophy)?|"
        r"vinoo\s+mankad(?:\s+trophy)?|vijay\s+merchant(?:\s+trophy)?|"
        r"senior\s+women'?s?\s+(?:one[- ]day|t20)(?:\s+trophy)?|"
        r"women'?s?\s+(?:u19|under[- ]19)\s+(?:one[- ]day|t20)(?:\s+trophy)?)\b",
        text, re.I,
    ))


def extract_live_matches(soup, schedule_mode=False):
    """Extract match cards across all available cricket formats."""
    matches = []
    all_links = soup.find_all("a", href=True)
    schedule_dates = _schedule_dates_by_match_id(soup) if schedule_mode else {}
    logger.debug("Found %s total links on the page", len(all_links))

    for anchor in all_links:
        href = anchor.get("href", "")
        if "/live-cricket-scores/" not in href:
            continue
        match = re.search(r"/live-cricket-scores/(\d+)", href)
        if not match:
            continue
        match_id = int(match.group(1))

        metadata = _homepage_match_metadata(soup, match_id)

        title = anchor.get("title") or anchor.get_text(" ", strip=True)
        if not title:
            continue
        # Keep the original card title: display cleanup below removes
        # format/status prefixes that are needed for filtering.
        raw_title = title
        title = re.sub(r"^(WATCH NOW|T20I|ODI|Test|FC|T20|OD)\s*", "", title, flags=re.I)
        title = re.sub(r"([a-z])([A-Z])", r"\1 \2", title)
        title = re.sub(
            r"\b((?:[A-Za-z]+\s+){1,4}[A-Za-z]+)\s+\1\b",
            r"\1",
            title,
            flags=re.I
        )
        title = re.sub(r"([A-Za-z])\1{2,}", r"\1", title)
        title = re.sub(r"\s+", " ", title).strip()

        # Cricbuzz's embedded matchInfo state is often the only reliable
        # live indicator: homepage cards can omit the LIVE badge entirely.
        metadata_state = ""
        if isinstance(metadata, dict):
            metadata_state = str(
                _first(metadata, "state", "status", "statusText", "matchStatus", "matchState") or ""
            ).strip()
        metadata_state_lower = metadata_state.lower()
        if re.search(r"\b(in progress|live|innings? break|day.?\s*[1-5])\b", metadata_state_lower):
            status = "Live"
        elif re.search(r"\b(complete|completed|result|won|abandoned|no result|drawn)\b", metadata_state_lower):
            status = "Completed"
        else:
            status = "Upcoming"

        # Inspect only this match card; explicit completion text always wins.
        card = anchor
        for _ in range(5):
            if card is None:
                break
            card_text = card.get_text(" ", strip=True)
            if card_text and len(card_text) <= 700:
                normalized = (card_text + ' ' + raw_title).lower()
                if re.search(
                    r"\b(won|completed|complete|abandoned|no\s+result|drawn|match\s+over|stumps)\b",
                    normalized
                ):
                    status = "Completed"
                    break
                live_badge = card.find(class_=re.compile(r"cb-text-live|live", re.I))
                if live_badge or re.search(r"\b(live|innings\s+break|in\s+progress)\b", normalized):
                    if status != "Completed":
                        status = "Live"
                    break
            card = card.parent

        # On the schedule page, classify from this match's own title only;
        # shared ancestor badges can belong to a different fixture.
        title_status = raw_title.lower()
        if schedule_mode:
            if re.search(r"\b(upcoming match|preview|scheduled)\b", title_status):
                status = "Upcoming"
            elif re.search(r"\b(innings? break|in progress|live|day\s*[1-5])\b", title_status):
                status = "Live"
            elif re.search(r"\b(won|completed|complete|result|drawn|abandoned|no\s+result|match\s+over)\b", title_status):
                status = "Completed"
            else:
                status = "Upcoming"
        else:
            if re.search(r"\b(upcoming match|preview|scheduled)\b", title_status):
                status = "Upcoming"
            elif re.search(r"\b(innings? break|in progress|live|day\s*[1-5])\b", title_status):
                status = "Live"
            elif re.search(r"\b(won|completed|complete|result|drawn|abandoned|no\s+result|match\s+over)\b", title_status):
                status = "Completed"

        # Use competition context only from the nearest self-contained card.
        # A shared parent with multiple match links can leak a neighbour's format
        # (for example, a Test badge being applied to a T20I card).
        format_context = [raw_title, title]
        format_card = anchor.parent
        for _ in range(5):
            if format_card is None:
                break
            match_links = format_card.find_all(
                "a", href=re.compile(r"/live-cricket-scores/\d+")
            )
            context_text = format_card.get_text(" ", strip=True)
            if len(match_links) == 1 and context_text and len(context_text) <= 700:
                format_context.append(context_text)
                break
            format_card = format_card.parent
        team1 = _metadata_team_name(metadata.get("team1")) if metadata else None
        team2 = _metadata_team_name(metadata.get("team2")) if metadata else None
        teams = [name for name in (team1, team2) if name]
        if len(teams) < 2:
            card = anchor
            for _ in range(5):
                if card is None:
                    break
                teams = _card_team_names(card)
                if len(teams) >= 2:
                    break
                card = card.parent

        # Parse explicit provider title before trying abbreviated senior-team codes.
        if len(teams) < 2:
            teams = _teams_from_match_title(raw_title) or _teams_from_match_title(title)

        # Abbreviations are a last resort only for ordinary senior teams.
        if len(teams) < 2:
            team_map = {
                "NZW": "New Zealand Women", "BANW": "Bangladesh Women",
                "INDW": "India Women", "ENGW": "England Women",
                "AUSW": "Australia Women", "SAW": "South Africa Women",
                "PAKW": "Pakistan Women", "SLW": "Sri Lanka Women",
                "WIW": "West Indies Women", "IREW": "Ireland Women",
                "ZIMW": "Zimbabwe Women", "AFGW": "Afghanistan Women",
                "IND": "India", "NZ": "New Zealand", "AUS": "Australia",
                "ENG": "England", "SA": "South Africa", "PAK": "Pakistan",
                "SL": "Sri Lanka", "WI": "West Indies", "BAN": "Bangladesh",
                "ZIM": "Zimbabwe", "AFG": "Afghanistan", "IRE": "Ireland",
                "STR": "Adelaide Strikers", "SCO": "Perth Scorchers",
                "HEA": "Brisbane Heat", "HUR": "Hobart Hurricanes",
                "STA": "Melbourne Stars", "THU": "Sydney Thunder",
                "SIX": "Sydney Sixers", "REN": "Melbourne Renegades"
            }
            codes = re.findall(
                r"\b(" + "|".join(sorted(team_map, key=len, reverse=True)) + r")\b",
                title.upper()
            )
            teams = list(dict.fromkeys(team_map[code] for code in codes))[:2]

        team_aliases = {
            "NZW": "New Zealand Women", "BANW": "Bangladesh Women",
            "INDW": "India Women", "ENGW": "England Women",
            "AUSW": "Australia Women", "SAW": "South Africa Women",
            "PAKW": "Pakistan Women", "SLW": "Sri Lanka Women",
            "WIW": "West Indies Women", "IREW": "Ireland Women",
            "ZIMW": "Zimbabwe Women", "AFGW": "Afghanistan Women",
            "IND": "India", "NZ": "New Zealand", "AUS": "Australia",
            "ENG": "England", "SA": "South Africa", "PAK": "Pakistan",
            "SL": "Sri Lanka", "WI": "West Indies", "BAN": "Bangladesh",
            "ZIM": "Zimbabwe", "AFG": "Afghanistan", "IRE": "Ireland",
            "STR": "Adelaide Strikers", "SCO": "Perth Scorchers",
            "HEA": "Brisbane Heat", "HUR": "Hobart Hurricanes",
            "STA": "Melbourne Stars", "THU": "Sydney Thunder",
            "SIX": "Sydney Sixers", "REN": "Melbourne Renegades"
        }
        teams = [team_aliases.get(str(name).strip().upper(), name) for name in teams]

        start_time = _metadata_start_time(metadata)
        match_date = schedule_dates.get(match_id)
        if not match_date and start_time:
            iso_date = re.match(r"^(\d{4}-\d{2}-\d{2})", str(start_time).strip())
            if iso_date:
                match_date = iso_date.group(1)
        if not match_date:
            # Homepage cards can carry their own provider timestamp/date.
            card = anchor
            for _ in range(5):
                if card is None:
                    break
                date_elem = (card.find(attrs={"timestamp": True}) or
                             card.find(attrs={"data-timestamp": True}) or card.find("time"))
                if date_elem:
                    raw_date = (date_elem.get("datetime") or date_elem.get("timestamp") or
                                date_elem.get("data-timestamp") or date_elem.get_text(" ", strip=True))
                    timestamp_match = re.search(r"\d{10,13}", str(raw_date or ""))
                    if timestamp_match:
                        epoch = int(timestamp_match.group(0))
                        if epoch > 10_000_000_000:
                            epoch /= 1000
                        parsed = datetime.fromtimestamp(epoch, tz=timezone.utc)
                        start_time = start_time or parsed.isoformat()
                        match_date = parsed.date().isoformat()
                    elif raw_date:
                        parsed_time = _metadata_start_time({"date": str(raw_date).strip()})
                        if parsed_time:
                            start_time = start_time or parsed_time
                            iso_date = re.match(r"^(\d{4}-\d{2}-\d{2})", parsed_time)
                            if iso_date:
                                match_date = iso_date.group(1)
                    if match_date:
                        break
                card = card.parent
        if not start_time:
            card = anchor
            for _ in range(5):
                if card is None:
                    break
                # Cricbuzz schedule cards expose the authoritative epoch time
                # on .schedule-date[timestamp] (sometimes in ng-bind).
                date_elem = card.find(class_=re.compile(r"schedule-date", re.I))
                if date_elem:
                    timestamp_value = date_elem.get("timestamp") or date_elem.get("data-timestamp")
                    if not timestamp_value:
                        bound = date_elem.find(attrs={"ng-bind": True})
                        timestamp_value = bound.get("ng-bind") if bound else None
                    timestamp_match = re.search(r"\d{10,13}", str(timestamp_value or ""))
                    if timestamp_match:
                        epoch = int(timestamp_match.group(0))
                        if epoch > 10_000_000_000:
                            epoch /= 1000
                        start_time = datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()
                        break
                time_elem = card.find(["time", "span", "div"], class_=re.compile(r"sch-date|match-time|start-time", re.I))
                if time_elem:
                    candidate = time_elem.get("datetime") or time_elem.get_text(" ", strip=True)
                    if candidate:
                        start_time = candidate
                        break
                card = card.parent

        # The all-categories schedule page is date-oriented. Embedded matchInfo
        # can be stale (for example, "In Progress" on a schedule card), and
        # multi-day Test titles commonly contain "Day 1" before play begins.
        # For schedule mode, a provider-published future date/time is stronger
        # evidence than stale live metadata or a Day N label. Result wording
        # still wins so historical cards are never republished as fixtures.
        if schedule_mode:
            has_result_wording = bool(re.search(
                r"\b(won|completed|complete|result|drawn|abandoned|no\s+result|match\s+over)\b",
                raw_title,
                flags=re.I,
            ))
            provider_future = False
            if match_date:
                try:
                    provider_day = datetime.fromisoformat(str(match_date)).date()
                    provider_future = provider_day > datetime.now(timezone.utc).date()
                except (TypeError, ValueError):
                    pass
            if not provider_future and start_time:
                try:
                    provider_start = datetime.fromisoformat(str(start_time).replace("Z", "+00:00"))
                    if provider_start.tzinfo is None:
                        provider_start = provider_start.replace(tzinfo=timezone.utc)
                    provider_future = provider_start > datetime.now(timezone.utc)
                except (TypeError, ValueError):
                    pass
            if has_result_wording:
                status = "Completed"
            elif provider_future:
                status = "Upcoming"

        match_format = extract_match_format(" ".join(format_context), metadata)
        if is_excluded_cricket_fixture(" ".join(format_context), metadata):
            continue
        # First-class formats are excluded; international Test matches remain.
        if str(match_format or "").strip().upper().replace("-", "_").replace(" ", "_") in {
            "FIRST_CLASS", "FOUR_DAY"
        }:
            continue

        tournament = None
        if isinstance(metadata, dict):
            tournament = _first(metadata, "seriesName", "series_name", "tournamentName",
                                "tournament_name", "competitionName", "competition_name")
        matches.append({
            "id": match_id,
            "teams": [clean_team_name(name) for name in teams[:2]],
            "title": title,
            "status": status,
            "match_format": match_format,
            "tournament": tournament,
            "start_time": start_time,
            "match_date": match_date
        })

    unique = {item["id"]: item for item in matches}
    result = list(unique.values())
    source = "schedule" if schedule_mode else "homepage"
    status_counts = {}
    for item in result:
        status = str(item.get("status") or "Unknown").strip() or "Unknown"
        status_counts[status] = status_counts.get(status, 0) + 1

        # Emit one compact, searchable record per unique provider match.
        # Normalize whitespace and cap provider-controlled text to keep logs
        # readable and prevent multiline log injection.
        teams = item.get("teams") or []
        team_text = " vs ".join(str(team) for team in teams[:2]) or "Unknown teams"
        title_text = re.sub(r"\s+", " ", str(item.get("title") or "")).strip()[:160]
        logger.info(
            "MATCH_EXTRACTED source=%s id=%s teams=%s format=%s date=%s status=%s title=%s",
            source,
            item.get("id"),
            team_text[:120],
            item.get("match_format") or "Unknown",
            item.get("match_date") or item.get("start_time") or "Unknown",
            status,
            title_text or "Unknown title",
        )

    logger.info(
        "MATCH_EXTRACTION_SUMMARY source=%s total=%s status_distribution=%s",
        source,
        len(result),
        status_counts,
    )
    return result

def clean_team_name(name):
    """Normalize known source spelling variants without changing valid names."""
    name = re.sub(r'\s+', ' ', str(name or '')).strip()
    aliases = {
        "puduchery": "Puducherry",
        "utar pradesh": "Uttar Pradesh",
        "asam": "Assam",
    }
    # Explicit aliases are safer than global repeated-letter removal.
    return aliases.get(name.casefold(), name)


# ----------------------------------------------------------------------
# Start time extraction from match page (for enrichment)
# ----------------------------------------------------------------------
def extract_start_time_from_match_page(soup):
    """Extract a provider-published match start time from match-centre HTML."""
    # Cricbuzz match pages expose strings such as
    # "Match starts at Dec 21, 03:15 GMT" (UTC, with no year).
    page_text = soup.get_text(" ", strip=True)
    starts = re.search(
        r"Match\s+starts\s+at\s+([A-Za-z]{3,9})\s+(\d{1,2}),\s*(\d{1,2}:\d{2})\s*(GMT|UTC)",
        page_text,
        re.I,
    )
    if starts:
        now = datetime.now(timezone.utc)
        month_text, day_text, clock_text = starts.group(1), starts.group(2), starts.group(3)
        candidates = []
        for year in (now.year - 1, now.year, now.year + 1):
            try:
                candidates.append(datetime.strptime(
                    f"{year} {month_text[:3]} {int(day_text)} {clock_text}",
                    "%Y %b %d %H:%M",
                ).replace(tzinfo=timezone.utc))
            except ValueError:
                continue
        return min(candidates, key=lambda value: abs((value - now).total_seconds())).isoformat() if candidates else None

    # Older match pages sometimes expose a local-time label instead.
    info_items = soup.find_all('div', class_='cb-col')
    for item in info_items:
        text = item.get_text(" ", strip=True)
        if 'Date & Time' in text or 'Start Time' in text:
            time_match = re.search(r'(\d{1,2}:\d{2}\s*(?:AM|PM).*?LOCAL)', text, re.I)
            if time_match:
                return time_match.group(1)

    time_pattern = re.compile(r'\d{1,2}:\d{2}\s*(?:AM|PM).*?LOCAL', re.I)
    time_elem = soup.find(string=time_pattern)
    return time_elem.strip() if time_elem else None

# ----------------------------------------------------------------------
# Scorecard data extraction (unchanged)
# ----------------------------------------------------------------------
def extract_match_data(soup):
    """Extract match details from scorecard, commentary, or match-facts pages."""
    title_elem = soup.find('h1', class_='cb-nav-hdr') or soup.find('h1')
    title = title_elem.get_text(" ", strip=True) if title_elem else None
    if not title:
        og_title = soup.find('meta', property='og:title') or soup.find(
            'meta', attrs={'name': 'twitter:title'}
        )
        title = og_title.get('content', '').strip() if og_title else None
    if not title and soup.title:
        title = soup.title.get_text(" ", strip=True).split("|")[0].strip()

    if title:
        title = re.sub(r'\s+', ' ', title).strip()
        title = re.sub(
            r'\s*[-|]\s*(Live Cricket Score|Scorecard|Commentary).*$', '',
            title, flags=re.I
        ).strip()

    teams = []
    if title:
        team_match = re.search(r'(.+?)\s+vs\s+(.+?)(?:,|$)', title, flags=re.I)
        if team_match:
            teams = [
                clean_team_name(team_match.group(1)),
                clean_team_name(team_match.group(2))
            ]

    status = extract_status(soup)
    current_score = extract_current_score(soup)
    run_rate = extract_run_rate(soup)
    batting = extract_batting(soup)
    bowling = extract_bowling(soup)
    start_time = extract_start_time_from_match_page(soup)
    scorecard_available = bool(current_score or batting or bowling)

    return {
        'title': title,
        'teams': teams,
        'status': status,
        'scorecard_available': scorecard_available,
        'scorecard_status': 'available' if scorecard_available else 'unavailable',
        'start_time': start_time,
        'current_score': current_score,
        'run_rate': run_rate,
        'batting': batting,
        'bowling': bowling
    }


def extract_status(soup):
    """Extract match status from scorecard."""
    complete_div = soup.find('div', class_='cb-text-complete')
    if complete_div:
        return complete_div.get_text(strip=True)
    
    live_div = soup.find('div', class_='cb-text-live')
    if live_div:
        return live_div.get_text(strip=True)
    
    preview_div = soup.find('div', class_='cb-text-preview')
    if preview_div:
        return preview_div.get_text(strip=True)
    
    return "Unknown"

def extract_current_score(soup):
    """Extract current score from innings header."""
    header = soup.find('div', class_='cb-scrd-hdr-rw')
    if not header:
        return None
    
    score_text = header.get_text(strip=True)
    match = re.search(r'([A-Z]+)\s+(\d+)-(\d+)\s*\((\d+\.?\d*)\)', score_text)
    if match:
        return {
            'team': match.group(1),
            'runs': int(match.group(2)),
            'wickets': int(match.group(3)),
            'overs': float(match.group(4))
        }
    return None

def extract_run_rate(soup):
    """Extract run rate from scorecard."""
    rr_text = soup.find(string=re.compile(r'RR:\s*(\d+\.?\d*)'))
    if rr_text:
        match = re.search(r'RR:\s*(\d+\.?\d*)', rr_text)
        if match:
            return float(match.group(1))
    return None

def extract_batting(soup):
    """Extract batting stats from scorecard."""
    batting = []
    batting_rows = soup.find_all('div', class_='cb-scrd-itms')
    
    for row in batting_rows:
        if row.find(string=re.compile(r'Overs|Maidens|Runs|Wkts|Econ')):
            continue
            
        cells = row.find_all('div', class_=lambda c: c and 'cb-col' in c)
        if len(cells) < 6:
            continue
        
        name_link = cells[0].find('a')
        name = name_link.get_text(strip=True) if name_link else cells[0].get_text(strip=True)
        name = name.replace(' *', '').replace('†', '').strip()
        
        try:
            runs = int(cells[1].get_text(strip=True)) if cells[1].get_text(strip=True).isdigit() else 0
            balls = int(cells[2].get_text(strip=True)) if cells[2].get_text(strip=True).isdigit() else 0
            fours = int(cells[3].get_text(strip=True)) if cells[3].get_text(strip=True).isdigit() else 0
            sixes = int(cells[4].get_text(strip=True)) if cells[4].get_text(strip=True).isdigit() else 0
            sr_text = cells[5].get_text(strip=True)
            sr = float(sr_text) if sr_text.replace('.', '').isdigit() else 0.0
            
            if runs > 0 or balls > 0:
                batting.append({
                    'name': name,
                    'runs': runs,
                    'balls': balls,
                    'fours': fours,
                    'sixes': sixes,
                    'sr': sr
                })
        except (ValueError, IndexError):
            continue
    
    # Remove duplicates
    unique = []
    seen = set()
    for b in batting:
        if b['name'] not in seen:
            seen.add(b['name'])
            unique.append(b)
    
    return unique

def extract_bowling(soup):
    """Extract bowling stats from scorecard."""
    bowling = []
    all_rows = soup.find_all('div', class_='cb-scrd-itms')
    
    for row in all_rows:
        cells = row.find_all('div', class_=lambda c: c and 'cb-col' in c)
        if len(cells) < 6:
            continue
        
        name_link = cells[0].find('a', href=lambda h: h and '/profiles/' in h)
        if not name_link:
            continue
            
        name = name_link.get_text(strip=True)
        
        try:
            overs_text = cells[1].get_text(strip=True)
            if not overs_text.replace('.', '').isdigit():
                continue
                
            overs = float(overs_text)
            maidens = int(cells[2].get_text(strip=True)) if cells[2].get_text(strip=True).isdigit() else 0
            runs = int(cells[3].get_text(strip=True)) if cells[3].get_text(strip=True).isdigit() else 0
            wickets = int(cells[4].get_text(strip=True)) if cells[4].get_text(strip=True).isdigit() else 0
            econ_text = cells[5].get_text(strip=True)
            econ = float(econ_text) if econ_text.replace('.', '').isdigit() else 0.0
            
            if overs > 0 or wickets > 0:
                bowling.append({
                    'name': name,
                    'overs': overs,
                    'maidens': maidens,
                    'runs': runs,
                    'wickets': wickets,
                    'econ': econ
                })
        except (ValueError, IndexError):
            continue
    
    return bowling