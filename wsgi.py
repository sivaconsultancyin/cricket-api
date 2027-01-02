import base64
import hashlib
import hmac
import gzip
import json
import logging
import os
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Lock, Thread

import requests
from flask import Response, jsonify, request, send_from_directory, stream_with_context

from app import main as cricket_main
from app.data_recovery import recover_match_data
from app.live_status import is_confirmed_live_match
from app import postgres_store

logger = logging.getLogger(__name__)
app = cricket_main.create_app()

# Phone-friendly dashboard served by the same local API process.
@app.route("/dashboard", methods=["GET"])
def cricket_dashboard():
    return send_from_directory(os.path.join(os.path.dirname(__file__), "frontend"), "index.html")


def _local_matches_payload(status):
    """Build one local PostgreSQL snapshot for both JSON and SSE clients."""
    if not postgres_store.database_configured():
        return {"success": False, "message": "Local PostgreSQL is not configured"}, 503

    status = str(status or "live").strip().lower()
    if status == "live":
        condition = """(
            LOWER(COALESCE(m.status, '')) ~
                '(live|in[[:space:]_]+progress|innings?[[:space:]_]+break|stumps|lunch|tea|drinks|bad[[:space:]]+light|rain[[:space:]]+delay)'
            OR LOWER(COALESCE(m.current_score->>'status', '')) ~
                '(live|in[[:space:]_]+progress|innings?[[:space:]_]+break|stumps|lunch|tea|drinks|bad[[:space:]]+light|rain[[:space:]]+delay)'
            OR (
                EXISTS (
                    SELECT 1 FROM cricket_score_history AS sh
                    WHERE sh.match_id = m.match_id
                )
                AND LOWER(COALESCE(m.status, '')) !~
                    '(upcoming|preview|scheduled|completed|complete|finished|result|won|drawn|abandoned|cancelled|no[[:space:]]+result|match[[:space:]]+over)'
                AND LOWER(COALESCE(m.current_score->>'status', '')) !~
                    '(upcoming|preview|scheduled|completed|complete|finished|result|won|drawn|abandoned|cancelled|no[[:space:]]+result|match[[:space:]]+over)'
            )
        )
        AND r.match_id IS NULL
        AND NOT (
            LOWER(COALESCE(m.status, '')) ~
                '(completed|complete|finished|result|won|drawn|abandoned|cancelled|no[[:space:]]+result|match[[:space:]]+over)'
            OR LOWER(COALESCE(m.current_score->>'status', '')) ~
                '(completed|complete|finished|result|won|drawn|abandoned|cancelled|no[[:space:]]+result|match[[:space:]]+over)'
        )"""
    elif status == "upcoming":
        condition = "(LOWER(COALESCE(m.status, '')) LIKE '%upcoming%' OR LOWER(COALESCE(m.status, '')) LIKE '%preview%' OR LOWER(COALESCE(m.status, '')) LIKE '%scheduled%') AND COALESCE(m.match_date, NULLIF(m.fixture->>'match_date','')::date) >= CURRENT_DATE"
    elif status in ("complete", "completed", "results"):
        condition = "r.match_id IS NOT NULL"
    else:
        return {"success": False, "message": "status must be upcoming, live, or complete"}, 400

    connection = None
    cursor = None
    try:
        connection = postgres_store._connect()
        cursor = connection.cursor()
        cursor.execute(
            "SELECT m.match_id, m.tournament, m.status, m.match_date, m.format, "
            "m.team_a, m.team_b, m.current_score, m.fixture, m.updated_at, "
            "m.score_collection_started, m.started_at, "
            "r.result, r.final_score, r.confirmed_at "
            "FROM cricket_matches AS m "
            "LEFT JOIN cricket_match_results AS r ON r.match_id = m.match_id "
            "WHERE " + condition + " "
            + ("ORDER BY COALESCE(m.match_date, NULLIF(m.fixture->>'match_date','')::date) ASC NULLS LAST, "
               "NULLIF(m.fixture->>'start_time','') ASC NULLS LAST, m.team_a ASC, m.team_b ASC LIMIT 200"
               if status == "upcoming" else
               "ORDER BY CASE WHEN (LOWER(COALESCE(m.status, '')) ~ '(live|in[[:space:]_]+progress|innings?[[:space:]_]+break|stumps|lunch|tea|drinks|bad[[:space:]]+light|rain[[:space:]]+delay)' OR LOWER(COALESCE(m.current_score->>'status', '')) ~ '(live|in[[:space:]_]+progress|innings?[[:space:]_]+break|stumps|lunch|tea|drinks|bad[[:space:]]+light|rain[[:space:]]+delay)') THEN 0 ELSE 1 END, "
               "NULLIF(m.fixture->>'start_time','') ASC NULLS LAST, m.updated_at DESC LIMIT 200"
               if status == "live" else
               "ORDER BY COALESCE(r.confirmed_at, m.updated_at) DESC LIMIT 200")
        )
        columns = [item[0] for item in cursor.description]
        matches = [dict(zip(columns, row)) for row in cursor.fetchall()]
        return {"success": True, "data": {"matches": matches}}, 200
    except Exception:
        logger.exception("Could not read local matches for dashboard")
        return {"success": False, "message": "Could not read local PostgreSQL matches"}, 500
    finally:
        if cursor is not None:
            cursor.close()
        if connection is not None:
            connection.close()


@app.route("/api/local-matches", methods=["GET"])
def local_matches():
    """Read locally stored fixtures/results without polling Cricbuzz from the UI."""
    payload, status_code = _local_matches_payload(request.args.get("status", "live"))
    return jsonify(payload), status_code


