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
    def test_previously_scored_match_survives_temporary_non_live_status(self):
        connection = _Connection()
        with (
            patch.object(wsgi.postgres_store, "database_configured", return_value=True),
            patch.object(wsgi.postgres_store, "_connect", return_value=connection),
            patch.object(wsgi, "_load_admin_selection", return_value={
                "all": True, "formats": [], "tournaments": [], "match_ids": []
            }),
        ):
            response = wsgi.app.test_client().get("/api/local-matches?status=live")

        self.assertEqual(response.status_code, 200)
        matches = response.get_json()["data"]["matches"]
        self.assertEqual([item["match_id"] for item in matches], ["12345"])
        query = connection.cursor_instance.query
        self.assertIn("EXISTS", query)
        self.assertIn("cricket_score_history", query)
        self.assertIn("m.current_score->>'status'", query)
        self.assertIn("r.match_id IS NULL", query)


if __name__ == "__main__":
    unittest.main()
