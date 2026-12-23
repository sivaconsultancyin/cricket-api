import base64
import json
import os
import unittest
from unittest.mock import patch

os.environ["CRICKET_BACKGROUND_WORKER"] = "0"

import wsgi


class _Response:
    def raise_for_status(self):
        return None


class WebhookPriorityTests(unittest.TestCase):
    def setUp(self):
        with wsgi._webhook_queue_lock:
            wsgi._pending_webhooks.clear()
            wsgi._last_pushed_hashes.clear()
        self.env = patch.dict(os.environ, {
            "BIGDADDY_WEBHOOK_URL": "https://example.test/webhook",
            "BIGDADDY_WEBHOOK_SECRET": "test-secret",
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

    @patch.object(wsgi.requests, "post", return_value=_Response())
    def test_live_score_is_delivered_before_scorecard(self, post):
        score = {
            "status": "Live", "runs": 101, "wickets": 2, "overs": "12.3",
            "batting": [{"name": "Batter", "runs": 40}],
            "bowling": [{"name": "Bowler", "overs": "3.0"}],
        }
        self.assertTrue(wsgi._queue_live_score_payload("match-1", score))

        delivered = wsgi._deliver_due_webhooks_once("https://example.test/webhook")
        self.assertEqual(delivered, 1)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(self._event_from_call(post.call_args_list[0]), "live_score")

        delivered = wsgi._deliver_due_webhooks_once("https://example.test/webhook")
        self.assertEqual(delivered, 1)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(self._event_from_call(post.call_args_list[1]), "scorecard")

    @patch.object(wsgi.requests, "post", return_value=_Response())
    def test_extras_only_scorecard_is_not_dropped(self, post):
        score = {
            "status": "Live", "runs": 7, "wickets": 0, "overs": "1.2",
            "extras": {"wides": 2, "no_balls": 1},
        }
        self.assertTrue(wsgi._queue_live_score_payload("match-2", score))
        self.assertIn("match-2:scorecard", wsgi._pending_webhooks)

    @patch.object(wsgi.requests, "post", return_value=_Response())
    def test_unchanged_scorecard_rebinds_to_new_live_snapshot(self, post):
        score = {
            "status": "Live", "runs": 10, "wickets": 0, "overs": "2.0",
            "batting": [{"name": "Batter", "runs": 5}],
        }
        wsgi._queue_live_score_payload("match-3", score)
        wsgi._deliver_due_webhooks_once("https://example.test/webhook")
        card = wsgi._pending_webhooks["match-3:scorecard"]
        first_live_digest = card["requires_live_digest"]

        changed = dict(score, runs=11, overs="2.1")
        wsgi._queue_live_score_payload("match-3", changed)
        card = wsgi._pending_webhooks["match-3:scorecard"]
        self.assertNotEqual(card["requires_live_digest"], first_live_digest)

        wsgi._deliver_due_webhooks_once("https://example.test/webhook")
        self.assertEqual(self._event_from_call(post.call_args_list[-1]), "live_score")
        wsgi._deliver_due_webhooks_once("https://example.test/webhook")
        self.assertEqual(self._event_from_call(post.call_args_list[-1]), "scorecard")


if __name__ == "__main__":
    unittest.main()
