import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import wraps
from threading import Event, Lock, Thread
from flask import Flask, jsonify, request
from flask_cors import CORS
from markupsafe import escape

from .config import Config
from . import postgres_store
from .utils import setup_logging, success_response, error_response, json_error_response
from .scraper import (
    fetch_page,
    fetch_cricbuzz_match_json,
    fetch_json,
    parse_cricbuzz_json,
    extract_live_matches,
    extract_start_time_from_match_page,
    extract_match_data,
    clean_team_name,
)

def _team_name_is_unresolved(name):
    """Treat provider placeholders as missing rather than valid team labels."""
    normalized = re.sub(r"\s+", " ", str(name or "")).strip().casefold()
    return not normalized or normalized in {
        "unknown", "unknown team", "unknown teams", "tbc", "tbd",
        "to be confirmed", "to be announced", "team 1", "team 2",
        "home", "away", "n/a", "na", "null", "none",
    }


def _match_has_unresolved_teams(match):
    teams = match.get("teams") or []
    return len(teams) < 2 or any(_team_name_is_unresolved(team) for team in teams[:2])

def _is_softball_match(match):
    """Reject softball fixtures even when the provider labels them as cricket."""
    if not isinstance(match, dict):
        return False
    fields = [
        match.get("title"), match.get("match_format"), match.get("format"),
        match.get("match_type"), match.get("matchType"), match.get("series"),
        match.get("series_name"), match.get("seriesName"), match.get("tournament"),
        match.get("tournament_name"), match.get("competition"),
        match.get("competition_name"), match.get("sport"), match.get("sport_name"),
    ]
    return any(re.search(r"\bsoft\s*ball\b", str(v or ""), re.I) for v in fields)


def _is_excluded_domestic_competition(match):
    """Exclude Indian state-association tournaments, but keep franchise leagues."""
    if not isinstance(match, dict):
        return False
    fields = [
        match.get("title"), match.get("series"), match.get("series_name"),
        match.get("seriesName"), match.get("tournament"), match.get("tournament_name"),
        match.get("competition"), match.get("competition_name"),
    ]
    text = " ".join(str(v or "") for v in fields)
    return bool(re.search(
        r"\b(?:vijay\s+hazare(?:\s+trophy)?|ranji\s+trophy|"
        r"syed\s+mushtaq\s+ali(?:\s+trophy)?|duleep\s+trophy|deodhar\s+trophy|"
        r"irani\s+cup|ck\s+nayudu(?:\s+trophy)?|cooch\s+behar(?:\s+trophy)?|"
        r"vinoo\s+mankad(?:\s+trophy)?|vijay\s+merchant(?:\s+trophy)?|"
        r"senior\s+women'?s?\s+(?:one[- ]day|t20)(?:\s+trophy)?|"
        r"women'?s?\s+(?:u19|under[- ]19)\s+(?:one[- ]day|t20)(?:\s+trophy)?)\b",
        text, re.I,
    ))


def _is_excluded_fixture(match):
    """All provider matches are retained; Admin selection gates score polling."""
    return False


def _is_first_class_fixture(match):
    """Exclude first-class/four-day fixtures while retaining international Tests."""
    if not isinstance(match, dict):
        return False
    match_format = re.sub(
        r"[^a-z0-9]+", "_",
        str(match.get("match_format") or match.get("format") or "").strip().casefold(),
    ).strip("_")
    if match_format in {"first_class", "four_day", "firstclass", "fourday"}:
        return True
    title = " ".join(str(match.get(key) or "") for key in ("title", "series", "series_name", "tournament"))
    return bool(re.search(r"\b(first[- ]class|four[- ]day)\b", title, re.I))


def _is_live_match_status(status):
    """Accept only explicit in-progress provider states for scorecard work."""
    value = re.sub(r"\s+", " ", str(status or "")).strip().casefold()
    if value == "live":
        return True
    return bool(re.search(
        r"\b(in progress|innings break|stumps|lunch|tea|drinks|bad light|rain delay)\b",
        value,
    ))


def _normalized_team_label(name):
    """Normalize team labels for title/team consistency checks."""
    value = clean_team_name(str(name or ""))
    return re.sub(r"[^a-z0-9]+", "", value.casefold())


def _title_team_pair(title):
    """Return two labels only when a title explicitly names both teams."""
    value = str(title or "").strip()
    parts = re.split(r"\s+(?:vs?\.?|versus)\s+", value, maxsplit=1, flags=re.I)
    if len(parts) != 2:
        return None
    pair = [part.strip(" -|,:") for part in parts]
    # Cricbuzz appends round/format labels after the second team, e.g.
    # "South Africa vs England, 1st Test". They are not part of the team name.
    pair[1] = pair[1].split(",", 1)[0].strip()
    if any(not part or _team_name_is_unresolved(part) for part in pair):
        return None
    return pair


def _title_conflicts_with_teams(match):
    teams = (match.get("teams") or [])[:2]
    if len(teams) < 2 or any(_team_name_is_unresolved(team) for team in teams):
        return False
    title_pair = _title_team_pair(match.get("title"))
    if not title_pair:
        return False
    expected = {_normalized_team_label(team) for team in teams}
    actual = {_normalized_team_label(team) for team in title_pair}
    return len(expected) == 2 and len(actual) == 2 and expected != actual


def _match_needs_team_title_verification(match):
    return _match_has_unresolved_teams(match) or _title_conflicts_with_teams(match)


