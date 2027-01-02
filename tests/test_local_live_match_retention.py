import unittest
from unittest.mock import patch

import wsgi


class _Cursor:
    description = [
        ("match_id",), ("tournament",), ("status",), ("match_date",),
        ("format",), ("team_a",), ("team_b",), ("current_score",),
        ("fixture",), ("updated_at",), ("result",), ("final_score",),
        ("confirmed_at",),
    ]

    def __init__(self):
        self.query = ""

    def execute(self, query, params=None):
        self.query = query

    def fetchall(self):
        return [(
            "12345", "Test Series", "Upcoming", None, "T20",
            "India", "Australia", {"status": "Live"}, {}, None,
            None, None, None,
        )]

    def close(self):
        pass


class _Connection:
    def __init__(self):
        self.cursor_instance = _Cursor()

    def cursor(self):
        return self.cursor_instance

    def close(self):
        pass


class LocalLiveMatchRetentionTests(unittest.TestCase):
    def test_scorecard_events_stream_saved_database_snapshot(self):
        saved = {
            "match_id": 12345,
            "status": "Live",
            "current_score": {"runs": 42, "wickets": 1, "overs": "6.2"},
        }
        with (
            patch.object(wsgi.postgres_store, "database_configured", return_value=True),
            patch.object(wsgi.postgres_store, "get_match_score", return_value=saved),
        ):
            response = wsgi.app.test_client().get(
                "/api/local-matches/events?match_id=12345",
                buffered=False,
            )
            try:
                chunks = iter(response.response)
                self.assertIn(b"retry: 10000", next(chunks))
                snapshot_event = next(chunks)
            finally:
                response.close()

        self.assertIn("text/event-stream", response.content_type)
        self.assertIn(b"data: ", snapshot_event)
        self.assertIn(b'"match_id":12345', snapshot_event)
        self.assertIn(b'"runs":42', snapshot_event)

    def test_upcoming_list_excludes_matches_before_database_today(self):
        connection = _Connection()
        with (
            patch.object(wsgi.postgres_store, "database_configured", return_value=True),
            patch.object(wsgi.postgres_store, "_connect", return_value=connection),
        ):
            response = wsgi.app.test_client().get("/api/local-matches?status=upcoming")

        self.assertEqual(response.status_code, 200)
        query = connection.cursor_instance.query
        self.assertIn("COALESCE(m.match_date, NULLIF(m.fixture->>'match_date','')::date) >= CURRENT_DATE", query)

    def test_previously_scored_match_survives_temporary_non_live_status(self):
        connection = _Connection()
        with (
            patch.object(wsgi.postgres_store, "database_configured", return_value=True),
            patch.object(wsgi.postgres_store, "_connect", return_value=connection),
        ):
            response = wsgi.app.test_client().get("/api/local-matches?status=live")

        self.assertEqual(response.status_code, 200)
        matches = response.get_json()["data"]["matches"]
        self.assertEqual([item["match_id"] for item in matches], ["12345"])
        query = connection.cursor_instance.query
        self.assertIn("EXISTS", query)
        self.assertIn("cricket_score_history", query)
        self.assertIn("m.current_score->>'status'", query)
        self.assertIn("upcoming|preview|scheduled", query)
        self.assertIn("r.match_id IS NULL", query)
        self.assertNotIn("(NOW() AT TIME ZONE 'Asia/Kolkata')::date", query)


if __name__ == "__main__":
    unittest.main()