@app.route("/api/local-matches/events", methods=["GET"])
def local_match_events():
    """Stream changed local match-list or scorecard snapshots using SSE."""
    if not postgres_store.database_configured():
        return jsonify({"success": False, "message": "Local PostgreSQL is not configured"}), 503

    status = str(request.args.get("status", "live")).strip().lower()
    raw_match_id = request.args.get("match_id")
    match_id = None
    if raw_match_id:
        try:
            match_id = int(raw_match_id)
            if match_id <= 0:
                raise ValueError("match_id must be positive")
        except (TypeError, ValueError):
            return jsonify({"success": False, "message": "match_id must be a positive integer"}), 400
    elif status not in ("upcoming", "live", "complete", "completed", "results"):
        return jsonify({"success": False, "message": "status must be upcoming, live, or complete"}), 400

    def snapshot():
        if match_id is not None:
            saved = postgres_store.get_match_score(match_id)
            if not saved:
                return {"success": False, "message": "No score snapshot is saved locally yet", "data": {}}
            return {"success": True, "data": saved}
        payload, _ = _local_matches_payload(status)
        return payload

    @stream_with_context
    def generate():
        # EventSource sends Last-Event-ID when reconnecting. Reuse that digest
        # so a reconnect does not download the same large match-list snapshot.
        last_digest = request.headers.get("Last-Event-ID") or None
        last_heartbeat = time.monotonic()
        # Back off reconnect storms on mobile networks; keep the stream alive
        # with comments so proxies do not treat it as idle.
        yield "retry: 10000\n\n"
        while True:
            try:
                payload = snapshot()
                encoded = json.dumps(
                    payload, sort_keys=True, separators=(",", ":"),
                    ensure_ascii=False, default=str,
                )
                digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
                if digest != last_digest:
                    data = json.dumps(
                        payload, separators=(",", ":"), ensure_ascii=False, default=str,
                    ).replace("\n", "")
                    yield "id: " + digest + "\n" + "data: " + data + "\n\n"
                    last_digest = digest
                now = time.monotonic()
                if now - last_heartbeat >= 10:
                    yield ": keep-alive\n\n"
                    last_heartbeat = now
            except GeneratorExit:
                raise
            except Exception:
                logger.exception("Local match SSE snapshot failed")
            time.sleep(3)

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


postgres_store.initialize_database()

# Shared admin settings table stores the optional Website navigation URL only.


@app.route("/api/local-matches/<int:match_id>/scorecard", methods=["GET"])
def local_match_scorecard(match_id):
    """Serve the latest saved scorecard only from local PostgreSQL; never call Cricbuzz."""
    if not postgres_store.database_configured():
        return jsonify({"success": False, "message": "Local PostgreSQL is not configured"}), 503
    try:
        saved = postgres_store.get_match_score(match_id)
        if not saved:
            return jsonify({"success": False, "message": "No score snapshot is saved locally yet"}), 404
        return jsonify({"success": True, "data": saved})
    except Exception:
        logger.exception("Could not read local scorecard match_id=%s", match_id)
        return jsonify({"success": False, "message": "Could not read scorecard from local PostgreSQL"}), 500


@app.route("/api/local-matches/<int:match_id>/get-info", methods=["POST"])
def local_match_get_info(match_id):
    """Fetch fixture facts only after an explicit Get Info action."""
    if not postgres_store.database_configured():
        return jsonify({"success": False, "message": "Local PostgreSQL is not configured"}), 503
    try:
        soup, detail, error = cricket_main.fetch_match_metadata(match_id)
        if soup is None or not isinstance(detail, dict):
            return jsonify({"success": False, "message": error or "Match information unavailable"}), 502
        if detail.get("match_id") is not None and str(detail["match_id"]) != str(match_id):
            return jsonify({"success": False, "message": "Cricbuzz returned a different match ID"}), 409
        fixture = {
            "id": str(match_id), "match_id": str(match_id),
            "title": detail.get("title") or "Match " + str(match_id),
            "teams": (detail.get("teams") or [])[:2],
            "status": detail.get("status") or "Upcoming",
            "match_format": detail.get("match_format"),
            "start_time": detail.get("start_time"),
            "match_date": cricket_main._match_date_iso(detail.get("start_time")),
            "tournament": detail.get("tournament") or detail.get("series"),
            "venue": detail.get("venue"),
        }
        postgres_store.save_fixtures([fixture], enqueue_webhook=False)
        return jsonify({"success": True, "data": fixture})
    except Exception:
        logger.exception("Get Info failed for match_id=%s", match_id)
        return jsonify({"success": False, "message": "Could not fetch or save match information"}), 500