def enrich_missing_team_metadata(matches, limit=None, batch_size=20):
    """Resolve unresolved teams and explicit team/title conflicts by exact Match ID.

    Work is chunked to keep memory and upstream concurrency bounded. A caller
    may pass an explicit limit for tests or a deliberately restricted lookup.
    """
    candidates = []
    for match in matches:
        if not _match_needs_team_title_verification(match):
            continue
        try:
            match_id = int(match["id"])
        except (KeyError, TypeError, ValueError):
            logger.warning("Skipping team/title verification without a valid match ID: %s", match)
            continue
        candidates.append((match_id, match))
    if limit is not None:
        candidates = candidates[:max(0, int(limit))]
    if not candidates:
        return matches

    def enrich(candidate):
        match_id, _match = candidate
        try:
            _, detail, error = fetch_match_metadata(match_id)
            returned_id = (detail or {}).get("match_id")
            if returned_id is not None and str(returned_id) != str(match_id):
                logger.warning(
                    "Team/title verification rejected mismatched provider ID requested=%s returned=%s",
                    match_id, returned_id
                )
                return match_id, None, None
            teams = (detail or {}).get("teams") or []
            if (
                len(teams) >= 2
                and all(not _team_name_is_unresolved(team) for team in teams[:2])
            ):
                return match_id, [clean_team_name(team) for team in teams[:2]], detail
            if error:
                logger.debug("Team/title verification failed for match %s: %s", match_id, error)
        except Exception:
            logger.exception("Team/title verification raised for match %s", match_id)
        return match_id, None, None

    enriched = {}
    # Process all candidates, not just the first 20. Each chunk is limited to
    # three concurrent Cricbuzz lookups to protect the Render worker/provider.
    chunk_size = max(1, int(batch_size))
    for offset in range(0, len(candidates), chunk_size):
        chunk = candidates[offset:offset + chunk_size]
        try:
            with ThreadPoolExecutor(max_workers=min(3, len(chunk))) as executor:
                futures = [executor.submit(enrich, candidate) for candidate in chunk]
                for future in as_completed(futures):
                    match_id, teams, detail = future.result()
                    if teams:
                        enriched[match_id] = (teams, detail)
        except RuntimeError as exc:
            # During interpreter shutdown a daemonized poller may still be
            # finishing a request after ThreadPoolExecutor has been closed.
            # Metadata verification is best-effort; never fail the match feed.
            if "cannot schedule new futures after" not in str(exc):
                raise
            logger.warning(
                "Skipping remaining team metadata enrichment during shutdown: %s",
                exc,
            )
            break

    for match_id, match in candidates:
        resolved = enriched.get(match_id)
        if not resolved:
            continue
        teams, detail = resolved
        previous_teams = (match.get("teams") or [])[:2]
        previous_pair = {_normalized_team_label(team) for team in previous_teams}
        verified_pair = {_normalized_team_label(team) for team in teams}
        teams_conflict = (
            len(previous_teams) >= 2
            and all(not _team_name_is_unresolved(team) for team in previous_teams)
            and previous_pair != verified_pair
        )
        if _match_has_unresolved_teams(match) or teams_conflict:
            match["teams"] = teams

        detail = detail or {}
        current_title = str(match.get("title") or "").strip()
        title_is_unresolved = (
            not current_title
            or re.search(r"\b(?:unknown|tbc|tbd|to be confirmed)\b", current_title, re.I)
        )
        title_conflicts = _title_conflicts_with_teams({**match, "teams": teams})
        if title_is_unresolved or title_conflicts or teams_conflict:
            provider_title_pair = _title_team_pair(detail.get("title"))
            provider_title_matches = (
                provider_title_pair is not None
                and {_normalized_team_label(team) for team in provider_title_pair}
                    == verified_pair
            )
            match["title"] = (
                detail.get("title") if provider_title_matches
                else " vs ".join(teams)
            )
            if title_conflicts or teams_conflict:
                logger.warning(
                    "Corrected fixture team/title mismatch using verified Match ID %s",
                    match_id
                )
        # Fill missing schedule metadata from the same verified match-centre
        # response; never overwrite values already supplied by the schedule.
        for field in ("match_format", "start_time", "match_date"):
            if not match.get(field) and detail.get(field):
                match[field] = detail[field]
        if not match.get("match_date") and detail.get("start_time"):
            match["match_date"] = _match_date_iso(detail["start_time"])
    return matches


def fetch_match_detail(match_id, include_start_time=False, on_score=None, lightweight=False):
    """Fetch a compact score snapshot for polling or a fully enriched scorecard on demand.

    Cricbuzz's scorecard JSON can contain the innings total while omitting the
    batsmen/bowler tables. Returning that partial response immediately made the
    legacy /score and /score/live endpoints report Data Not Found for player
    names and figures even though the HTML scorecard still exposed them.
    """
    if callable(on_score):
        json_data, json_error = fetch_cricbuzz_match_json(
            match_id, on_score=on_score, include_commentary=not lightweight
        )
    else:
        json_data, json_error = fetch_cricbuzz_match_json(
            match_id, include_commentary=not lightweight
        )
    if json_data and json_data.get("title"):
        if lightweight:
            from bs4 import BeautifulSoup
            return BeautifulSoup("<html></html>", "lxml"), json_data, None
        needs_player_enrichment = (
            not json_data.get("batting") or not json_data.get("bowling")
        )
        needs_start_time = include_start_time and not json_data.get("start_time")
        needs_teams = _match_has_unresolved_teams(json_data)
        html_soup = None
        html_error = None

        # Only make the extra provider request when JSON is incomplete. Reuse
        # the same HTML response for player stats, teams, and scheduled time.
        if needs_player_enrichment or needs_start_time or needs_teams:
            html_soup, html_error = fetch_page(
                f"{Config.CRICBUZZ_URL}/live-cricket-scorecard/{match_id}"
            )
            if html_soup is not None and not callable(getattr(html_soup, "find", None)):
                logger.warning("Match %s HTML enrichment returned a non-HTML response", match_id)
                html_soup, html_error = None, "invalid_html_response"
            if html_soup is not None:
                canonical = html_soup.find("link", rel="canonical")
                og_url = html_soup.find("meta", property="og:url")
                page_url = (
                    (canonical.get("href") if canonical else None)
                    or (og_url.get("content") if og_url else None)
                    or ""
                )
                page_id_match = re.search(
                    r"/(?:live-cricket-scorecard|live-cricket-scores|cricket-match-facts)/(\d+)(?:/|$)",
                    page_url,
                    re.I,
                )
                if page_id_match and int(page_id_match.group(1)) != int(match_id):
                    logger.warning(
                        "Match HTML enrichment rejected mismatched provider ID requested=%s returned=%s",
                        match_id, page_id_match.group(1)
                    )
                    html_soup, html_error = None, "match_id_mismatch"
        if html_soup is not None:
            html_data = extract_match_data(html_soup)
            html_data["match_id"] = int(match_id)
            if not json_data.get("batting") and html_data.get("batting"):
                json_data["batting"] = html_data["batting"]
            if not json_data.get("bowling") and html_data.get("bowling"):
                json_data["bowling"] = html_data["bowling"]
            if not json_data.get("current_score") and html_data.get("current_score"):
                json_data["current_score"] = html_data["current_score"]
            if json_data.get("run_rate") is None and html_data.get("run_rate") is not None:
                json_data["run_rate"] = html_data["run_rate"]
            if needs_teams and len(html_data.get("teams") or []) >= 2:
                json_data["teams"] = html_data["teams"][:2]
            if needs_start_time:
                html_start = extract_start_time_from_match_page(html_soup)
                if html_start:
                    json_data["start_time"] = html_start

            if needs_player_enrichment:
                logger.info(
                    "Match %s player stats enrichment: batting=%s bowling=%s",
                    match_id,
                    len(json_data.get("batting") or []),
                    len(json_data.get("bowling") or []),
                )
        elif html_error:
            logger.debug(
                "Match %s HTML scorecard enrichment unavailable: %s",
                match_id, html_error
            )

        # Preserve the existing route contract while normalized data comes
        # from JSON plus any missing HTML scorecard fields.
        from bs4 import BeautifulSoup
        return BeautifulSoup("<html></html>", "lxml"), json_data, None

    # Lightweight live polling never falls back to HTML: retain the last good
    # in-memory score and retry the primary JSON on the next poll instead.
    if lightweight:
        return None, None, json_error or "scorecard_unavailable"

    # Keep HTML as a last-resort compatibility path, but cap it at two
    # variants. Four sequential page requests can stall a live poll for ~40s.
    paths = (
        f"/live-cricket-scorecard/{match_id}",
        f"/live-cricket-scores/{match_id}",
    )
    last_error = json_error or "http_404"
    title_fallback = None
    for path in paths:
        soup, error = fetch_page(f"{Config.CRICBUZZ_URL}{path}")
        if soup is None:
            last_error = error or last_error
            if error in ("timeout", "connection_error"):
                continue
            continue
        if not callable(getattr(soup, "find", None)):
            last_error = "invalid_html_response"
            continue
        canonical = soup.find("link", rel="canonical")
        og_url = soup.find("meta", property="og:url")
        page_url = (
            (canonical.get("href") if canonical else None)
            or (og_url.get("content") if og_url else None)
            or ""
        )
        page_id_match = re.search(
            r"/(?:live-cricket-scorecard|live-cricket-scores|cricket-match-facts)/(\d+)(?:/|$)",
            page_url,
            re.I,
        )
        if page_id_match and int(page_id_match.group(1)) != int(match_id):
            logger.warning(
                "Match HTML fallback rejected mismatched provider ID requested=%s returned=%s",
                match_id, page_id_match.group(1)
            )
            last_error = "match_id_mismatch"
            continue
        data = extract_match_data(soup)
        data["match_id"] = int(match_id)
        # Do not stop on a title-only page: later URL variants may contain the
        # scorecard. Keep the first safe title as a graceful unavailable fallback.
        if data.get("title") and title_fallback is None:
            title_fallback = (soup, data)
        if data.get("scorecard_available") or data.get("status") not in (None, "Unknown"):
            return soup, data, None
        last_error = "scorecard_unavailable"
    if title_fallback:
        return title_fallback[0], title_fallback[1], None
    return None, None, last_error


