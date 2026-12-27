import base64
import json
import os
import unittest
from unittest.mock import patch

os.environ["CRICKET_BACKGROUND_WORKER"] = "0"

import wsgi


class _Response:
    status_code = 200

    def raise_for_status(self):
        return None


class WebhookPriorityTests(unittest.TestCase):
    def setUp(self):
        # Exercise the in-memory delivery queue, not a developer's durable DB.
        self._database_configured_patcher = patch.object(
            wsgi.postgres_store, "database_configured", return_value=False
        )
        self._database_configured_patcher.start()
        self.addCleanup(self._database_configured_patcher.stop)
        with wsgi._webhook_queue_lock:
            wsgi._pending_webhooks.clear()
            wsgi._last_pushed_hashes.clear()
            wsgi._abandoned_webhook_hashes.clear()
        self.env = patch.dict(os.environ, {
            "BIGDADDY_WEBHOOK_URL": "https://example.test/webhook",
            "BIGDADDY_WEBHOOK_SECRET": "test-secret",
            "BIGDADDY_WEBHOOK_ENABLED": "1",
        })
        self.env.start()
        self.live_check = patch.object(wsgi, "is_confirmed_live_match", return_value=True)
        self.live_check.start()

    def tearDown(self):
        self.live_check.stop()
        self.env.stop()
        with wsgi._webhook_queue_lock:
            wsgi._pending_webhooks.clear()
            wsgi._last_pushed_hashes.clear()

    @staticmethod
    def _event_from_call(call):
        envelope = json.loads(call.kwargs["data"].decode("utf-8"))
        payload = json.loads(base64.b64decode(envelope["payload"]))
        return payload["event_type"]

    def test_webhook_sender_requires_explicit_enable_flag(self):
        with patch.dict(os.environ, {
            "BIGDADDY_WEBHOOK_URL": "https://example.test/webhook",
            "BIGDADDY_WEBHOOK_SECRET": "test-secret",
        }, clear=True):
            self.assertFalse(wsgi._webhook_delivery_enabled())
        with patch.dict(os.environ, {"BIGDADDY_WEBHOOK_ENABLED": "1"}, clear=True):
            self.assertTrue(wsgi._webhook_delivery_enabled())

    @patch.object(wsgi.requests, "post", side_effect=wsgi.requests.ConnectionError("temporary 503"))
    def test_webhook_retry_uses_bounded_backoff_and_stops_after_five_attempts(self, post):
        self.assertTrue(wsgi._enqueue_webhook(
            "retry-match", "{}", {}, "retry-digest", now=100
        ))
        for attempt_time in (100, 105, 120, 150, 210):
            wsgi._deliver_pending_webhook("retry-match", "https://example.test/webhook",
                                          now=attempt_time)
        self.assertEqual(post.call_count, 5)
        with wsgi._webhook_queue_lock:
            self.assertNotIn("retry-match:live_score", wsgi._pending_webhooks)
            self.assertEqual(wsgi._abandoned_webhook_hashes["retry-match:live_score"], "retry-digest")

    @patch.object(wsgi.requests, "post", side_effect=wsgi.requests.ConnectionError("temporary 503"))
    def test_abandoned_digest_is_suppressed_until_payload_changes(self, post):
        self.assertTrue(wsgi._enqueue_webhook("retry-match", "{}", {}, "same-digest", now=100))
        for attempt_time in (100, 105, 120, 150, 210):
            wsgi._deliver_pending_webhook("retry-match", "https://example.test/webhook", now=attempt_time)
        self.assertEqual(post.call_count, 5)

        # The unchanged provider payload cannot restart its retry cycle.
        self.assertFalse(wsgi._enqueue_webhook("retry-match", "{}", {}, "same-digest", now=220))
        self.assertNotIn("retry-match:live_score", wsgi._pending_webhooks)
        self.assertEqual(post.call_count, 5)

        # A changed score produces a new digest and is immediately eligible.
        self.assertTrue(wsgi._enqueue_webhook("retry-match", "{\"runs\":13}", {}, "changed-digest", now=220))
        self.assertIn("retry-match:live_score", wsgi._pending_webhooks)
        self.assertEqual(wsgi._pending_webhooks["retry-match:live_score"]["attempts"], 0)
        self.assertNotIn("retry-match:live_score", wsgi._abandoned_webhook_hashes)

    def test_nested_score_text_counts_as_live_score_evidence(self):
        score = {"status": "Live", "current_score": {"score": "123/4", "overs": "16.2"}}
        self.assertTrue(wsgi._queue_live_score_payload("nested-score-match", score))
        self.assertIn("nested-score-match:live_score", wsgi._pending_webhooks)

    def test_scoreless_live_snapshot_does_not_enqueue_webhook(self):
        score = {"status": "Live", "scorecard_available": True,
                 "scorecard_status": "unavailable", "current_score": None}
        self.assertFalse(wsgi._queue_live_score_payload("empty-match", score))
        self.assertNotIn("empty-match:live_score", wsgi._pending_webhooks)
        self.assertNotIn("empty-match:scorecard", wsgi._pending_webhooks)

    @patch.object(wsgi.postgres_store, "database_configured", return_value=False)
    @patch.object(wsgi.requests, "post", return_value=_Response())
    def test_live_score_is_delivered_before_scorecard(self, post, _database_configured):
        score = {
            "status": "Live", "runs": 101, "wickets": 2, "overs": "12.3",
            "batting": [{"name": "Batter", "runs": 40}],
            "bowling": [{"name": "Bowler", "overs": "3.0"}],
        }
        self.assertTrue(wsgi._queue_live_score_payload("match-1", score))
        self.assertEqual(wsgi._deliver_due_webhooks_once("https://example.test/webhook"), 1)
        self.assertEqual(self._event_from_call(post.call_args_list[0]), "live_score")
        self.assertEqual(wsgi._deliver_due_webhooks_once("https://example.test/webhook"), 1)
        self.assertEqual(self._event_from_call(post.call_args_list[1]), "scorecard")

    @patch.object(wsgi.requests, "post", return_value=_Response())
    def test_scorecard_metadata_changes_do_not_duplicate_same_live_score(self, post):
        score = {"status": "Live", "runs": 100, "wickets": 2, "overs": "12.3"}
        self.assertTrue(wsgi._queue_live_score_payload("stable-match", score))
        self.assertEqual(wsgi._deliver_due_webhooks_once("https://example.test/webhook"), 1)
        first_digest = wsgi._last_pushed_hashes["stable-match:live_score"]

        enriched = dict(score, scorecard_available=True, scorecard_status="available",
                        updated_at="2026-12-25T19:24:20Z")
        self.assertTrue(wsgi._queue_live_score_payload("stable-match", enriched))
        self.assertEqual(wsgi._last_pushed_hashes["stable-match:live_score"], first_digest)
        self.assertNotIn("stable-match:live_score", wsgi._pending_webhooks)
        self.assertEqual(wsgi._deliver_due_webhooks_once("https://example.test/webhook"), 0)
        self.assertEqual(post.call_count, 1)

    @patch.object(wsgi.requests, "post", return_value=_Response())
    def test_extras_only_scorecard_is_not_dropped(self, post):
        score = {"status": "Live", "runs": 7, "wickets": 0, "overs": "1.2",
                 "extras": {"wides": 2, "no_balls": 1}}
        self.assertTrue(wsgi._queue_live_score_payload("match-2", score))
        self.assertIn("match-2:scorecard", wsgi._pending_webhooks)

    @patch.object(wsgi.requests, "post", return_value=_Response())
    def test_unchanged_scorecard_rebinds_to_new_live_snapshot(self, post):
        score = {"status": "Live", "runs": 10, "wickets": 0, "overs": "2.0",
                 "batting": [{"name": "Batter", "runs": 5}]}
        wsgi._queue_live_score_payload("match-3", score)
        wsgi._deliver_due_webhooks_once("https://example.test/webhook")
        card = wsgi._pending_webhooks["match-3:scorecard"]
        old_live_digest = card["requires_live_digest"]
        wsgi._queue_live_score_payload("match-3", dict(score, runs=11, overs="2.1"))
        self.assertNotEqual(
            wsgi._pending_webhooks["match-3:scorecard"]["requires_live_digest"],
            old_live_digest,
        )
        wsgi._deliver_due_webhooks_once("https://example.test/webhook")
        self.assertEqual(self._event_from_call(post.call_args_list[-1]), "live_score")
        wsgi._deliver_due_webhooks_once("https://example.test/webhook")
        self.assertEqual(self._event_from_call(post.call_args_list[-1]), "scorecard")


if __name__ == "__main__":
    unittest.main()
