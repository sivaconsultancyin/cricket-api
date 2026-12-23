"""Dedicated signed webhook relay for BigDaddy cricket score events.

The relay verifies the provider signature, then forwards the original signed
request to BigDaddy's existing persistence receiver. It does not write scores
to a second database or alter the payload.
"""
import base64
import hashlib
import hmac
import json
import logging
import os
import time

import requests
from flask import Flask, Response, jsonify, request

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger("cricket-webhook-relay")
app = Flask(__name__)

MAX_BODY_BYTES = 1_000_000
MAX_CLOCK_SKEW_SECONDS = 300
FORWARD_TIMEOUT_SECONDS = 12


def _secret():
    return os.environ.get("BIGDADDY_WEBHOOK_SECRET", "").strip()


def _target_url():
    return os.environ.get("BIGDADDY_WEBHOOK_TARGET_URL", "").strip()


@app.get("/health")
def health():
    return jsonify({
        "ok": True,
        "service": "bigdaddy-cricket-webhook",
        "configured": bool(_secret() and _target_url()),
    })


@app.post("/webhook")
def receive_webhook():
    raw_body = request.get_data(cache=False)
    if not raw_body or len(raw_body) > MAX_BODY_BYTES:
        return jsonify({"ok": False, "error": "INVALID_BODY"}), 400

    secret = _secret()
    target_url = _target_url()
    if not secret or not target_url:
        logger.error("Webhook relay configuration missing")
        return jsonify({"ok": False, "error": "WEBHOOK_RELAY_NOT_CONFIGURED"}), 503

    timestamp = request.headers.get("X-Cricket-Timestamp", "").strip()
    signature = request.headers.get("X-Cricket-Signature", "").strip()
    if not timestamp.isdigit() or not signature.startswith("sha256="):
        return jsonify({"ok": False, "error": "INVALID_SIGNATURE_HEADERS"}), 401

    try:
        timestamp_value = int(timestamp)
    except ValueError:
        return jsonify({"ok": False, "error": "INVALID_TIMESTAMP"}), 401

    if abs(int(time.time()) - timestamp_value) > MAX_CLOCK_SKEW_SECONDS:
        return jsonify({"ok": False, "error": "TIMESTAMP_EXPIRED"}), 401

    try:
        envelope = json.loads(raw_body)
        encoded_payload = envelope["payload"]
        decoded_payload = base64.b64decode(encoded_payload, validate=True)
        payload = json.loads(decoded_payload)
        if not isinstance(payload, dict) or not payload.get("match_id"):
            raise ValueError("payload must contain match_id")
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return jsonify({"ok": False, "error": "INVALID_PAYLOAD"}), 400

    signed = (timestamp + "." + encoded_payload).encode("ascii")
    expected = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    supplied = signature.removeprefix("sha256=").strip().lower()
    if not hmac.compare_digest(expected, supplied):
        logger.warning("Webhook signature rejected")
        return jsonify({"ok": False, "error": "SIGNATURE_MISMATCH"}), 401

    match_id = str(payload["match_id"])
    forward_headers = {
        "Content-Type": "application/json",
        "X-Cricket-Timestamp": timestamp,
        "X-Cricket-Signature": signature,
    }
    incoming_request_id = request.headers.get("X-Request-ID")
    if incoming_request_id:
        forward_headers["X-Request-ID"] = incoming_request_id

    try:
        upstream = requests.post(
            target_url,
            data=raw_body,
            headers=forward_headers,
            timeout=FORWARD_TIMEOUT_SECONDS,
        )
        logger.info(
            "Webhook forwarded match_id=%s upstream_status=%s",
            match_id,
            upstream.status_code,
        )
        return Response(
            upstream.content,
            status=upstream.status_code,
            content_type=upstream.headers.get("Content-Type", "application/json"),
        )
    except requests.RequestException as exc:
        logger.exception("Webhook forward failed match_id=%s error=%s", match_id, exc)
        return jsonify({"ok": False, "error": "UPSTREAM_UNAVAILABLE"}), 502


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