def fetch_match_metadata(match_id):
    """Fetch fixture metadata without touching Cricbuzz scorecard endpoints."""
    soup, error = fetch_page(
        f"{Config.CRICBUZZ_URL}/cricket-match-facts/{match_id}"
    )
    if soup is None:
        return None, None, error or "match_metadata_unavailable"
    if not callable(getattr(soup, "find", None)):
        return None, None, "invalid_match_metadata_response"

    canonical = soup.find("link", rel="canonical")
    og_url = soup.find("meta", property="og:url")
    page_url = (
        (canonical.get("href") if canonical else None)
        or (og_url.get("content") if og_url else None)
        or ""
    )
    page_id_match = re.search(
        r"/(?:live-cricket-scorecard|live-cricket-scores|cricket-match-facts)/(\d+)(?:/|$)",
        page_url,
        re.I,
    )
    if page_id_match and int(page_id_match.group(1)) != int(match_id):
        logger.warning(
            "Match metadata rejected mismatched provider ID requested=%s returned=%s",
            match_id, page_id_match.group(1)
        )
        return None, None, "match_id_mismatch"

    extracted = extract_match_data(soup)
    metadata = {
        "match_id": int(match_id),
        "title": extracted.get("title"),
        "teams": (extracted.get("teams") or [])[:2],
        "status": extracted.get("status"),
        "start_time": extracted.get("start_time")
            or extract_start_time_from_match_page(soup),
    }
    return soup, metadata, None


# Setup logging
setup_logging()
logger = logging.getLogger(__name__)

# Live-score provider poller: one upstream refresh every three seconds,
# alternating the live/score phase. The two public routes share this snapshot.
_live_match_ids = []
_live_match_ids_lock = Lock()
# Completed matches are removed from the active poller and cannot be re-added
# by a later discovery refresh during this process lifetime.
_completed_live_match_ids = set()
# Final-result lookups are separate from the live-only score cache. Keep terminal
# scorecards briefly so backend retries do not repeatedly scrape Cricbuzz.
_final_result_snapshots = {}
_final_result_snapshots_lock = Lock()
_final_result_fetch_locks = {}
_live_score_snapshots = {}
_live_score_snapshots_lock = Lock()
_live_score_fetch_locks = {}
_poller_start_lock = Lock()
_poller_wakeup = Event()
_poller_started = False


def set_live_match_ids(match_ids):
    """Publish the currently live match IDs for the background provider poller."""
    normalized = []
    for match_id in match_ids:
        try:
            normalized.append(int(match_id))
        except (TypeError, ValueError):
            continue
    with _live_match_ids_lock:
        _live_match_ids[:] = [
            match_id for match_id in dict.fromkeys(normalized)
            if match_id not in _completed_live_match_ids
        ]
    if normalized:
        _poller_wakeup.set()


def is_terminal_match_snapshot(data):
    """Return true when provider status/result confirms that a match is over."""
    if not isinstance(data, dict):
        return False
    terminal_text = " ".join(
        str(data.get(key) or "")
        for key in ("status", "result", "match_result", "state", "match_status")
    )
    return bool(re.search(
        r"\b(completed|complete|finished|result|won|drawn|abandoned|cancelled|no\s+result|match\s+over)\b",
        terminal_text,
        re.IGNORECASE,
    ))


def mark_live_match_completed(match_id):
    """Stop future three-second score refreshes for a confirmed completed match."""
    try:
        normalized_id = int(match_id)
    except (TypeError, ValueError):
        return False
    with _live_match_ids_lock:
        _completed_live_match_ids.add(normalized_id)
        _live_match_ids[:] = [
            current_id for current_id in _live_match_ids
            if current_id != normalized_id
        ]
    logger.info(
        "Live-score polling stopped for completed match_id=%s remaining_live_matches=%s",
        normalized_id,
        len(_live_match_ids),
    )
    return True


