import base64
import hashlib
import hmac
import json
import logging
import os
import time

import requests

from app import main as cricket_main
from app.data_recovery import recover_match_data

logger = logging.getLogger(__name__)
app = cricket_main.create_app()

# Keep the most recently published fixture metadata so score pushes contain
# the teams/format needed by BigDaddy without a second provider GET.
_latest_fixtures = {}
_last_pushed_hashes = {}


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
    recovered = recover_match_data(match_id, score or {})
    if recovered and soup is None:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup("<html></html>", "lxml")
    return soup, recovered or score, error


def _push_score_when_changed(match_id, *args, **kwargs):
    result = _fetch_with_cricbuzz_recovery(match_id, *args, **kwargs)
    soup, score, error = result
    if soup is None or not isinstance(score, dict):
        return result

    webhook_url = os.environ.get("BIGDADDY_WEBHOOK_URL", "").strip()
    webhook_secret = os.environ.get("BIGDADDY_WEBHOOK_SECRET", "").strip()
    if not webhook_url or not webhook_secret:
        return result

    fixture = _latest_fixtures.get(str(match_id)) or {
        "id": str(match_id),
        "title": score.get("title"),
        "teams": score.get("teams") or [],
        "status": score.get("status"),
        "match_format": score.get("match_format"),
        "start_time": score.get("start_time"),
    }

    payload = {"match_id": str(match_id), "fixture": fixture, "score": score}
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    encoded_payload = base64.b64encode(body).decode("ascii")
    envelope = json.dumps({"payload": encoded_payload}, separators=(",", ":"))
    digest = hashlib.sha256(body).hexdigest()
    if _last_pushed_hashes.get(str(match_id)) == digest:
        return result

    timestamp = str(int(time.time()))
    signed = (timestamp + "." + encoded_payload).encode("ascii")
    signature = hmac.new(webhook_secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    try:
        response = requests.post(
            webhook_url,
            data=envelope.encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Cricket-Timestamp": timestamp,
                "X-Cricket-Signature": "sha256=" + signature,
            },
            timeout=2.5,
        )
        response.raise_for_status()
        _last_pushed_hashes[str(match_id)] = digest
        logger.info("BigDaddy score webhook delivered match_id=%s", match_id)
    except requests.RequestException as exc:
        # Do not mark as delivered; the next poll retries the same score.
        logger.warning("BigDaddy score webhook failed match_id=%s: %s", match_id, exc)
    return result


cricket_main.fetch_match_detail = _push_score_when_changed

# Render runs one Gunicorn worker; start the provider poller once per process.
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


# In push mode the provider owns live-match discovery and score polling.
if os.environ.get("BIGDADDY_WEBHOOK_URL", "").strip() and os.environ.get("BIGDADDY_WEBHOOK_SECRET", "").strip():
    from threading import Thread
    Thread(target=_discover_live_matches_loop, name="live-match-discovery", daemon=True).start()
    logger.info("BigDaddy webhook mode enabled; provider owns live-match discovery")


if __name__ == "__main__":
    app.run()
