import base64
import hashlib
import hmac
import json
import os
import time
import unittest
from unittest.mock import patch

os.environ["BIGDADDY_WEBHOOK_SECRET"] = "test-secret"
os.environ["BIGDADDY_WEBHOOK_TARGET_URL"] = "https://bigdaddy.example/webhook"

import webhook_relay


class _Upstream:
    status_code = 202
    content = b'{"ok":true}'
    headers = {"Content-Type": "application/json"}


class WebhookRelayTests(unittest.TestCase):
    def setUp(self):
        self.client = webhook_relay.app.test_client()
        self.secret = "test-secret"

    def _signed_request(self, payload=None, timestamp=None):
        timestamp = str(timestamp if timestamp is not None else int(time.time()))
        payload = payload or {"match_id": "match-123", "event_type": "live_score",
                              "fixture": {}, "score": {"runs": 10}}
        encoded = base64.b64encode(json.dumps(payload).encode()).decode()
        body = json.dumps({"payload": encoded}, separators=(",", ":"))
        signature = hmac.new(
            self.secret.encode(), (timestamp + "." + encoded).encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        return body, {
            "Content-Type": "application/json",
            "X-Cricket-Timestamp": timestamp,
            "X-Cricket-Signature": "sha256=" + signature,
        }

    @patch.object(webhook_relay.requests, "post", return_value=_Upstream())
    def test_valid_signed_event_is_forwarded_unchanged(self, post):
        body, headers = self._signed_request()
        response = self.client.post("/webhook", data=body, headers=headers)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(post.call_args.kwargs["data"], body.encode())
        self.assertEqual(post.call_args.kwargs["headers"]["X-Cricket-Signature"],
                         headers["X-Cricket-Signature"])

    @patch.object(webhook_relay.requests, "post", return_value=_Upstream())
    def test_invalid_signature_is_rejected_without_forwarding(self, post):
        body, headers = self._signed_request()
        headers["X-Cricket-Signature"] = "sha256=" + ("0" * 64)
        response = self.client.post("/webhook", data=body, headers=headers)
        self.assertEqual(response.status_code, 401)
        post.assert_not_called()

    @patch.object(webhook_relay.requests, "post", return_value=_Upstream())
    def test_expired_timestamp_is_rejected(self, post):
        body, headers = self._signed_request(timestamp=int(time.time()) - 600)
        response = self.client.post("/webhook", data=body, headers=headers)
        self.assertEqual(response.status_code, 401)
        post.assert_not_called()

    @patch.object(webhook_relay.requests, "post", side_effect=webhook_relay.requests.RequestException("offline"))
    def test_upstream_failure_returns_retryable_502(self, post):
        body, headers = self._signed_request()
        response = self.client.post("/webhook", data=body, headers=headers)
        self.assertEqual(response.status_code, 502)


if __name__ == "__main__":
    unittest.main()