def get_polled_match_detail(match_id, detailed=False):
    """Return a shared score snapshot, preferring saved PostgreSQL data for finals.

    Completed matches are never sent to the live scraper. For live matches, a
    provider failure falls back to the last durable local score snapshot.
    """
    normalized_id = int(match_id)
    saved = None
    if postgres_store.database_configured():
        try:
            saved = postgres_store.get_match_score(normalized_id)
        except Exception:
            logger.exception("Could not read saved PostgreSQL score match_id=%s", normalized_id)

    saved_status = str((saved or {}).get("status") or "").strip()
    saved_is_final = bool(re.search(
        r"\b(completed|complete|finished|result|won|drawn|abandoned|cancelled|no\s+result)\b",
        saved_status,
        re.IGNORECASE,
    ))

    with _live_match_ids_lock:
        is_live = normalized_id in _live_match_ids

    # Prefer the durable local snapshot, but an exact Match ID must also
    # resolve when it has not yet appeared in discovery or has left the live feed.
    if saved_is_final or not is_live:
        if saved and saved.get("title"):
            return {}, saved, None

        soup, data, error = fetch_match_detail(
            normalized_id, lightweight=not detailed
        )
        if soup is None or not isinstance(data, dict) or not data.get("title"):
            metadata_soup, metadata, metadata_error = fetch_match_metadata(normalized_id)
            if metadata_soup is not None and isinstance(metadata, dict):
                soup, data, error = metadata_soup, metadata, None
                data.setdefault("status", "Unknown")

        if soup is not None and isinstance(data, dict) and data.get("title"):
            fixture = {
                "id": str(normalized_id),
                "match_id": str(normalized_id),
                "title": data.get("title"),
                "teams": (data.get("teams") or [])[:2],
                "status": data.get("status") or "Unknown",
                "match_format": data.get("match_format") or data.get("format"),
                "start_time": data.get("start_time"),
                "match_date": _match_date_iso(data.get("start_time")),
                "tournament": data.get("tournament") or data.get("series"),
                "venue": data.get("venue"),
            }
            try:
                if postgres_store.database_configured():
                    postgres_store.save_fixtures([fixture], enqueue_webhook=False)
            except Exception:
                logger.exception("Could not persist match metadata match_id=%s", normalized_id)
            with _live_score_snapshots_lock:
                _live_score_snapshots[normalized_id] = (
                    soup, data, error, time.monotonic()
                )
            return soup, data, error
        return None, None, error or "match_not_found"

    with _live_score_snapshots_lock:
        snapshot = _live_score_snapshots.get(normalized_id)
        fetch_lock = _live_score_fetch_locks.setdefault(normalized_id, Lock())
    if snapshot and (not detailed or any(
        snapshot[1].get(field) for field in ("batting", "bowling", "innings")
    )):
        return snapshot[0], snapshot[1], snapshot[2]

    # Single-flight the initial cache miss per match.
    with fetch_lock:
        with _live_score_snapshots_lock:
            snapshot = _live_score_snapshots.get(normalized_id)
        if snapshot and (not detailed or any(
            snapshot[1].get(field) for field in ("batting", "bowling", "innings")
        )):
            return snapshot[0], snapshot[1], snapshot[2]

        with _live_match_ids_lock:
            is_live = normalized_id in _live_match_ids
        if not is_live:
            if saved and saved.get("title"):
                return {}, saved, None
            return None, None, "match_not_live"

        result = fetch_match_detail(normalized_id, lightweight=not detailed)
        soup, data, error = result
        if soup is not None and data:
            with _live_score_snapshots_lock:
                _live_score_snapshots[normalized_id] = (soup, data, error, time.monotonic())
            return result

        # Keep the last known local score visible during provider outages.
        if saved and saved.get("title"):
            logger.warning(
                "Provider score unavailable; serving saved PostgreSQL score match_id=%s error=%s",
                normalized_id, error,
            )
            return {}, saved, None
        return result

def _live_score_poll_loop():
    last_heartbeat = 0.0
    while True:
        with _live_match_ids_lock:
            match_ids = list(_live_match_ids)
        now = time.monotonic()
        if not match_ids:
            if now - last_heartbeat >= 60.0:
                logger.info(
                    "Live-score poller heartbeat state=waiting_for_discovery live_match_count=0"
                )
                last_heartbeat = now
            # No live fixtures: let the discovery loop wake the poller every 10 minutes.
            _poller_wakeup.wait(timeout=600)
            _poller_wakeup.clear()
            continue

        started = time.monotonic()
        refreshed_count = 0

        def refresh_match(match_id):
            try:
                soup, data, error = fetch_match_detail(match_id, lightweight=True)
                if soup is not None and data:
                    with _live_score_snapshots_lock:
                        _live_score_snapshots[match_id] = (soup, data, error, time.monotonic())
                    if is_terminal_match_snapshot(data):
                        mark_live_match_completed(match_id)
                        logger.info(
                            "Provider confirmed final result; match removed from live polling match_id=%s status=%s",
                            match_id, data.get("status"),
                        )
                        return True
                    logger.info(
                        "Provider score refreshed match_id=%s score=%s",
                        match_id, data.get("current_score")
                    )
                    return True
                logger.warning(
                    "Provider score refresh failed match_id=%s: %s",
                    match_id, error
                )
            except Exception:
                logger.exception("Provider score refresh crashed for match_id=%s", match_id)
            return False

        # Refresh all currently live matches, with bounded provider concurrency.
        with ThreadPoolExecutor(max_workers=min(3, len(match_ids))) as executor:
            futures = [executor.submit(refresh_match, match_id) for match_id in match_ids]
            for future in as_completed(futures):
                if future.result():
                    refreshed_count += 1

        elapsed = time.monotonic() - started
        if time.monotonic() - last_heartbeat >= 60.0:
            logger.info(
                "Live-score poller heartbeat state=running live_match_count=%s refreshed_count=%s cycle_seconds=%.2f",
                len(match_ids), refreshed_count, elapsed
            )
            last_heartbeat = time.monotonic()

        # Start the next provider refresh cycle no sooner than three seconds
        # after this cycle began; slow provider responses naturally extend it.
        time.sleep(max(0.0, 3.0 - elapsed))


def start_live_score_poller():
    """Start exactly one daemon poller in the single Gunicorn worker."""
    global _poller_started
    with _poller_start_lock:
        if _poller_started:
            return
        Thread(
            target=_live_score_poll_loop,
            name="cricket-live-score-poller",
            daemon=True,
        ).start()
        _poller_started = True
        logger.info("Live-score provider poller started: refreshes live matches every 3 seconds (max 3 concurrent); idle interval 600 seconds")


# Shared schedule snapshot: live and upcoming endpoints consume the same
# provider response instead of independently scraping Cricbuzz on every poll.
_schedule_cache = {"expires_at": 0.0, "soup": None, "matches": None, "error": None}
_schedule_cache_lock = Lock()


def clear_schedule_cache():
    """Clear the process-local schedule snapshot (also used by unit tests)."""
    with _schedule_cache_lock:
        _schedule_cache.update(expires_at=0.0, soup=None, matches=None, error=None)


