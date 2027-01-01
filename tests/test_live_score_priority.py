import os
import unittest
from unittest.mock import patch

import wsgi


class LiveScorePriorityTests(unittest.TestCase):
    def setUp(self):
        # These tests exercise the in-memory queue. Keep them independent of a
        # developer's local DATABASE_URL and any durable outbox rows.
        self._database_configured_patcher = patch.object(
            wsgi.postgres_store, "database_configured", return_value=False
        )
        self._database_configured_patcher.start()
        self.addCleanup(self._database_configured_patcher.stop)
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
            "BIGDADDY_WEBHOOK_ENABLED": "1",
        }), patch.object(wsgi, "_fetch_with_cricbuzz_recovery", return_value=(object(), score, None)), \
             patch.object(wsgi, "is_confirmed_live_match", return_value=True), \
             patch.object(wsgi, "_deliver_pending_webhook") as deliver:
            result = wsgi._push_score_when_changed(123)

        self.assertIsInstance(result[1], dict)
        deliver.assert_not_called()
        with wsgi._webhook_queue_lock:
            pending = wsgi._pending_webhooks.get("123:live_score")
        self.assertIsNotNone(pending)
        compact = {key: value for key, value in score.items() if key not in {
            "batting", "bowling", "innings", "innings_scores", "extras",
            "extras_detail", "fall_of_wickets", "scorecard", "scorecard_details",
        }}
        self.assertEqual(pending["digest"], wsgi._webhook_envelope(
            123, wsgi._latest_fixtures["123"], compact, "test-secret", event_type="live_score"
        )[3])


    def test_early_score_is_queued_before_recovery_and_full_scorecard_supersedes_it(self):
        early = {
            "title": "Team A vs Team B", "status": "Live",
            "current_score": {"team": "Team A", "runs": 42, "wickets": 1, "overs": 5.2},
            "teams": ["Team A", "Team B"],
        }
        full = {
            **early,
            "batting": [{"name": "Batter", "runs": 20, "balls": 12, "fours": 2, "sixes": 0, "sr": 166.7}],
            "bowling": [{"name": "Bowler", "overs": 2, "maidens": 0, "runs": 14, "wickets": 1, "econ": 7.0}],
            "innings": [{"innings_number": 1, "runs": 42, "wickets": 1, "overs": 5.2}],
            "extras": {"total": 2},
            "fall_of_wickets": [],
        }
        wsgi._latest_fixtures["123"] = {
            "id": "123", "title": "Team A vs Team B",
            "teams": ["Team A", "Team B"], "status": "Live",
        }

        def provider_fetch(_match_id, on_score=None, **_kwargs):
            on_score(early)
            return object(), full, None

        def inspect_early_then_recover(_match_id, score):
            with wsgi._webhook_queue_lock:
                pending = dict(wsgi._pending_webhooks["123:live_score"])
            compact_early = {key: value for key, value in early.items() if key not in {
                "batting", "bowling", "innings", "innings_scores", "extras",
                "extras_detail", "fall_of_wickets", "scorecard", "scorecard_details",
            }}
            self.assertEqual(pending["digest"], wsgi._webhook_envelope(
                123, wsgi._latest_fixtures["123"], compact_early, "test-secret", event_type="live_score"
            )[3])
            return full

        with patch.dict(os.environ, {
            "BIGDADDY_WEBHOOK_URL": "https://example.invalid/webhook",
            "BIGDADDY_WEBHOOK_SECRET": "test-secret",
            "BIGDADDY_WEBHOOK_ENABLED": "1",
        }), patch.object(wsgi, "_original_fetch_match_detail", side_effect=provider_fetch), patch.object(
            wsgi, "is_confirmed_live_match", return_value=True
        ), patch.object(wsgi, "recover_match_data", side_effect=inspect_early_then_recover):
            wsgi._push_score_when_changed(123)

        with wsgi._webhook_queue_lock:
            pending = wsgi._pending_webhooks["123:live_score"]
        compact_full = {key: value for key, value in full.items() if key not in {
            "batting", "bowling", "innings", "innings_scores", "extras",
            "extras_detail", "fall_of_wickets", "scorecard", "scorecard_details",
        }}
        self.assertEqual(pending["digest"], wsgi._webhook_envelope(
            123, wsgi._latest_fixtures["123"], compact_full, "test-secret", event_type="live_score"
        )[3])
        self.assertNotIn("123:scorecard", wsgi._pending_webhooks)

    def test_full_queue_does_not_evict_existing_live_match_updates(self):
        with wsgi._webhook_queue_lock:
            for index in range(wsgi.WEBHOOK_QUEUE_LIMIT):
                wsgi._pending_webhooks[str(index)] = {
                    "envelope": "{}", "headers": {}, "digest": str(index),
                    "attempts": 0, "created_at": index, "next_attempt_at": 0,
                }
        accepted = wsgi._enqueue_webhook("new-match", "{}", {}, "new")
        self.assertFalse(accepted)
        with wsgi._webhook_queue_lock:
            self.assertEqual(len(wsgi._pending_webhooks), wsgi.WEBHOOK_QUEUE_LIMIT)
            self.assertNotIn("new-match:live_score", wsgi._pending_webhooks)
            self.assertIn("0", wsgi._pending_webhooks)

    def test_delivery_loop_dispatches_due_updates_separately(self):
        with wsgi._webhook_queue_lock:
            wsgi._pending_webhooks["123:live_score"] = {
                "match_id": "123", "event_type": "live_score", "priority": 0,
                "envelope": "{}", "headers": {}, "digest": "a",
                "attempts": 0, "created_at": 1, "next_attempt_at": 10,
            }
            wsgi._pending_webhooks["456:live_score"] = {
                "match_id": "456", "event_type": "live_score", "priority": 0,
                "envelope": "{}", "headers": {}, "digest": "b",
                "attempts": 0, "created_at": 1, "next_attempt_at": 100,
            }
        with patch.object(wsgi, "_deliver_pending_webhook", return_value=True) as deliver:
            delivered = wsgi._deliver_due_webhooks_once("https://example.invalid/webhook", now=10)

        self.assertEqual(delivered, 1)
        deliver.assert_called_once_with(
            "123", "https://example.invalid/webhook", event_type="live_score", now=10
        )


if __name__ == "__main__":
    unittest.main()
