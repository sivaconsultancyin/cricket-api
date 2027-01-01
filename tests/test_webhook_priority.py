import base64
import gzip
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
        envelope = json.loads(gzip.decompress(call.kwargs["data"]).decode("utf-8"))
        payload = json.loads(base64.b64decode(envelope["payload"]))
        return payload["event_type"]

    def test_webhook_sender_requires_explicit_enable_flag_and_https(self):
        with patch.dict(os.environ, {
            "BIGDADDY_WEBHOOK_URL": "https://example.test/webhook",
            "BIGDADDY_WEBHOOK_SECRET": "test-secret",
        }, clear=True):
            self.assertFalse(wsgi._webhook_delivery_enabled())
        with patch.dict(os.environ, {
            "BIGDADDY_WEBHOOK_ENABLED": "1",
            "BIGDADDY_WEBHOOK_URL": "http://example.test/webhook",
            "BIGDADDY_WEBHOOK_SECRET": "test-secret",
        }, clear=True):
            self.assertFalse(wsgi._webhook_sender_configured())
        with patch.dict(os.environ, {
            "BIGDADDY_WEBHOOK_ENABLED": "1",
            "BIGDADDY_WEBHOOK_URL": "https://example.test/webhook",
            "BIGDADDY_WEBHOOK_SECRET": "test-secret",
        }, clear=True):
            self.assertTrue(wsgi._webhook_delivery_enabled())
            self.assertTrue(wsgi._webhook_sender_configured())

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
    def test_only_compact_live_score_metrics_are_delivered(self, post, _database_configured):
        score = {
            "status": "Live", "runs": 101, "wickets": 2, "overs": "12.3",
            "batting": [{"name": "Batter", "runs": 40}],
            "bowling": [{"name": "Bowler", "overs": "3.0"}],
        }
        self.assertTrue(wsgi._queue_live_score_payload("match-1", score))
        self.assertEqual(wsgi._deliver_due_webhooks_once("https://example.test/webhook"), 1)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(self._event_from_call(post.call_args_list[0]), "live_score")
        payload = json.loads(base64.b64decode(json.loads(gzip.decompress(post.call_args_list[0].kwargs["data"]))["payload"]))
        self.assertEqual(set(payload), {"match_id", "event_type", "score", "run_rate", "wicket_rate", "strike_rate", "win_probability"})

    @patch.object(wsgi.requests, "post", return_value=_Response())
    def test_scorecard_metadata_changes_do_not_duplicate_same_live_score(self, post):
        score = {"status": "Live", "runs": 100, "wickets": 2, "overs": "12.3"}
        self.assertTrue(wsgi._queue_live_score_payload("stable-match", score))
        self.assertEqual(wsgi._deliver_due_webhooks_once("https://example.test/webhook"), 1)
        first_digest = wsgi._last_pushed_hashes["stable-match:live_score"]

        enriched = dict(score, scorecard_available=True, scorecard_status="available",
                        updated_at="2026-12-25T19:24:20Z")
        self.assertFalse(wsgi._queue_live_score_payload("stable-match", enriched))
        self.assertEqual(wsgi._last_pushed_hashes["stable-match:live_score"], first_digest)
        self.assertNotIn("stable-match:live_score", wsgi._pending_webhooks)
        self.assertEqual(wsgi._deliver_due_webhooks_once("https://example.test/webhook"), 0)
        self.assertEqual(post.call_count, 1)

    @patch.object(wsgi.requests, "post", return_value=_Response())
    def test_extras_only_scorecard_is_not_dropped(self, post):
        score = {"status": "Live", "runs": 7, "wickets": 0, "overs": "1.2",
                 "extras": {"wides": 2, "no_balls": 1}}
        self.assertTrue(wsgi._queue_live_score_payload("match-2", score))
        self.assertIn("match-2:live_score", wsgi._pending_webhooks)
        self.assertNotIn("match-2:scorecard", wsgi._pending_webhooks)

    @patch.object(wsgi.requests, "post", return_value=_Response())
    def test_changed_score_metrics_queue_one_live_update_without_scorecard(self, post):
        score = {"status": "Live", "runs": 10, "wickets": 0, "overs": "2.0",
                 "run_rate": 5.0, "wicket_rate": 0.0, "strike_rate": 120.0,
                 "win_probability": 55.0}
        self.assertTrue(wsgi._queue_live_score_payload("match-3", score))
        self.assertIn("match-3:live_score", wsgi._pending_webhooks)
        self.assertNotIn("match-3:scorecard", wsgi._pending_webhooks)
        changed = dict(score, runs=11, overs="2.1", run_rate=5.23)
        self.assertTrue(wsgi._queue_live_score_payload("match-3", changed))
        self.assertIn("match-3:live_score", wsgi._pending_webhooks)
        self.assertNotIn("match-3:scorecard", wsgi._pending_webhooks)



if __name__ == "__main__":
    unittest.main()
