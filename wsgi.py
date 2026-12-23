import base64
import hashlib
import hmac
import json
import logging
import os
import time
from threading import Lock

import requests

from app import main as cricket_main
from app.data_recovery import recover_match_data
from app.live_status import is_confirmed_live_match

logger = logging.getLogger(__name__)
app = cricket_main.create_app()

_latest_fixtures = {}
_last_pushed_hashes = {}
_pending_webhooks = {}
_webhook_queue_lock = Lock()
WEBHOOK_QUEUE_LIMIT = 500
WEBHOOK_RETRY_BASE_SECONDS = 2.0
WEBHOOK_RETRY_MAX_SECONDS = 60.0


def _capture_live_fixtures(soup, *args, **kwargs):
    matches = _original_extract_live_matches(soup, *args, **kwargs)
    if not kwargs.get("schedule_mode", False):
        for fixture in matches:
            match_id = str(fixture.get("id") or fixture.get("match_id") or "")
            if match_id:
                _latest_fixtures[match_id] = fixture
    return matches


_original_extract_live_matches = cricket_main.extract_live_matches
cricket_main.extract_live_matches = _capture_live_fixtures
_original_fetch_match_detail = cricket_main.fetch_match_detail


def _fetch_with_cricbuzz_recovery(match_id, *args, **kwargs):
    soup, score, error = _original_fetch_match_detail(match_id, *args, **kwargs)
    # Match-centre detail is also fetched while reconciling scheduled Test
    # fixtures. Do not run expensive live-data recovery for previews or results.
    fixture = _latest_fixtures.get(str(match_id)) or {}
    if not is_confirmed_live_match(score or {}, fixture):
        return soup, score, error

    recovered = recover_match_data(match_id, score or {})
    if recovered and soup is None:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup("<html></html>", "lxml")
    return soup, recovered or score, error


