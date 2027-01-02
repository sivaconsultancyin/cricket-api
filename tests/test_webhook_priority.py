import gzip
import json
import os
import unittest
from unittest.mock import patch

os.environ["CRICKET_BACKGROUND_WORKER"] = "0"
import wsgi


class _Response:
    def raise_for_status(self):
        return None


class DirectScorePushTests(unittest.TestCase):
    def setUp(self):
        self.db = patch.object(wsgi.postgres_store, "database_configured", return_value=False)
        self.db.start()
        self.addCleanup(self.db.stop)
        self.env = patch.dict(os.environ, {
            "BIGDADDY_SCORE_PUSH_URL": "https://example.test/api/cricket/score-update",
            "BIGDADDY_SCORE_PUSH_SECRET": "test-secret",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.live = patch.object(wsgi, "is_confirmed_live_match", return_value=True)
        self.live.start()
        self.addCleanup(self.live.stop)
        self.post = patch.object(wsgi.requests, "post", return_value=_Response())
        self.post.start()
        self.addCleanup(self.post.stop)
        with wsgi._webhook_queue_lock:
            wsgi._last_pushed_hashes.clear()

    def test_direct_sender_requires_https_and_secret(self):
        with patch.dict(os.environ, {"BIGDADDY_SCORE_PUSH_URL": "http://example.test", "BIGDADDY_SCORE_PUSH_SECRET": "secret"}, clear=True):
            self.assertFalse(wsgi._direct_score_push_configured())
        with patch.dict(os.environ, {"BIGDADDY_SCORE_PUSH_URL": "https://example.test", "BIGDADDY_SCORE_PUSH_SECRET": "secret"}, clear=True):
            self.assertTrue(wsgi._direct_score_push_configured())

    def test_payload_is_gzipped_and_contains_only_compact_metrics(self):
        score = {"status": "Live", "runs": 101, "wickets": 2, "overs": "12.3",
                 "run_rate": 8.08, "wicket_rate": 0.96, "strike_rate": 120,
                 "win_probability": 61, "batting": [{"name": "Batter", "runs": 40}],
                 "bowling": [{"name": "Bowler", "overs": "3.0"}]}
        self.assertTrue(wsgi._queue_live_score_payload("match-1", score))
        self.assertEqual(wsgi.requests.post.call_count, 1)
        call = wsgi.requests.post.call_args
        payload = json.loads(gzip.decompress(call.kwargs["data"]))
        self.assertEqual(set(payload), {"match_id", "event_type", "score", "run_rate", "wicket_rate", "strike_rate", "win_probability"})
        self.assertEqual(payload["event_type"], "live_score")
        self.assertEqual(call.kwargs["headers"]["Content-Encoding"], "gzip")
        self.assertIn("X-Cricket-Signature", call.kwargs["headers"])

    def test_only_changed_metrics_trigger_another_post(self):
        score = {"status": "Live", "runs": 100, "wickets": 2, "overs": "12.3"}
        self.assertTrue(wsgi._queue_live_score_payload("stable", score))
        enriched = dict(score, batting=[{"name": "Batter", "runs": 40}], updated_at="later")
        self.assertFalse(wsgi._queue_live_score_payload("stable", enriched))
        changed = dict(enriched, runs=101, overs="12.4")
        self.assertTrue(wsgi._queue_live_score_payload("stable", changed))
        self.assertEqual(wsgi.requests.post.call_count, 2)

    def test_failed_direct_post_is_retried_on_next_unchanged_score_poll(self):
        score = {"status": "Live", "runs": 100, "wickets": 2, "overs": "12.3"}
        with patch.object(
            wsgi.requests,
            "post",
            side_effect=[wsgi.requests.RequestException("temporary network error"), _Response()],
        ) as post:
            self.assertFalse(wsgi._queue_live_score_payload("retry", score))
            # Same metrics must remain eligible until a successful HTTP response.
            self.assertTrue(wsgi._queue_live_score_payload("retry", score))
            self.assertEqual(post.call_count, 2)

    def test_nested_score_text_is_supported(self):
        score = {"status": "Live", "current_score": {"score": "123/4", "overs": "16.2"}}
        self.assertTrue(wsgi._queue_live_score_payload("nested", score))
        payload = json.loads(gzip.decompress(wsgi.requests.post.call_args.kwargs["data"]))
        self.assertEqual(payload["score"], "123/4")

    def test_scoreless_snapshot_is_not_posted(self):
        score = {"status": "Live", "scorecard_available": True, "current_score": None}
        self.assertFalse(wsgi._queue_live_score_payload("empty", score))
        self.assertEqual(wsgi.requests.post.call_count, 0)


if __name__ == "__main__":
    unittest.main()