def get_schedule_snapshot():
    """Return a bounded, short-lived all-format schedule snapshot."""
    if _schedule_cache["expires_at"] > time.monotonic():
        return (_schedule_cache["soup"], list(_schedule_cache["matches"] or []),
                _schedule_cache["error"])

    # Never make health checks wait behind an upstream refresh. If another
    # request is refreshing, serve a stale snapshot or fail this data request
    # quickly while the refresh continues.
    if not _schedule_cache_lock.acquire(blocking=False):
        if _schedule_cache["soup"] is not None:
            return (_schedule_cache["soup"], list(_schedule_cache["matches"] or []), None)
        return None, [], "refresh_in_progress"
    try:
        if _schedule_cache["expires_at"] > time.monotonic():
            return (_schedule_cache["soup"], list(_schedule_cache["matches"] or []),
                    _schedule_cache["error"])

        schedule_url = f"{Config.CRICBUZZ_URL}/cricket-schedule/upcoming-series/all"
        soup, error = fetch_page(schedule_url)
        matches = extract_live_matches(soup, schedule_mode=True) if soup is not None else []

        # Cricbuzz may serve an empty desktop schedule to automated clients or
        # redirect the desktop host into a loop. Try the mobile host once.
        if not matches:
            mobile_url = "https://m.cricbuzz.com/cricket-schedule/upcoming-series/all"
            mobile_soup, mobile_error = fetch_page(mobile_url)
            if mobile_soup is not None:
                mobile_matches = extract_live_matches(mobile_soup, schedule_mode=True)
                if mobile_matches:
                    soup, matches, error = mobile_soup, mobile_matches, None
            elif soup is None:
                error = mobile_error or error
            else:
                logger.warning("Mobile Cricbuzz schedule fallback failed: %s", mobile_error)

        if soup is not None:
            _schedule_cache.update(
                # Upcoming fixture discovery is hourly; live scores use the
                # independent three-second in-memory poller.
                expires_at=time.monotonic() + 3600.0,
                soup=soup,
                matches=list(matches),
                error=None,
            )
        else:
            logger.warning("Cricbuzz schedule fetch failed: %s", error)
        return soup, matches, error
    finally:
        _schedule_cache_lock.release()


# Simple in-memory cache
def cache_ttl(seconds=Config.CACHE_TTL):
    def decorator(func):
        cache = {}
        cache_lock = Lock()
        inflight = {}
        @wraps(func)
        def wrapper(*args, **kwargs):
            # Include query parameters in cache identity. Without this,
            # /upcoming-matches?page=2 reuses page 1's cached payload.
            try:
                query_key = request.full_path
            except RuntimeError:
                query_key = ""
            key = str(args) + str(kwargs) + query_key
            with cache_lock:
                cached = cache.get(key)
                if cached and time.time() - cached[1] < seconds:
                    return cached[0]
                flight_lock = inflight.setdefault(key, Lock())

            # Single-flight refresh without blocking other Gunicorn threads.
            # Concurrent callers get a recent stale response, or a quick 503
            # when no prior response exists, leaving /health free to respond.
            if not flight_lock.acquire(blocking=False):
                if cached and time.time() - cached[1] < max(seconds * 4, 60):
                    return cached[0]
                return error_response(503, 'REFRESH_IN_PROGRESS', 'Data refresh is in progress')

            try:
                with cache_lock:
                    cached = cache.get(key)
                    if cached and time.time() - cached[1] < seconds:
                        return cached[0]

                result = func(*args, **kwargs)
                response = result[0] if isinstance(result, tuple) and result else result
                status_code = getattr(response, "status_code", None)
                if isinstance(result, tuple) and len(result) > 1 and isinstance(result[1], int):
                    status_code = result[1]
                if status_code is None or status_code < 500:
                    with cache_lock:
                        cache[key] = (result, time.time())
                return result
            finally:
                flight_lock.release()
        return wrapper
    return decorator

def _match_date_iso(start_time):
    """Return an ISO date only when the source provides a parseable date."""
    if not start_time:
        return None
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(start_time).replace('Z', '+00:00')).date().isoformat()
    except (TypeError, ValueError):
        return None


