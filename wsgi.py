import base64
import hashlib
import hmac
import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Lock, Thread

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
    on_score = kwargs.pop("_on_score", None)
    soup, score, error = _original_fetch_match_detail(
        match_id, *args, on_score=on_score, **kwargs
    )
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


def _webhook_envelope(match_id, fixture, score, webhook_secret):
    payload = {"match_id": str(match_id), "fixture": fixture, "score": score}
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    encoded_payload = base64.b64encode(body).decode("ascii")
    envelope = json.dumps({"payload": encoded_payload}, separators=(",", ":"))
    digest = hashlib.sha256(body).hexdigest()
    timestamp = str(int(time.time()))
    signed = (timestamp + "." + encoded_payload).encode("ascii")
    signature = hmac.new(webhook_secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    headers = {
        "Content-Type": "application/json",
        "X-Cricket-Timestamp": timestamp,
        "X-Cricket-Signature": "sha256=" + signature,
    }
    return body, envelope, headers, digest


def _enqueue_webhook(match_id, envelope, headers, digest, now=None):
    now = time.time() if now is None else now
    key = str(match_id)
    with _webhook_queue_lock:
        if key not in _pending_webhooks and len(_pending_webhooks) >= WEBHOOK_QUEUE_LIMIT:
            logger.error(
                "Webhook retry queue full; preserving existing pending updates and rejecting match_id=%s",
                key,
            )
            return False
        current = _pending_webhooks.get(key)
        attempts = current["attempts"] if current else 0
        _pending_webhooks[key] = {
            "envelope": envelope,
            "headers": headers,
            "digest": digest,
            "attempts": attempts,
            "created_at": current["created_at"] if current else now,
            "next_attempt_at": now,
        }
    return True


def _deliver_pending_webhook(match_id, webhook_url, now=None):
    now = time.time() if now is None else now
    key = str(match_id)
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
    logger.info("BigDaddy score webhook delivered match_id=%s", key)
    return True


def _deliver_due_webhooks_once(webhook_url, now=None, max_workers=3):
    """Deliver due score updates independently from Cricbuzz polling.

    Provider fetch/scorecard parsing must never wait for a slow backend webhook.
    Bound concurrent deliveries so retries cannot exhaust the worker.
    """
    now = time.time() if now is None else now
    with _webhook_queue_lock:
        due_ids = sorted(
            (
                match_id for match_id, item in _pending_webhooks.items()
                if item["next_attempt_at"] <= now
            ),
            key=lambda match_id: _pending_webhooks[match_id]["next_attempt_at"],
        )[:max(1, max_workers)]
    if not due_ids:
        return 0

    delivered = 0
    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(due_ids)))) as executor:
        futures = [
            executor.submit(_deliver_pending_webhook, match_id, webhook_url, now)
            for match_id in due_ids
        ]
        for future in futures:
            try:
                if future.result():
                    delivered += 1
            except Exception:
                logger.exception("Unexpected score webhook delivery worker error")
    return delivered


def _webhook_delivery_loop():
    """Drain signed live score + full scorecard updates without blocking polling."""
    webhook_url = os.environ.get("BIGDADDY_WEBHOOK_URL", "").strip()
    if not webhook_url:
        logger.warning("Score webhook delivery loop disabled: BIGDADDY_WEBHOOK_URL missing")
        return
    logger.info("Priority score webhook delivery loop started max_concurrent=3")
    while True:
        _deliver_due_webhooks_once(webhook_url, max_workers=3)
        time.sleep(0.25)


def _queue_live_score_payload(match_id, score):
    """Coalesce the newest live score/scorecard snapshot for one match."""
    if not isinstance(score, dict):
        return False
    fixture = _latest_fixtures.get(str(match_id)) or {
        "id": str(match_id),
        "title": score.get("title"),
        "teams": score.get("teams") or [],
        "status": score.get("status"),
        "match_format": score.get("match_format"),
        "start_time": score.get("start_time"),
    }
    if not is_confirmed_live_match(score, fixture):
        return False
    webhook_url = os.environ.get("BIGDADDY_WEBHOOK_URL", "").strip()
    webhook_secret = os.environ.get("BIGDADDY_WEBHOOK_SECRET", "").strip()
    if not webhook_url or not webhook_secret:
        return False

    _, envelope, headers, digest = _webhook_envelope(
        match_id, fixture, score, webhook_secret
    )
    key = str(match_id)
    with _webhook_queue_lock:
        pending = _pending_webhooks.get(key)
        already_delivered = _last_pushed_hashes.get(key) == digest
    if already_delivered or (pending and pending.get("digest") == digest):
        return True
    return _enqueue_webhook(key, envelope, headers, digest)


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
BACKGROUND_WORKER_ENABLED = os.environ.get("CRICKET_BACKGROUND_WORKER", "1").strip().lower() in {
    "1", "true", "yes", "on"
}
cricket_main.fetch_match_detail = (
    _push_score_when_changed if BACKGROUND_WORKER_ENABLED
    else _fetch_with_cricbuzz_recovery
)

# Keep provider polling out of the web process when a dedicated Render
# Background Worker is configured. Default to enabled for backwards
# compatibility until CRICKET_BACKGROUND_WORKER=0 is set on the web service.
if BACKGROUND_WORKER_ENABLED:
    cricket_main.start_live_score_poller()
else:
    logger.info("Live-score background worker disabled in this web process")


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


# Discovery and score polling run only in the dedicated background process
# once Render's Background Worker is configured. The default preserves the
# existing single-service deployment until the web service is explicitly opted out.
if BACKGROUND_WORKER_ENABLED:
    from threading import Thread
    Thread(target=_discover_live_matches_loop, name="live-match-discovery", daemon=True).start()
    Thread(target=_webhook_delivery_loop, name="priority-score-webhook-delivery", daemon=True).start()
    logger.info("Dedicated live score + scorecard push worker loops enabled")

if os.environ.get("BIGDADDY_WEBHOOK_URL", "").strip() and os.environ.get("BIGDADDY_WEBHOOK_SECRET", "").strip():
    logger.info("BigDaddy webhook mode enabled; signed score push is active")
else:
    logger.warning("BigDaddy webhook mode disabled: BIGDADDY_WEBHOOK_URL/SECRET not configured; provider polling remains active")


if __name__ == "__main__":
    app.run()
