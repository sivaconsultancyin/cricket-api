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


class DirectLiveScorePriorityTests(unittest.TestCase):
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
        self.latest = wsgi._latest_fixtures.copy()
        self.addCleanup(lambda: (wsgi._latest_fixtures.clear(), wsgi._latest_fixtures.update(self.latest)))
        with wsgi._webhook_queue_lock:
            wsgi._last_pushed_hashes.clear()

    def test_score_is_posted_directly_during_provider_poll(self):
        score = {"title": "Team A vs Team B", "status": "Live",
                 "current_score": {"runs": 42, "wickets": 1, "overs": 5.2},
                 "batting": [{"name": "Batter", "runs": 20, "balls": 12}]}
        wsgi._latest_fixtures["123"] = {"id": "123", "title": "Team A vs Team B",
                                        "teams": ["Team A", "Team B"], "status": "Live"}
        with patch.object(wsgi.requests, "post", return_value=_Response()) as post,              patch.object(wsgi, "_fetch_with_cricbuzz_recovery", return_value=(object(), score, None)):
            result = wsgi._push_score_when_changed(123)
        self.assertIsInstance(result[1], dict)
        self.assertEqual(post.call_count, 1)
        payload = json.loads(gzip.decompress(post.call_args.kwargs["data"]))
        self.assertEqual(payload["match_id"], "123")
        self.assertEqual(payload["event_type"], "live_score")

    def test_early_score_is_posted_before_recovery(self):
        early = {"status": "Live", "current_score": {"runs": 42, "wickets": 1, "overs": 5.2},
                 "teams": ["Team A", "Team B"]}
        full = dict(early, batting=[{"name": "Batter", "runs": 20, "balls": 12}])
        wsgi._latest_fixtures["123"] = {"id": "123", "teams": ["Team A", "Team B"], "status": "Live"}
        def provider_fetch(_match_id, on_score=None, **_kwargs):
            on_score(early)
            return object(), full, None
        with patch.object(wsgi.requests, "post", return_value=_Response()) as post,              patch.object(wsgi, "_original_fetch_match_detail", side_effect=provider_fetch),              patch.object(wsgi, "recover_match_data", return_value=full):
            wsgi._push_score_when_changed(123)
        self.assertEqual(post.call_count, 2)  # strike rate becomes available in the recovered scorecard
        payload = json.loads(gzip.decompress(post.call_args_list[-1].kwargs["data"]))
        self.assertEqual(payload["score"], "42/1 (5.2 ov)")
        self.assertIsNotNone(payload["strike_rate"])

    def test_same_metrics_are_not_posted_twice(self):
        score = {"status": "Live", "runs": 42, "wickets": 1, "overs": "5.2"}
        with patch.object(wsgi.requests, "post", return_value=_Response()) as post:
            self.assertTrue(wsgi._queue_live_score_payload("123", score))
            self.assertFalse(wsgi._queue_live_score_payload("123", dict(score, updated_at="later")))
        self.assertEqual(post.call_count, 1)


if __name__ == "__main__":
    unittest.main()