def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)
    CORS(app, origins=Config.CORS_ORIGINS)

    @app.route('/')
    def home():
        return success_response({
            'api_name': 'Cricket API',
            'version': Config.API_VERSION,
            'endpoints': [
                '/health',
                '/live-matches',
                '/upcoming-matches?page=1&per_page=20',
                '/matches/{id}/live',
                '/matches/{id}/score',
                '/matches/{id}/graphs?iid=1',
                '/score?id={id} (legacy)',
                '/score/live?id={id} (legacy)'
            ]
        }, message='Cricket API - Scrapes live data from Cricbuzz')

    @app.route('/health')
    def health():
        return success_response({
            'status': 'ok',
            'uptime': int(time.time() - Config.START_TIME),
            'version': Config.API_VERSION,
            'timestamp': int(time.time())
        })

    @app.route('/live-matches', methods=['GET'])
    @cache_ttl(60)
    def live_matches():
        """Return all currently live matches with start times."""
        url = f"{Config.CRICBUZZ_URL}/"
        soup, error = fetch_page(url)
        if soup is None:
            if error == "timeout":
                return error_response(503, 'SERVICE_UNAVAILABLE', 'Cricbuzz is not responding')
            elif error == "connection_error":
                return error_response(503, 'SERVICE_UNAVAILABLE', 'Cannot connect to Cricbuzz')
            else:
                return error_response(500, 'SCRAPER_FAILED', 'Failed to fetch live matches')
        
        matches = extract_live_matches(soup)
        # Preserve every provider-listed match; score polling is controlled by Admin selection.
        # Do not perform match-facts lookups during live-feed requests.
        by_id = {}
        for item in matches:
            try:
                if not _is_excluded_fixture(item) and _is_live_match_status(item.get("status")):
                    by_id[int(item["id"])] = item
            except (KeyError, TypeError, ValueError):
                continue
        clean_matches = []
        for m in by_id.values():
            # _is_live_match_status already validates provider in-progress states;
            # retain innings breaks, stumps, and other recognized live states.
            try:
                clean_matches.append({
                    'id': int(m['id']),
                    'teams': m.get('teams', [])[:2],
                    'title': m['title'],
                    'status': 'Live',
                    'match_format': m.get('match_format'),
                    'start_time': m.get('start_time')
                })
            except (KeyError, TypeError, ValueError) as exc:
                logger.warning("Skipping malformed live match entry: %s", exc)
                continue

        set_live_match_ids([match["id"] for match in clean_matches])
        logger.info("Returning %s currently live matches", len(clean_matches))
        return success_response({'matches': clean_matches})

    @app.route('/upcoming-matches', methods=['GET'])
    @cache_ttl(60)
    def upcoming_matches():
        """Return scheduled fixtures across all provider-listed formats."""
        # The homepage only contains a small "current matches" carousel. It
        # omits future fixtures (including dates later in the current month).
        # Use Cricbuzz's all-categories schedule page as the source of truth.
        # Reuse the same provider snapshot as the live feed. This prevents
        # multiple app polls from creating parallel schedule scrapes.
        soup, matches, error = get_schedule_snapshot()

        if soup is None:
            if error == "timeout":
                return error_response(503, 'SERVICE_UNAVAILABLE', 'Cricbuzz schedule is not responding')
            elif error == "connection_error":
                return error_response(503, 'SERVICE_UNAVAILABLE', 'Cannot connect to Cricbuzz schedule')
            return error_response(500, 'SCRAPER_FAILED', 'Failed to fetch cricket schedule')

        # Paginate the complete fixture list, not just the first eight cards.
        # Keep a conservative page size to protect the free Render worker.
        try:
            page = max(1, int(request.args.get('page', '1')))
        except (TypeError, ValueError):
            page = 1
        try:
            per_page = min(50, max(1, int(request.args.get('per_page', '20'))))
        except (TypeError, ValueError):
            per_page = 20

        status_counts = {}
        for match in matches:
            status = str(match.get('status', 'unknown')).strip().lower() or 'unknown'
            status_counts[status] = status_counts.get(status, 0) + 1
        logger.info("Upcoming schedule parsed %s unique matches; status distribution=%s", len(matches), status_counts)

        # A schedule page can contain stale result cards and incomplete links.
        # Publish only verifiable future fixtures: a real date/time, two teams,
        # and no result wording. This prevents historical "Won" cards and
        # title-only links from being mislabeled as Upcoming.
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        result_words = re.compile(
            r"\b(?:won|completed|complete|result|drawn|abandoned|no\s+result|match\s+over)\b",
            re.IGNORECASE
        )
        scheduled = []
        rejected = {
            "not_upcoming": 0, "missing_datetime": 0, "missing_teams": 0,
            "result_title": 0,
        }

        # Validate schedule data as supplied. Avoid per-fixture match-facts
        # requests here: incomplete fixtures remain safely excluded rather than
        # blocking the entire feed on slow upstream metadata calls.
        for match in matches:
            if _is_excluded_fixture(match):
                continue
            if str(match.get('status', '')).strip().lower() != 'upcoming':
                rejected["not_upcoming"] += 1
                continue
            teams = match.get('teams') or []
            if len(teams) < 2 or not all(str(team).strip() for team in teams[:2]):
                rejected["missing_teams"] += 1
                continue
            start_time = match.get('start_time')
            try:
                parsed_start = datetime.fromisoformat(str(start_time).replace('Z', '+00:00'))
                if parsed_start.tzinfo is None:
                    parsed_start = parsed_start.replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                # The schedule page itself supplies an authoritative date
                # heading even when it omits a kickoff time. Keep future-date
                # fixtures without fabricating a clock time; same-day entries
                # still require an exact provider start time for safe status.
                try:
                    source_date = datetime.fromisoformat(str(match.get("match_date"))).date()
                except (TypeError, ValueError):
                    rejected["missing_datetime"] += 1
                    continue
                if source_date <= now.date():
                    rejected["missing_datetime"] += 1
                    continue
                parsed_start = datetime.combine(source_date, datetime.min.time(), tzinfo=timezone.utc)
            if parsed_start <= now:
                rejected["not_upcoming"] += 1
                continue
            if result_words.search(str(match.get('title') or '')):
                rejected["result_title"] += 1
                continue
            scheduled.append(match)
        logger.info(
            "Upcoming fixture validation kept=%s rejected=%s",
            len(scheduled), rejected
        )
        total = len(scheduled)
        total_pages = (total + per_page - 1) // per_page
        start_index = (page - 1) * per_page
        page_matches = scheduled[start_index:start_index + per_page]

        # Resolve missing fixture metadata through the match-facts page only.
        # This endpoint is separate from the live scorecard API.
        def enrich(match):
            match_id = int(match["id"])
            detail_soup, detail, detail_error = fetch_match_metadata(match_id)
            returned_id = (detail or {}).get("match_id")
            if returned_id is not None and str(returned_id) != str(match_id):
                logger.warning(
                    "Upcoming metadata lookup rejected mismatched match ID requested=%s returned=%s",
                    match_id, returned_id
                )
                return match_id, None
            if detail_soup is None:
                logger.warning(
                    "Upcoming metadata enrichment failed for match %s: %s",
                    match_id, detail_error
                )
                return match_id, None
            return match_id, detail

        incomplete = [
            match for match in page_matches
            if len(match.get("teams") or []) < 2 or not match.get("start_time")
        ][:6]
        details_by_id = {}
        if incomplete:
            with ThreadPoolExecutor(max_workers=3) as executor:
                futures = [executor.submit(enrich, match) for match in incomplete]
                for future in as_completed(futures):
                    try:
                        match_id, detail = future.result()
                        if detail:
                            details_by_id[match_id] = detail
                    except Exception:
                        logger.exception("Unexpected upcoming match metadata enrichment error")

        result = []
        for match in page_matches:
            detail = details_by_id.get(int(match["id"]))
            title = (detail or {}).get("title") or match.get("title") or ""
            teams = match.get("teams") or []
            if len(teams) < 2 and detail and len(detail.get("teams") or []) >= 2:
                teams = detail["teams"][:2]
            teams = [clean_team_name(name) for name in teams[:2]]
            start_time = match.get("start_time") or ((detail or {}).get("start_time"))
            try:
                result.append({
                    'id': int(match['id']),
                    'teams': teams,
                    'title': title,
                    'status': 'Upcoming',
                    'match_format': match.get('match_format'),
                    'start_time': start_time,
                    'match_date': _match_date_iso(start_time) or match.get('match_date')
                })
            except (KeyError, TypeError, ValueError):
                logger.warning("Skipping malformed upcoming match entry: %s", match)
        logger.info("Returning %s upcoming matches across all formats (page %s/%s)", len(result), page, total_pages)
        return success_response({
            'matches': result,
            'pagination': {
                'page': page,
                'per_page': per_page,
                'total': total,
                'total_pages': total_pages,
                'has_next': page < total_pages,
                'has_previous': page > 1
            }
        })

    @app.route('/matches/<int:match_id>/live', methods=['GET'])
    @cache_ttl(3)
    def match_live(match_id):
        """Return live score for a specific match."""
        soup, data, error = get_polled_match_detail(match_id)
        if soup is None:
            if error == "timeout":
                return error_response(503, 'SERVICE_UNAVAILABLE', 'Cricbuzz is not responding')
            elif error == "connection_error":
                return error_response(503, 'SERVICE_UNAVAILABLE', 'Cannot connect to Cricbuzz')
            elif error == "http_404":
                return error_response(404, 'MATCH_NOT_FOUND', f'No match found with id {match_id}')
            else:
                return error_response(500, 'SCRAPER_FAILED', 'Failed to fetch match data')

        if not data.get('title'):
            return error_response(404, 'MATCH_NOT_FOUND', f'No match found with id {match_id}')

        batting = data.get('batting') or []
        bowling = data.get('bowling') or []
        response_data = {
            'match_id': match_id,
            'title': data['title'],
            'teams': data.get('teams', []),
            'status': data.get('status') or 'Unknown',
            'start_time': data.get('start_time'),
            'current_score': data.get('current_score'),
            'current_innings': data.get('current_innings'),
            'run_rate': data.get('run_rate'),
            'match_format': data.get('match_format'),
            'ball_by_ball': data.get('ball_by_ball', []),
            'win_probability': data.get('win_probability'),
            'probability_timeline': data.get('probability_timeline', []),
            # Live endpoint is intentionally a compact live summary. Full
            # innings, batting/bowling tables, extras and wickets belong to
            # the dedicated /score endpoint.
            'batting': batting[:2],
            'bowling': bowling[:2],
        }
        return success_response(response_data)

    @app.route('/matches/<int:match_id>/score', methods=['GET'])
    def match_score(match_id):
        """Return the complete scorecard, including every innings and player row."""
        soup, data, error = get_polled_match_detail(match_id, detailed=True)
        if soup is None or not data or not data.get('title'):
            if error == "timeout":
                return error_response(503, 'SERVICE_UNAVAILABLE', 'Cricbuzz is not responding')
            if error == "connection_error":
                return error_response(503, 'SERVICE_UNAVAILABLE', 'Cannot connect to Cricbuzz')
            if error == "http_404":
                return error_response(404, 'MATCH_NOT_FOUND', f'No match found with id {match_id}')
            return error_response(404, 'MATCH_NOT_FOUND', f'No match found with id {match_id}')

        return success_response({
            'match_id': match_id,
            'title': data['title'],
            'teams': data.get('teams', []),
            'status': data.get('status') or 'Unknown',
            'scorecard_available': bool(data.get('scorecard_available')),
            'scorecard_status': data.get('scorecard_status') or 'unavailable',
            'scorecard_message': (
                None if data.get('scorecard_available')
                else 'Full scorecard data is not available from Cricbuzz yet.'
            ),
            'start_time': data.get('start_time'),
            'current_score': data.get('current_score'),
            'current_innings': data.get('current_innings'),
            'innings': data.get('innings', []),
            'run_rate': data.get('run_rate'),
            'match_format': data.get('match_format'),
            'ball_by_ball': data.get('ball_by_ball', []),
            'win_probability': data.get('win_probability'),
            'probability_timeline': data.get('probability_timeline', []),
            'batting': data.get('batting', []),
            'bowling': data.get('bowling', []),
            'extras': data.get('extras'),
            'fall_of_wickets': data.get('fall_of_wickets', []),
        })

    @app.route('/matches/<int:match_id>/result', methods=['GET'])
    def match_result(match_id):
        """Fetch a compact final-result snapshot even after a match leaves the live feed.

        This endpoint deliberately does not expose commentary, ball-by-ball data,
        or player scorecards. It fetches one Cricbuzz scorecard JSON payload and
        caches the normalized result in memory; no database writes are performed.
        """
        if match_id <= 0:
            return error_response(400, 'INVALID_MATCH_ID', 'match_id must be positive')

        now = time.monotonic()
        with _final_result_snapshots_lock:
            cached = _final_result_snapshots.get(match_id)
            fetch_lock = _final_result_fetch_locks.setdefault(match_id, Lock())
        if cached and cached[0] > now:
            return success_response(cached[1])

        with fetch_lock:
            now = time.monotonic()
            with _final_result_snapshots_lock:
                cached = _final_result_snapshots.get(match_id)
            if cached and cached[0] > now:
                return success_response(cached[1])

            payload, fetch_error = fetch_json(
                f"{Config.CRICBUZZ_URL}/api/mcenter/scorecard/{match_id}"
            )
            if payload is None:
                if fetch_error in ('timeout', 'connection_error', 'http_502', 'http_503', 'http_504'):
                    return error_response(503, 'SERVICE_UNAVAILABLE', 'Cricbuzz result is temporarily unavailable')
                return error_response(404, 'RESULT_NOT_AVAILABLE', 'No result scorecard is available for this match')

            data = parse_cricbuzz_json(match_id, payload, payload)
            if not data or not data.get('title'):
                return error_response(404, 'RESULT_NOT_AVAILABLE', 'Cricbuzz did not return a usable scorecard')

            status = str(data.get('status') or 'Unknown').strip()
            innings = data.get('innings') if isinstance(data.get('innings'), list) else []
            compact_innings = [{
                'innings_number': item.get('innings_number'),
                'batting_team': item.get('batting_team'),
                'runs': item.get('runs'),
                'wickets': item.get('wickets'),
                'overs': item.get('overs'),
                'extras': item.get('extras'),
            } for item in innings if isinstance(item, dict)]
            result_data = {
                'match_id': match_id,
                'title': data.get('title'),
                'teams': (data.get('teams') or [])[:2],
                'status': status,
                'result': status,
                'current_innings': data.get('current_innings'),
                'innings': compact_innings,
                'source': 'cricbuzz',
                'final_result_only': True,
            }
            # Cache live/non-terminal responses briefly, completed results longer.
            ttl = 300 if re.search(r'\b(won|drawn|abandoned|no\s+result|match\s+over)\b', status, re.I) else 30
            with _final_result_snapshots_lock:
                _final_result_snapshots[match_id] = (time.monotonic() + ttl, result_data)
            return success_response(result_data)

    @app.route('/matches/<int:match_id>/graphs', methods=['GET'])
    @cache_ttl(20)
    def match_graphs(match_id):
        """Return raw graph payloads supplied by Cricbuzz; never calculate chart values."""
        try:
            innings_id = int(request.args.get('iid', '1'))
        except (TypeError, ValueError):
            return error_response(400, 'INVALID_INNINGS', 'iid must be an integer from 1 to 4')
        if innings_id < 1 or innings_id > 4:
            return error_response(400, 'INVALID_INNINGS', 'iid must be an integer from 1 to 4')

        base = f"{Config.CRICBUZZ_URL}/api/mcenter/v1/{match_id}"
        provider_paths = {
            'overs': f"{base}/oversGraph",
            'balls': f"{base}/ballsGraph?iid={innings_id}",
            'partnerships': f"{base}/partnershipGraph",
        }
        graphs = {}
        provider_errors = {}
        for graph_name, graph_url in provider_paths.items():
            payload, fetch_error = fetch_json(graph_url, allow_list=True)
            graphs[graph_name] = payload
            if fetch_error:
                provider_errors[graph_name] = fetch_error

        available = {
            name: payload is not None and payload not in ({}, [])
            for name, payload in graphs.items()
        }
        any_available = any(available.values())
        return success_response({
            'match_id': match_id,
            'innings_id': innings_id,
            'source': 'cricbuzz',
            'source_data_only': True,
            'available': available,
            'graphs': graphs,
            'provider_errors': provider_errors,
            'message': None if any_available else 'Cricbuzz did not return graph data for this match/innings.'
        })

    # Legacy endpoints
    @app.route('/score', methods=['GET'])
    def score_legacy():
        match_id = escape(request.args.get('id', ''))
        if not match_id:
            return json_error_response()

        try:
            match_id_int = int(match_id)
        except ValueError:
            return json_error_response()

        soup, data, error = get_polled_match_detail(match_id_int)
        
        def fallback_response():
            return jsonify({
                'title': 'Data Not Found',
                'update': 'Data Not Found',
                'livescore': 'Data Not Found',                'runrate': 'Data Not Found',
                'batterone': 'Data Not Found',
                'batsmanonerun': 'Data Not Found',
                'batsmanoneball': 'Data Not Found',
                'batsmanonesr': 'Data Not Found',
                'battertwo': 'Data Not Found',
                'batsmantworun': 'Data Not Found',
                'batsmantwoball': 'Data Not Found',
                'batsmantwosr': 'Data Not Found',
                'bowlerone': 'Data Not Found',
                'bowleroneover': 'Data Not Found',
                'bowleronerun': 'Data Not Found',
                'bowleronewickers': 'Data Not Found',
                'bowleroneeconomy': 'Data Not Found',
                'bowlertwo': 'Data Not Found',
                'bowlertwoover': 'Data Not Found',
                'bowlertworun': 'Data Not Found',
                'bowlertwowickers': 'Data Not Found',
                'bowlertwoeconomy': 'Data Not Found'
            })

        if soup is None:
            return fallback_response()

        if not data.get('title'):
            return fallback_response()

        batting = data.get('batting', [])
        bowling = data.get('bowling', [])
        
        batter_one = batting[0] if len(batting) > 0 else {}
        batter_two = batting[1] if len(batting) > 1 else {}
        bowler_one = bowling[0] if len(bowling) > 0 else {}
        bowler_two = bowling[1] if len(bowling) > 1 else {}
        
        current = data.get('current_score', {})
        livescore = f"{current.get('team', '')} {current.get('runs', 0)}-{current.get('wickets', 0)} ({current.get('overs', 0)})" if current else 'Data Not Found'
        run_rate_val = data.get('run_rate')
        runrate_str = f"CRR: {run_rate_val}" if run_rate_val is not None else 'Data Not Found'

        return jsonify({
            'title': data.get('title', 'Data Not Found'),
            'update': data.get('status', 'Data Not Found'),
            'livescore': livescore,
            'runrate': runrate_str,
            'batterone': batter_one.get('name', 'Data Not Found'),
            'batsmanonerun': str(batter_one.get('runs', 'Data Not Found')),
            'batsmanoneball': f"({batter_one.get('balls', 'Data Not Found')})" if batter_one.get('balls') is not None else 'Data Not Found',
            'batsmanonesr': str(batter_one.get('sr', 'Data Not Found')),
            'battertwo': batter_two.get('name', 'Data Not Found'),
            'batsmantworun': str(batter_two.get('runs', 'Data Not Found')),
            'batsmantwoball': f"({batter_two.get('balls', 'Data Not Found')})" if batter_two.get('balls') is not None else 'Data Not Found',
            'batsmantwosr': str(batter_two.get('sr', 'Data Not Found')),
            'bowlerone': bowler_one.get('name', 'Data Not Found'),
            'bowleroneover': str(bowler_one.get('overs', 'Data Not Found')),
            'bowleronerun': str(bowler_one.get('runs', 'Data Not Found')),
            'bowleronewickers': str(bowler_one.get('wickets', 'Data Not Found')),
            'bowleroneeconomy': str(bowler_one.get('econ', 'Data Not Found')),
            'bowlertwo': bowler_two.get('name', 'Data Not Found'),
            'bowlertwoover': str(bowler_two.get('overs', 'Data Not Found')),
            'bowlertworun': str(bowler_two.get('runs', 'Data Not Found')),
            'bowlertwowickers': str(bowler_two.get('wickets', 'Data Not Found')),
            'bowlertwoeconomy': str(bowler_two.get('econ', 'Data Not Found'))
        })

    @app.route('/score/live', methods=['GET'])
    def live_legacy():
        match_id = escape(request.args.get('id', ''))
        if not match_id:
            return json_error_response()
            
        try:
            match_id_int = int(match_id)
        except ValueError:
            return json_error_response()

        resp = score_legacy()
        data = resp.get_json()
        
        if data.get('title') != 'Data Not Found':
            return jsonify({
                'success': 'true',
                'livescore': {
                    'title': data['title'],
                    'update': data['update'],
                    'current': data['livescore'],
                    'runrate': data['runrate'],
                    'batsman': data['batterone'],
                    'batsmanrun': data['batsmanonerun'],
                    'ballsfaced': data['batsmanoneball'],
                    'sr': data['batsmanonesr'],
                    'batsmantwo': data['battertwo'],
                    'batsmantworun': data['batsmantworun'],
                    'batsmantwoballfaced': data['batsmantwoball'],
                    'batsmantwosr': data['batsmantwosr'],
                    'bowler': data['bowlerone'],
                    'bowlerover': data['bowleroneover'],
                    'bowlerruns': data['bowleronerun'],
                    'bowlerwickets': data['bowleronewickers'],
                    'bowlereconomy': data['bowleroneeconomy'],
                    'bowlertwo': data['bowlertwo'],
                    'bowlertwoover': data['bowlertwoover'],
                    'bowlertworuns': data['bowlertworun'],
                    'bowlertwowickets': data['bowlertwowickers'],
                    'bowlertwoeconomy': data['bowlertwoeconomy']
                }
            })
        else:
            return jsonify({'success': 'false', 'livescore': {}})

    @app.errorhandler(404)
    def not_found(e):
        return error_response(404, 'NOT_FOUND', 'Endpoint not found')

    @app.errorhandler(500)
    def internal_error(e):
        logger.error(f"Internal server error: {e}")
        return error_response(500, 'INTERNAL_ERROR', 'An unexpected error occurred')

    return app

if __name__ == '__main__':
    app = create_app()
    app.run(host=Config.HOST, port=Config.PORT, debug=True)