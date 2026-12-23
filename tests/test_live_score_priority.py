import os
import unittest
from unittest.mock import patch

import wsgi


class LiveScorePriorityTests(unittest.TestCase):
    def setUp(self):
        with wsgi._webhook_queue_lock:
            wsgi._pending_webhooks.clear()
            wsgi._last_pushed_hashes.clear()
        wsgi._latest_fixtures.clear()

    def test_score_update_is_queued_without_blocking_provider_poll(self):
        score = {
            "title": "Team A vs Team B",
            "status": "Live",
            "current_score": {"team": "Team A", "runs": 42, "wickets": 1, "overs": 5.2},
            "batting": [{"name": "Batter", "runs": 20, "balls": 12}],
            "bowling": [{"name": "Bowler", "overs": 2, "runs": 14, "wickets": 1}],
            "innings": [{"number": 1, "runs": 42, "wickets": 1}],
            "extras": {"total": 2},
            "fall_of_wickets": [],
        }
        wsgi._latest_fixtures["123"] = {
            "id": "123", "title": "Team A vs Team B",
            "teams": ["Team A", "Team B"], "status": "Live",
        }
        with patch.dict(os.environ, {
            "BIGDADDY_WEBHOOK_URL": "https://example.invalid/webhook",
            "BIGDADDY_WEBHOOK_SECRET": "test-secret",
        }), patch.object(wsgi, "_fetch_with_cricbuzz_recovery", return_value=(object(), score, None)), \
             patch.object(wsgi, "is_confirmed_live_match", return_value=True), \
             patch.object(wsgi, "_deliver_pending_webhook") as deliver:
            result = wsgi._push_score_when_changed(123)

        self.assertIsInstance(result[1], dict)
        deliver.assert_not_called()
        with wsgi._webhook_queue_lock:
            pending = wsgi._pending_webhooks.get("123")
        self.assertIsNotNone(pending)
        self.assertEqual(pending["digest"], wsgi._webhook_envelope(
            123, wsgi._latest_fixtures["123"], score, "test-secret"
        )[3])

    def test_delivery_loop_dispatches_due_updates_separately(self):
        with wsgi._webhook_queue_lock:
            wsgi._pending_webhooks["123"] = {
                "envelope": "{}", "headers": {}, "digest": "a",
                "attempts": 0, "created_at": 1, "next_attempt_at": 10,
            }
            wsgi._pending_webhooks["456"] = {
                "envelope": "{}", "headers": {}, "digest": "b",
                "attempts": 0, "created_at": 1, "next_attempt_at": 100,
            }
        with patch.object(wsgi, "_deliver_pending_webhook", return_value=True) as deliver:
            delivered = wsgi._deliver_due_webhooks_once("https://example.invalid/webhook", now=10)

        self.assertEqual(delivered, 1)
        deliver.assert_called_once_with("123", "https://example.invalid/webhook", 10)


if __name__ == "__main__":
    unittest.main()