@app.route("/api/local-matches/<int:match_id>/start", methods=["POST"])
def local_match_start(match_id):
    """Start score collection only after an explicit Start action."""
    if not postgres_store.database_configured():
        return jsonify({"success": False, "message": "Local PostgreSQL is not configured"}), 503
    connection = postgres_store._connect()
    try:
        cursor = connection.cursor()
        cursor.execute(
            """
            SELECT m.status, m.current_score,
                   EXISTS (
                       SELECT 1 FROM cricket_match_results AS r
                       WHERE r.match_id = m.match_id
                   ),
                   m.score_collection_started, m.team_a, m.team_b, m.fixture, m.event_sequence
            FROM cricket_matches AS m
            WHERE m.match_id=%s
            FOR UPDATE
            """,
            (str(match_id),),
        )
        saved_match = cursor.fetchone()
        if not saved_match:
            return jsonify({"success": False, "message": "Match is not saved locally. Press Get Info first."}), 404
        saved_status = str(saved_match[0] or "").strip()
        saved_score = saved_match[1] if isinstance(saved_match[1], dict) else {}
        if isinstance(saved_match[1], str):
            try:
                saved_score = json.loads(saved_match[1])
            except (TypeError, ValueError):
                saved_score = {}
        terminal_text = " ".join((
            saved_status,
            str(saved_score.get("status") or ""),
            str(saved_score.get("result") or ""),
        ))
        if saved_match[2] or re.search(
            r"\b(completed|complete|finished|result|won|drawn|abandoned|cancelled|no\s+result|match\s+over)\b",
            terminal_text,
            re.IGNORECASE,
        ):
            return jsonify({"success": False, "message": "Completed matches cannot be started for live polling."}), 409
        already_started = bool(saved_match[3])
        start_payload = None
        if not already_started:
            fixture_data = saved_match[6] or {}
            if isinstance(fixture_data, str):
                try:
                    fixture_data = json.loads(fixture_data)
                except (TypeError, ValueError):
                    fixture_data = {}
            teams = fixture_data.get("teams") or []
            team_a = saved_match[4] or (teams[0] if len(teams) > 0 else None)
            team_b = saved_match[5] or (teams[1] if len(teams) > 1 else None)
            event_id = str(uuid.uuid4())
            event_sequence = int(saved_match[7] or 0) + 1
            start_payload = {
                "match_id": str(match_id), "event_type": "match_started",
                "event_id": event_id, "sequence": event_sequence,
                "team_a": team_a, "team_b": team_b,
            }
            encoded_payload = base64.b64encode(
                json.dumps(start_payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            ).decode("ascii")
            envelope = json.dumps({"payload": encoded_payload}, separators=(",", ":"))
            cursor.execute("""
                INSERT INTO cricket_webhook_outbox(
                    event_id, match_id, sequence, event_type, digest, envelope
                ) VALUES(%s,%s,%s,'match_started',%s,%s)
            """, (event_id, str(match_id), event_sequence,
                  hashlib.sha256(encoded_payload.encode("ascii")).hexdigest(), envelope))
            cursor.execute("""
                UPDATE cricket_matches
                SET score_collection_started=TRUE,
                    started_at=COALESCE(started_at,NOW()),
                    event_sequence=%s, updated_at=NOW()
                WHERE match_id=%s
            """, (event_sequence, str(match_id)))
        connection.commit()
    finally:
        connection.close()
    with _discovery_ids_lock:
        _manual_started_match_ids.add(int(match_id))
    _refresh_selected_live_ids()
    cricket_main.start_live_score_poller()
    _start_manual_scorecard_poller(int(match_id))
    return jsonify({"success": True, "data": {"match_id": str(match_id), "started": True, "already_started": already_started, "score_polling": True, "scorecard_polling": True,
        "message": "Score collection is already active." if already_started else "Score collection started and saved locally."}})


@app.route("/api/local-matches/<int:match_id>/stop", methods=["POST"])
def local_match_stop(match_id):
    """Stop provider polling for a match without deleting its saved score history."""
    if not postgres_store.database_configured():
        return jsonify({"success": False, "message": "Local PostgreSQL is not configured"}), 503
    connection = postgres_store._connect()
    try:
        cursor = connection.cursor()
        cursor.execute(
            "SELECT score_collection_started FROM cricket_matches WHERE match_id=%s FOR UPDATE",
            (str(match_id),),
        )
        row = cursor.fetchone()
        if not row:
            return jsonify({"success": False, "message": "Match is not saved locally."}), 404
        cursor.execute(
            "UPDATE cricket_matches SET score_collection_started=FALSE, updated_at=NOW() WHERE match_id=%s",
            (str(match_id),),
        )
        connection.commit()
    except Exception:
        connection.rollback()
        logger.exception("Could not stop local score collection match_id=%s", match_id)
        return jsonify({"success": False, "message": "Could not stop score collection"}), 500
    finally:
        connection.close()

    with _discovery_ids_lock:
        _manual_started_match_ids.discard(int(match_id))
    with _manual_scorecard_lock:
        _manual_scorecard_pollers.discard(int(match_id))
    _refresh_selected_live_ids()
    logger.info("Manual score collection stopped match_id=%s", match_id)
    return jsonify({
        "success": True,
        "data": {"match_id": str(match_id), "started": False, "stopped": True},
    })


# Explicit Start also runs a slower, full scorecard refresh alongside the
# three-second lightweight live-score poller. Each worker is unique per match.
_manual_scorecard_pollers = set()
_manual_scorecard_lock = Lock()


def _manual_scorecard_poll_loop(match_id):
    while True:
        with _manual_scorecard_lock:
            if match_id not in _manual_scorecard_pollers:
                return
        try:
            soup, score, error = cricket_main.fetch_match_detail(match_id)
            if soup is None or not isinstance(score, dict):
                logger.info("Manual scorecard refresh unavailable match_id=%s error=%s", match_id, error)
            else:
                status = str(score.get("status") or "").casefold()
                if re.search(r"completed|complete|finished|result|abandoned|cancelled|no result|match over", status):
                    with _manual_scorecard_lock:
                        _manual_scorecard_pollers.discard(match_id)
                    return
        except Exception:
            logger.exception("Manual scorecard polling failed match_id=%s", match_id)
        time.sleep(15)


def _start_manual_scorecard_poller(match_id):
    with _manual_scorecard_lock:
        if match_id in _manual_scorecard_pollers:
            return
        _manual_scorecard_pollers.add(match_id)
    Thread(
        target=_manual_scorecard_poll_loop,
        args=(match_id,),
        name="manual-scorecard-" + str(match_id),
        daemon=True,
    ).start()


@app.route("/api/admin/website-link", methods=["GET"])
def admin_get_website_link():
    if not postgres_store.database_configured():
        return jsonify({"success": False, "message": "Local PostgreSQL is not configured"}), 503
    connection = postgres_store._connect()
    try:
        cursor = connection.cursor()
        cursor.execute(
            "SELECT setting_value FROM cricket_admin_settings WHERE setting_key='website_link'"
        )
        row = cursor.fetchone()
        value = row[0] if row else {}
        if isinstance(value, str):
            value = json.loads(value)
        return jsonify({"success": True, "data": {"url": value.get("url", "") if isinstance(value, dict) else ""}})
    finally:
        connection.close()


@app.route("/api/admin/website-link", methods=["POST"])
def admin_save_website_link():
    if not postgres_store.database_configured():
        return jsonify({"success": False, "message": "Local PostgreSQL is not configured"}), 503
    payload = request.get_json(silent=True) or {}
    url = str(payload.get("url") or "").strip()
    if url and not re.match(r"^https?://[^\s]+$", url, re.IGNORECASE):
        return jsonify({"success": False, "message": "Enter a valid http:// or https:// URL"}), 400
    connection = postgres_store._connect()
    try:
        cursor = connection.cursor()
        cursor.execute("""
            INSERT INTO cricket_admin_settings(setting_key, setting_value)
            VALUES('website_link', %s::jsonb)
            ON CONFLICT(setting_key) DO UPDATE
            SET setting_value=EXCLUDED.setting_value, updated_at=NOW()
        """, (json.dumps({"url": url}),))
        connection.commit()
        return jsonify({"success": True, "data": {"url": url}})
    finally:
        connection.close()


_latest_fixtures = {}
_last_pushed_hashes = {}
_pending_webhooks = {}
_abandoned_webhook_hashes = {}
_webhook_queue_lock = Lock()
WEBHOOK_QUEUE_LIMIT = 500
WEBHOOK_RETRY_DELAYS_SECONDS = (5.0, 15.0, 30.0, 60.0)
WEBHOOK_MAX_ATTEMPTS = 5


def _capture_live_fixtures(soup, *args, **kwargs):
    matches = _original_extract_live_matches(soup, *args, **kwargs)
    if postgres_store.database_configured():
        try:
            # Persist eligible cricket fixtures locally regardless of webhook state.
            # Test and softball are included; first-class is filtered by the scraper.
            postgres_store.save_fixtures(
                matches, enqueue_webhook=False
            )
        except Exception:
            logger.exception("Could not persist discovered cricket fixtures")
    if not kwargs.get("schedule_mode", False):
        for fixture in matches:
            match_id = str(fixture.get("id") or fixture.get("match_id") or "")
            if match_id:
                _latest_fixtures[match_id] = fixture
    return matches


_original_extract_live_matches = cricket_main.extract_live_matches
cricket_main.extract_live_matches = _capture_live_fixtures

# Homepage and schedule discovery are complementary providers. A homepage
# refresh with zero matches must not erase LIVE IDs found on the all-series
# schedule page (and vice versa).
_original_set_live_match_ids = cricket_main.set_live_match_ids
_homepage_live_match_ids = set()
_schedule_live_match_ids = set()
_manual_started_match_ids = set()
_discovery_ids_lock = Lock()


def _refresh_selected_live_ids():
    """Only matches explicitly started by a user may enter the score poller."""
    try:
        with _discovery_ids_lock:
            started_ids = sorted({int(x) for x in _manual_started_match_ids})
        _original_set_live_match_ids(started_ids)
        logger.info(
            "Manual Start gate applied: started_matches=%s score_polling_matches=%s",
            len(started_ids), len(started_ids),
        )
    except Exception:
        logger.exception("Could not apply manual Start gate")
        _original_set_live_match_ids([])


# Restore only after the lock, selection set, and refresh helper exist.
# This runs during import, before Gunicorn begins serving requests.
try:
    _restored_started_match_ids = postgres_store.get_started_match_ids()
    with _discovery_ids_lock:
        _manual_started_match_ids.update(_restored_started_match_ids)
    if _restored_started_match_ids:
        _refresh_selected_live_ids()
        cricket_main.start_live_score_poller()
        for _restored_match_id in _restored_started_match_ids:
            _start_manual_scorecard_poller(_restored_match_id)
        logger.info(
            "Restored persistent Start state for %s unfinished matches",
            len(_restored_started_match_ids),
        )
except Exception:
    logger.exception("Could not restore persistent Start selections")


def _set_live_match_ids_with_schedule(match_ids):
    normalized = set()
    for match_id in match_ids or []:
        try:
            normalized.add(int(match_id))
        except (TypeError, ValueError):
            continue
    with _discovery_ids_lock:
        _homepage_live_match_ids.clear()
        _homepage_live_match_ids.update(normalized)
    _refresh_selected_live_ids()


cricket_main.set_live_match_ids = _set_live_match_ids_with_schedule
_original_schedule_snapshot = cricket_main.get_schedule_snapshot
_schedule_persist_lock = Lock()
_last_persisted_schedule_digest = None


def _schedule_fixture_digest(fixtures):
    """Fingerprint only stable fixture fields to avoid repeated PostgreSQL upserts."""
    fields = (
        "id", "match_id", "title", "status", "match_format", "format",
        "match_date", "start_time", "series", "series_name", "tournament",
        "teams",
    )
    rows = []
    for fixture in fixtures:
        if not isinstance(fixture, dict):
            continue
        rows.append({key: fixture.get(key) for key in fields if key in fixture})
    rows.sort(key=lambda row: str(row.get("id") or row.get("match_id") or ""))
    payload = json.dumps(
        rows, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _schedule_snapshot_with_postgres():
    result = _original_schedule_snapshot()
    if not result or len(result) < 2 or not isinstance(result[1], list):
        return result

    # The all-series schedule can be the only source that marks a match LIVE.
    # Publish those IDs directly to the score poller; /upcoming-matches filters
    # them out by design and must not be the discovery hand-off.
    try:
        eligible = [row for row in result[1] if isinstance(row, dict)]
        live_fixtures = [
            row for row in eligible
            if cricket_main._is_live_match_status(row.get("status"))
        ]
        for fixture in eligible:
            match_id = str(fixture.get("id") or fixture.get("match_id") or "")
            if match_id:
                _latest_fixtures[match_id] = fixture
        schedule_ids = set()
        for fixture in live_fixtures:
            try:
                schedule_ids.add(int(fixture.get("id") or fixture.get("match_id")))
            except (TypeError, ValueError):
                continue
        with _discovery_ids_lock:
            _schedule_live_match_ids.clear()
            _schedule_live_match_ids.update(schedule_ids)
        _refresh_selected_live_ids()
        if live_fixtures:
            logger.info(
                "Schedule discovery published %s live match IDs to score poller: %s",
                len(live_fixtures),
                [str(row.get("id") or row.get("match_id")) for row in live_fixtures],
            )
        if postgres_store.database_configured() and eligible:
            global _last_persisted_schedule_digest
            digest = _schedule_fixture_digest(eligible)
            # The schedule snapshot is shared by every upcoming page. Persist it
            # once per actual fixture change, not once per paginated API request.
            with _schedule_persist_lock:
                if digest != _last_persisted_schedule_digest:
                    postgres_store.save_fixtures(
                        eligible, enqueue_webhook=False
                    )
                    _last_persisted_schedule_digest = digest
    except Exception:
        logger.exception("Could not process discovered cricket schedule fixtures")
    return result

cricket_main.get_schedule_snapshot = _schedule_snapshot_with_postgres
_original_fetch_match_detail = cricket_main.fetch_match_detail


def _fetch_with_cricbuzz_recovery(match_id, *args, **kwargs):
    on_score = kwargs.pop("_on_score", None)
    lightweight = bool(kwargs.get("lightweight", False))
    soup, score, error = _original_fetch_match_detail(
        match_id, *args, on_score=on_score, **kwargs
    )
    # The hot live poll deliberately avoids commentary and HTML recovery.
    # Detailed recovery remains available to explicit scorecard reads.
    if lightweight:
        return soup, score, error
    # Do not run expensive live-data recovery for previews or results.
    fixture = _latest_fixtures.get(str(match_id)) or {}
    if not is_confirmed_live_match(score or {}, fixture):
        return soup, score, error

    recovered = recover_match_data(match_id, score or {})
    if recovered and soup is None:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup("<html></html>", "lxml")
    return soup, recovered or score, error


def _has_live_score_evidence(score):
    """Reject live-status-only snapshots with no actual innings score."""
    def has_pair(value):
        if not isinstance(value, dict):
            return False
        runs = value.get("runs", value.get("total_runs"))
        wickets = value.get("wickets", value.get("total_wickets"))
        try:
            return int(runs) >= 0 and int(wickets) >= 0
        except (TypeError, ValueError):
            return False

    if has_pair(score):
        return True
    current = score.get("current_score")
    if has_pair(current):
        return True
    score_pattern = re.compile(r"\b\d{1,4}\s*[/\-]\s*\d{1,2}\b")
    if isinstance(current, str) and score_pattern.search(current):
        return True
    if isinstance(current, dict):
        for field in ("score", "text", "display", "score_text"):
            value = current.get(field)
            if isinstance(value, str) and score_pattern.search(value):
                return True
    for field in ("score_text", "score", "display_score"):
        value = score.get(field)
        if isinstance(value, str) and score_pattern.search(value):
            return True
    innings = score.get("innings_scores") or score.get("innings") or []
    return isinstance(innings, list) and any(has_pair(item) for item in innings)


def _score_metrics_payload(match_id, score):
    """Build the only live-score fields sent to BigDaddy."""
    current = score.get("current_score")
    if isinstance(current, dict):
        score_text = current.get("text") or current.get("score")
        current_runs = current.get("runs", score.get("runs"))
        current_wickets = current.get("wickets", score.get("wickets", score.get("total_wickets")))
        current_overs = current.get("overs", score.get("overs_completed", score.get("overs")))
    else:
        score_text = current
        current_runs = score.get("runs")
        current_wickets = score.get("wickets", score.get("total_wickets"))
        current_overs = score.get("overs_completed", score.get("overs"))
    score_text = score_text or score.get("score_text")
    if not score_text and current_runs is not None:
        score_text = str(current_runs) + "/" + str(current_wickets if current_wickets is not None else "-")
        if current_overs not in (None, ""):
            score_text += " (" + str(current_overs) + " ov)"
    run_rate = score.get("run_rate", score.get("current_run_rate", score.get("rr")))
    wicket_rate = score.get("wicket_rate", score.get("wickets_per_over"))
    if wicket_rate is None and current_wickets is not None and current_overs not in (None, ""):
        try:
            overs_text = str(current_overs)
            if "." in overs_text:
                whole, balls_part = overs_text.split(".", 1)
                legal_balls = int(whole) * 6 + int(balls_part[:1])
            else:
                legal_balls = int(float(overs_text) * 6)
            if legal_balls > 0:
                wicket_rate = round(float(current_wickets) / (legal_balls / 6), 3)
        except (TypeError, ValueError, ZeroDivisionError):
            wicket_rate = None
    batting = score.get("batting") or []
    strike_rate = score.get("strike_rate", score.get("current_strike_rate"))
    if strike_rate is None and batting and isinstance(batting[0], dict):
        striker = batting[0]
        strike_rate = striker.get("sr")
        if strike_rate is None and striker.get("balls") not in (None, 0):
            strike_rate = round(float(striker.get("runs") or 0) * 100 / float(striker["balls"]), 2)
    return {
        "match_id": str(match_id), "event_type": "live_score", "score": score_text,
        "run_rate": run_rate, "wicket_rate": wicket_rate, "strike_rate": strike_rate,
        "win_probability": score.get("win_probability", score.get("winProbability", score.get("team_win_probability"))),
    }

def _live_score_digest(match_id, score):
    """Fingerprint only published metrics, so unchanged updates send nothing."""
    payload = _score_metrics_payload(match_id, score)
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


def _webhook_envelope(match_id, fixture, score, webhook_secret, event_type="live_score"):
    payload = _score_metrics_payload(match_id, score)
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    encoded_payload = base64.b64encode(body).decode("ascii")
    envelope = json.dumps({"payload": encoded_payload}, separators=(",", ":"))
    digest = _live_score_digest(match_id, score)
    timestamp = str(int(time.time()))
    signed = (timestamp + "." + encoded_payload).encode("ascii")
    signature = hmac.new(webhook_secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    headers = {"Content-Type": "application/json", "Content-Encoding": "gzip",
               "X-Cricket-Timestamp": timestamp, "X-Cricket-Signature": "sha256=" + signature}
    return body, envelope, headers, digest


def _enqueue_webhook(match_id, envelope, headers, digest, event_type="live_score", requires_live_digest=None, now=None):
    now = time.time() if now is None else now
    key = str(match_id) + ":" + event_type
    with _webhook_queue_lock:
        abandoned_digest = _abandoned_webhook_hashes.get(key)
        if abandoned_digest == digest:
            return False
        if abandoned_digest is not None and abandoned_digest != digest:
            _abandoned_webhook_hashes.pop(key, None)
        if key not in _pending_webhooks and len(_pending_webhooks) >= WEBHOOK_QUEUE_LIMIT:
            scorecard_keys = [k for k, value in _pending_webhooks.items() if value.get("event_type") == "scorecard"]
            if event_type == "scorecard" and not scorecard_keys:
                logger.error("Webhook queue full; dropping low-priority scorecard match_id=%s", match_id)
                return False
            if scorecard_keys:
                oldest = min(scorecard_keys, key=lambda k: _pending_webhooks[k]["created_at"])
                _pending_webhooks.pop(oldest, None)
            else:
                logger.error("Webhook queue full; cannot enqueue live score match_id=%s", match_id)
                return False
        current = _pending_webhooks.get(key)
        attempts = current["attempts"] if current and current.get("digest") == digest else 0
        _pending_webhooks[key] = {
            "match_id": str(match_id), "event_type": event_type,
            "priority": 0 if event_type == "live_score" else 1,
            "requires_live_digest": requires_live_digest,
            "envelope": envelope,
            "headers": headers,
            "digest": digest,
            "attempts": attempts,
            "created_at": current["created_at"] if current else now,
            "next_attempt_at": now,
        }
    return True


def _deliver_pending_webhook(match_id, webhook_url, event_type="live_score", now=None):
    now = time.time() if now is None else now
    key = str(match_id) + ":" + event_type
    with _webhook_queue_lock:
        item = _pending_webhooks.get(key)
        if not item or item["next_attempt_at"] > now:
            return False
        snapshot = dict(item)

    try:
        response = requests.post(
            webhook_url,
            data=gzip.compress(snapshot["envelope"].encode("utf-8")),
            headers=snapshot["headers"],
            timeout=2.5,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        with _webhook_queue_lock:
            current = _pending_webhooks.get(key)
            if current and current["digest"] == snapshot["digest"]:
                attempts = current["attempts"] + 1
                if attempts >= WEBHOOK_MAX_ATTEMPTS:
                    _pending_webhooks.pop(key, None)
                    # Prevent the next provider poll from restarting retries for this payload.
                    # A changed digest is allowed through _enqueue_webhook.
                    _abandoned_webhook_hashes[key] = snapshot["digest"]
                    logger.error(
                        "BigDaddy score webhook abandoned after %s attempts match_id=%s",
                        attempts, key,
                    )
                else:
                    current["attempts"] = attempts
                    current["next_attempt_at"] = now + WEBHOOK_RETRY_DELAYS_SECONDS[attempts - 1]
        logger.warning("BigDaddy score webhook retry scheduled match_id=%s error=%s", key, exc)
        return False

    with _webhook_queue_lock:
        current = _pending_webhooks.get(key)
        if current and current["digest"] == snapshot["digest"]:
            _pending_webhooks.pop(key, None)
            _last_pushed_hashes[key] = snapshot["digest"]
    logger.info("BigDaddy %s webhook delivered match_id=%s", event_type, match_id)
    return True


def _deliver_pending_match_started_events_once():
    """Retry durable Start notifications until BigDaddy acknowledges them."""
    if not _direct_score_push_configured():
        return 0
    url = os.environ.get("BIGDADDY_SCORE_PUSH_URL", "").strip()
    secret = os.environ.get("BIGDADDY_SCORE_PUSH_SECRET", "").strip()
    events = postgres_store.claim_due_match_started_events(limit=3)
    delivered = 0
    for event in events:
        attempt = int(event["attempts"]) + 1
        try:
            encoded = json.loads(event["envelope"])["payload"]
            timestamp = str(int(time.time()))
            signature = hmac.new(
                secret.encode("utf-8"), (timestamp + "." + encoded).encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
            response = requests.post(
                url,
                data=gzip.compress(event["envelope"].encode("utf-8")),
                headers={
                    "Content-Type": "application/json", "Content-Encoding": "gzip",
                    "X-Cricket-Timestamp": timestamp,
                    "X-Cricket-Signature": "sha256=" + signature,
                    "X-Request-ID": str(event["event_id"]),
                    "X-Cricket-Event-ID": str(event["event_id"]),
                    "X-Cricket-Sequence": str(event["sequence"]),
                },
                timeout=8,
            )
            response.raise_for_status()
            postgres_store.mark_event_delivered(event["event_id"], attempt, response.status_code)
            delivered += 1
            logger.info("BigDaddy match_started outbox delivered match_id=%s", event["match_id"])
        except Exception as exc:
            delay = min(5 * (2 ** min(attempt - 1, 8)), 900)
            postgres_store.mark_event_retry(
                event["event_id"], attempt, exc, delay,
                getattr(getattr(exc, "response", None), "status_code", None),
            )
            logger.warning(
                "BigDaddy match_started retry scheduled match_id=%s attempt=%s error=%s",
                event["match_id"], attempt, exc,
            )
    return delivered


def _direct_start_outbox_loop():
    """Drain only durable Start events; do not consume other webhook event types."""
    logger.info("BigDaddy durable Start-event retry worker started")
    while True:
        try:
            _deliver_pending_match_started_events_once()
        except Exception:
            logger.exception("Durable Start-event delivery cycle failed")
        time.sleep(1.0)


def _deliver_due_webhooks_once(webhook_url, now=None, max_workers=3):
    """Deliver due events from PostgreSQL, recovering automatically after restarts."""
    if postgres_store.database_configured():
        events = postgres_store.claim_due_events(limit=max_workers)
        delivered = 0
        secret = os.environ.get("BIGDADDY_WEBHOOK_SECRET", "").strip()
        for event in events:
            attempt = int(event["attempts"]) + 1
            try:
                envelope = event["envelope"]
                encoded = json.loads(envelope)["payload"]
                timestamp = str(int(time.time()))
                signed = (timestamp + "." + encoded).encode("ascii")
                signature = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
                response = requests.post(
                    webhook_url, data=gzip.compress(envelope.encode("utf-8")),
                    headers={"Content-Type":"application/json", "Content-Encoding":"gzip",
                             "X-Cricket-Timestamp":timestamp,
                             "X-Cricket-Signature":"sha256="+signature,
                             "X-Request-ID":str(event["event_id"]),
                             "X-Cricket-Event-ID":str(event["event_id"]),
                             "X-Cricket-Sequence":str(event["sequence"])},
                    timeout=8,
                )
                response.raise_for_status()
                postgres_store.mark_event_delivered(event["event_id"], attempt, response.status_code)
                delivered += 1
            except Exception as exc:
                delay = min(5 * (2 ** min(attempt - 1, 8)), 900)
                try:
                    postgres_store.mark_event_retry(event["event_id"], attempt, exc, delay,
                        getattr(getattr(exc, "response", None), "status_code", None))
                except Exception:
                    logger.exception("Could not persist webhook retry event_id=%s", event["event_id"])
                logger.warning("Webhook retry scheduled event_id=%s attempt=%s error=%s",
                               event["event_id"], attempt, exc)
        return delivered

    now = time.time() if now is None else now
    with _webhook_queue_lock:
        due_live = sorted(
            (qkey for qkey, item in _pending_webhooks.items()
             if item.get("event_type") == "live_score" and item["next_attempt_at"] <= now),
            key=lambda qkey: _pending_webhooks[qkey]["next_attempt_at"],
        )
        due_scorecards = sorted(
            (qkey for qkey, item in _pending_webhooks.items()
             if item.get("event_type") == "scorecard"
             and item["next_attempt_at"] <= now
             and _last_pushed_hashes.get(str(item.get("match_id")) + ":live_score")
                 == item.get("requires_live_digest")),
            key=lambda qkey: _pending_webhooks[qkey]["next_attempt_at"],
        )
        # Drain all currently-due live scores before starting any scorecard.
        due_ids = (due_live or due_scorecards)[:max(1, max_workers)]
    if not due_ids:
        return 0

    delivered = 0
    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(due_ids)))) as executor:
        futures = [
            executor.submit(_deliver_pending_webhook, _pending_webhooks[qkey]["match_id"], webhook_url, event_type=_pending_webhooks[qkey]["event_type"], now=now)
            for qkey in due_ids
        ]
        for future in futures:
            try:
                if future.result():
                    delivered += 1
            except Exception:
                logger.exception("Unexpected score webhook delivery worker error")
    return delivered


def _webhook_delivery_enabled():
    """Require an explicit opt-in before any durable outbox event can be sent."""
    return os.environ.get("BIGDADDY_WEBHOOK_ENABLED", "0").strip().lower() in {
        "1", "true", "yes", "on"
    }


def _webhook_sender_configured():
    """Require explicit enablement, HTTPS, and signing credentials."""
    webhook_url = os.environ.get("BIGDADDY_WEBHOOK_URL", "").strip().lower()
    return bool(
        _webhook_delivery_enabled()
        and webhook_url.startswith("https://")
        and os.environ.get("BIGDADDY_WEBHOOK_SECRET", "").strip()
    )


def _webhook_delivery_loop():
    """Drain signed live score + full scorecard updates without blocking polling."""
    webhook_url = os.environ.get("BIGDADDY_WEBHOOK_URL", "").strip()
    if not _webhook_delivery_enabled():
        logger.warning("Score webhook delivery loop disabled: BIGDADDY_WEBHOOK_ENABLED is not enabled")
        return
    if not webhook_url.lower().startswith("https://"):
        logger.warning("Score webhook delivery loop disabled: BIGDADDY_WEBHOOK_URL must use HTTPS")
        return
    if not os.environ.get("BIGDADDY_WEBHOOK_SECRET", "").strip():
        logger.warning("Score webhook delivery loop disabled: BIGDADDY_WEBHOOK_SECRET missing")
        return
    logger.info("Priority score webhook delivery loop started max_concurrent=3")
    while True:
        _deliver_due_webhooks_once(webhook_url, max_workers=3)
        time.sleep(0.25)


def _direct_score_push_configured():
    url = os.environ.get("BIGDADDY_SCORE_PUSH_URL", "").strip()
    secret = os.environ.get("BIGDADDY_SCORE_PUSH_SECRET", "").strip()
    return url.lower().startswith("https://") and bool(secret)


def _send_direct_score_payload(payload):
    """Send compact gzip-compressed HTTPS JSON directly to the BigDaddy backend."""
    if not _direct_score_push_configured():
        return False
    url = os.environ.get("BIGDADDY_SCORE_PUSH_URL", "").strip()
    secret = os.environ.get("BIGDADDY_SCORE_PUSH_SECRET", "").strip()
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    timestamp = str(int(time.time()))
    signature = hmac.new(secret.encode("utf-8"), timestamp.encode("ascii") + b"." + body, hashlib.sha256).hexdigest()
    headers = {"Content-Type": "application/json", "Content-Encoding": "gzip",
               "X-Cricket-Timestamp": timestamp, "X-Cricket-Signature": "sha256=" + signature}
    try:
        response = requests.post(url, data=gzip.compress(body), headers=headers, timeout=3)
        response.raise_for_status()
        logger.info("BigDaddy direct POST delivered event_type=%s match_id=%s compressed_bytes=%s",
                    payload.get("event_type"), payload.get("match_id"), len(gzip.compress(body)))
        return True
    except requests.RequestException as exc:
        logger.warning("BigDaddy direct POST failed match_id=%s error=%s", payload.get("match_id"), exc)
        return False


def _queue_live_score_payload(match_id, score):
    """Persist the full local snapshot; POST only when compact metrics change."""
    if not isinstance(score, dict) or not _has_live_score_evidence(score):
        return False
    fixture = _latest_fixtures.get(str(match_id)) or {"id": str(match_id), "title": score.get("title"), "teams": score.get("teams") or [], "status": score.get("status"), "match_format": score.get("match_format"), "start_time": score.get("start_time")}
    terminal_status = str(score.get("status") or "").strip().casefold()
    terminal_text = " ".join((terminal_status, str(score.get("result") or ""), str(score.get("match_result") or ""))).casefold()
    is_final = bool(re.search(r"\b(won|drawn|abandoned|no\s+result|match\s+over|completed|result)\b", terminal_text))
    if is_final and terminal_status not in ("completed", "finished", "result", "abandoned", "cancelled", "no_result"):
        score = dict(score)
        score["status"] = "COMPLETED"
    if not is_confirmed_live_match(score, fixture) and not is_final:
        return False
    metrics = _score_metrics_payload(match_id, score)
    direct_digest = hashlib.sha256(json.dumps(metrics, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
    direct_enabled = _direct_score_push_configured()
    if postgres_store.database_configured():
        full_digest = hashlib.sha256(json.dumps(score, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
        result = postgres_store.persist_score_and_enqueue(
            match_id, fixture, score, full_digest, enqueue_webhook=False, webhook_digest=(direct_digest if direct_enabled else full_digest)
        )
        if direct_enabled and result.get("push_changed"):
            payload = dict(metrics)
            payload["event_type"] = "live_score"
            if _send_direct_score_payload(payload):
                postgres_store.mark_direct_score_pushed(match_id, direct_digest)
        logger.info("PostgreSQL score persisted match_id=%s changed=%s direct_push_changed=%s sequence=%s",
                    match_id, result["persisted"], result.get("push_changed"), result["sequence"])
        return bool(result["persisted"] or result.get("push_changed"))
    if not direct_enabled:
        return False
    key = str(match_id) + ":direct_score"
    with _webhook_queue_lock:
        if _last_pushed_hashes.get(key) == direct_digest:
            return False
    payload = dict(metrics)
    payload["event_type"] = "live_score"
    delivered = _send_direct_score_payload(payload)
    if delivered:
        with _webhook_queue_lock:
            _last_pushed_hashes[key] = direct_digest
    return delivered


def _push_score_when_changed(match_id, *args, **kwargs):
    # Publish the first usable scorecard JSON immediately, before the separate
    # commentary feed and any HTML/field-recovery requests are attempted.
    def publish_early(score):
        _queue_live_score_payload(match_id, score)

    result = _fetch_with_cricbuzz_recovery(
        match_id, *args, _on_score=publish_early, **kwargs
    )
    soup, score, error = result
    if soup is not None and isinstance(score, dict):
        # This second snapshot supersedes the early one when commentary or
        # recovery supplied additional scorecard fields.
        _queue_live_score_payload(match_id, score)
    return result


# Only the dedicated worker may send provider webhooks. The web service
# still performs Cricbuzz recovery for on-demand API reads, but must not
# create a second webhook stream when CRICKET_BACKGROUND_WORKER=0.
# GitHub test runners must not spawn daemon pollers while the interpreter exits.
# Production keeps the legacy default; Termux explicitly enables the worker in run.sh.
_worker_default = "0" if os.environ.get("GITHUB_ACTIONS", "").lower() == "true" else "1"
BACKGROUND_WORKER_ENABLED = os.environ.get("CRICKET_BACKGROUND_WORKER", _worker_default).strip().lower() in {
    "1", "true", "yes", "on"
}
cricket_main.fetch_match_detail = (
    _push_score_when_changed if BACKGROUND_WORKER_ENABLED
    else _fetch_with_cricbuzz_recovery
)

# Do not start score polling at process startup. The /start route is the
# only entry point that starts the live-score poller after explicit user action.
logger.info("Live-score poller is gated: waiting for an explicit match Start action")


def _recover_final_results_loop():
    """Recheck stale local in-progress matches even after they disappear from live discovery."""
    while True:
        try:
            if postgres_store.database_configured():
                candidates = postgres_store.get_matches_needing_final_check(limit=3)
                for item in candidates:
                    match_id = str(item.get("match_id") or "").strip()
                    if not match_id:
                        continue
                    try:
                        # The normal recovery wrapper persists verified live/final snapshots
                        # and queues them idempotently through the PostgreSQL outbox.
                        soup, score, error = cricket_main.fetch_match_detail(int(match_id))
                        if soup is None or not isinstance(score, dict):
                            logger.info(
                                "Final-result recovery had no usable provider response match_id=%s error=%s",
                                match_id, error,
                            )
                    except Exception:
                        logger.exception("Final-result recovery failed match_id=%s", match_id)
        except Exception:
            logger.exception("Could not enumerate stale matches for final-result recovery")
        time.sleep(60)


def _discover_live_matches_loop():
    """Discover live and scheduled fixtures; persist every eligible fixture locally."""
    last_upcoming_refresh = 0.0
    while True:
        try:
            with app.test_client() as client:
                response = client.get("/live-matches")
                if response.status_code >= 500:
                    logger.warning("Live-match discovery returned HTTP %s", response.status_code)
                if time.time() - last_upcoming_refresh >= 3600:
                    upcoming = client.get("/upcoming-matches?page=1&per_page=50")
                    if upcoming.status_code < 500:
                        # One request loads the shared all-series snapshot.
                        # The WSGI snapshot hook persists the complete fixture set
                        # locally; fetching every API page here only revalidated
                        # and re-upserted that same full schedule repeatedly.
                        last_upcoming_refresh = time.time()
        except Exception:
            logger.exception("Cricket fixture discovery failed")
        with cricket_main._live_match_ids_lock:
            has_live_matches = bool(cricket_main._live_match_ids)
        time.sleep(15 if has_live_matches else 600)


# Discovery and score polling run only in the dedicated background process
# once Render's Background Worker is configured. The default preserves the
# existing single-service deployment until the web service is explicitly opted out.
if BACKGROUND_WORKER_ENABLED:
    from threading import Thread
    Thread(target=_discover_live_matches_loop, name="live-match-discovery", daemon=True).start()
    # Final-result recovery fetches scores without a user Start action; disabled.
    logger.info("Fixture discovery enabled; score polling waits for explicit Start")

if _direct_score_push_configured():
    logger.info("BigDaddy direct HTTPS POST enabled")
    Thread(
        target=_direct_start_outbox_loop,
        name="bigdaddy-start-outbox",
        daemon=True,
    ).start()
else:
    logger.info("BigDaddy direct HTTPS POST disabled; configure BIGDADDY_SCORE_PUSH_URL and BIGDADDY_SCORE_PUSH_SECRET")


if __name__ == "__main__":
    app.run()