def _webhook_envelope(match_id, fixture, score, webhook_secret, event_type="live_score"):
    payload = {"match_id": str(match_id), "event_type": event_type, "fixture": fixture, "score": score}
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    encoded_payload = base64.b64encode(body).decode("ascii")
    envelope = json.dumps({"payload": encoded_payload}, separators=(",", ":"))
    if event_type == "scorecard":
        # A new ball changes the live score, not necessarily the scorecard.
        # Deduplicate scorecard delivery against its own detailed fields so
        # the lower-priority event is sent only when those details change.
        scorecard_state = {
            field: score.get(field) for field in (
                "batting", "bowling", "innings", "innings_scores", "extras",
                "extras_detail", "fall_of_wickets", "scorecard",
                "scorecard_details", "scorecard_available", "scorecard_status",
            )
        }
        digest_source = json.dumps(scorecard_state, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    else:
        digest_source = body
    digest = hashlib.sha256(digest_source).hexdigest()
    timestamp = str(int(time.time()))
    signed = (timestamp + "." + encoded_payload).encode("ascii")
    signature = hmac.new(webhook_secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    headers = {
        "Content-Type": "application/json",
        "X-Cricket-Timestamp": timestamp,
        "X-Cricket-Signature": "sha256=" + signature,
    }
    return body, envelope, headers, digest


def _enqueue_webhook(match_id, envelope, headers, digest, event_type="live_score", now=None):
    now = time.time() if now is None else now
    key = str(match_id) + ":" + event_type
    with _webhook_queue_lock:
        if key not in _pending_webhooks and len(_pending_webhooks) >= WEBHOOK_QUEUE_LIMIT:
            # Evict scorecard retries before live-score retries. If the queue
            # contains only live scores, evict the oldest live item as a last resort.
            scorecard_keys = [item for item, value in _pending_webhooks.items()
                              if value.get("priority", 0) > 0]
            candidates = scorecard_keys or list(_pending_webhooks)
            oldest = min(candidates, key=lambda item: _pending_webhooks[item]["created_at"])
            logger.error("Webhook retry queue full; evicting pending event=%s", oldest)
            _pending_webhooks.pop(oldest, None)
        current = _pending_webhooks.get(key)
        attempts = current["attempts"] if current else 0
        _pending_webhooks[key] = {
            "match_id": str(match_id),
            "event_type": event_type,
            "priority": 0 if event_type == "live_score" else 1,
            "envelope": envelope,
            "headers": headers,
            "digest": digest,
            "attempts": attempts,
            "created_at": current["created_at"] if current else now,
            "next_attempt_at": now,
        }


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
            data=snapshot["envelope"].encode("utf-8"),
            headers=snapshot["headers"],
            timeout=2.5,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        with _webhook_queue_lock:
            current = _pending_webhooks.get(key)
            if current and current["digest"] == snapshot["digest"]:
                attempts = current["attempts"] + 1
                delay = min(WEBHOOK_RETRY_BASE_SECONDS * (2 ** min(attempts - 1, 10)),
                            WEBHOOK_RETRY_MAX_SECONDS)
                current["attempts"] = attempts
                current["next_attempt_at"] = now + delay
        logger.warning("BigDaddy score webhook retry scheduled match_id=%s error=%s", key, exc)
        return False

    with _webhook_queue_lock:
        current = _pending_webhooks.get(key)
        if current and current["digest"] == snapshot["digest"]:
            _pending_webhooks.pop(key, None)
            _last_pushed_hashes[key] = snapshot["digest"]
    logger.info("BigDaddy %s webhook delivered match_id=%s", event_type, match_id)
    return True


def _push_score_when_changed(match_id, *args, **kwargs):
    result = _fetch_with_cricbuzz_recovery(match_id, *args, **kwargs)
    soup, score, error = result
    if soup is None or not isinstance(score, dict):
        return result

    # Only publish active live scores. Upcoming fixtures and completed
    # scorecards must never be sent through the live-score webhook.
    fixture = _latest_fixtures.get(str(match_id)) or {}
    if not is_confirmed_live_match(score, fixture):
        return result

    webhook_url = os.environ.get("BIGDADDY_WEBHOOK_URL", "").strip()
    webhook_secret = os.environ.get("BIGDADDY_WEBHOOK_SECRET", "").strip()
    if not webhook_url or not webhook_secret:
        return result

    key = str(match_id)
    fixture = _latest_fixtures.get(key) or {
        "id": key,
        "title": score.get("title"),
        "teams": score.get("teams") or [],
        "status": score.get("status"),
        "match_format": score.get("match_format"),
        "start_time": score.get("start_time"),
    }
    # Deliver a compact live-score event before the detailed scorecard event.
    # BigDaddy merges scorecard details from its previous snapshot, so the
    # first event can omit the heavier batting/bowling/innings tables.
    live_score = dict(score)
    for field in ("batting", "bowling", "innings", "innings_scores", "extras",
                  "extras_detail", "fall_of_wickets", "scorecard", "scorecard_details"):
        live_score.pop(field, None)
    events = [("live_score", live_score)]
    has_scorecard_data = bool(
        score.get("scorecard_available")
        or score.get("batting")
        or score.get("bowling")
        or score.get("innings")
        or score.get("innings_scores")
    )
    if has_scorecard_data:
        events.append(("scorecard", score))
    for event_type, event_score in events:
        _, envelope, headers, digest = _webhook_envelope(
            match_id, fixture, event_score, webhook_secret, event_type=event_type
        )
        queue_key = key + ":" + event_type
        with _webhook_queue_lock:
            pending = _pending_webhooks.get(queue_key)
            already_delivered = _last_pushed_hashes.get(queue_key) == digest
        if already_delivered:
            continue
        if pending and pending.get("digest") == digest:
            delivered = _deliver_pending_webhook(key, webhook_url, event_type=event_type)
        else:
            _enqueue_webhook(key, envelope, headers, digest, event_type=event_type)
            delivered = _deliver_pending_webhook(key, webhook_url, event_type=event_type)
        # Do not send scorecard until the latest live score has been accepted.
        if event_type == "live_score" and not delivered:
            return result
    return result


cricket_main.fetch_match_detail = _push_score_when_changed
cricket_main.start_live_score_poller()


def _discover_live_matches_loop():
    """Keep the provider poller's match list fresh without backend GET polling."""
    while True:
        try:
            with app.test_client() as client:
                response = client.get("/live-matches")
                if response.status_code >= 500:
                    logger.warning("Live-match discovery returned HTTP %s", response.status_code)
        except Exception:
            logger.exception("Live-match discovery failed")
        time.sleep(15)


# Discovery must run independently of incoming player/backend requests. The
# score poller has no work until this loop publishes the current live Match IDs.
from threading import Thread
Thread(target=_discover_live_matches_loop, name="live-match-discovery", daemon=True).start()

if os.environ.get("BIGDADDY_WEBHOOK_URL", "").strip() and os.environ.get("BIGDADDY_WEBHOOK_SECRET", "").strip():
    logger.info("BigDaddy webhook mode enabled; signed score push is active")
else:
    logger.warning("BigDaddy webhook mode disabled: BIGDADDY_WEBHOOK_URL/SECRET not configured; provider polling remains active")


if __name__ == "__main__":
    app.run()
