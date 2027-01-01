import unittest
from unittest.mock import patch

import wsgi


class _Cursor:
    description = []

    def __init__(self):
        self.query = ""

    def execute(self, query):
        self.query = query

    def fetchall(self):
        return []

    def close(self):
        pass


class _Connection:
    def __init__(self):
        self.cursor_instance = _Cursor()

    def cursor(self):
        return self.cursor_instance

    def close(self):
        pass


class LocalMatchesTodayTests(unittest.TestCase):
    @patch("wsgi.postgres_store.database_configured", return_value=True)
    @patch("wsgi.postgres_store._connect")
    def test_live_feed_includes_scheduled_matches_for_india_today(
        self, connect, _configured
    ):
        connection = _Connection()
        connect.return_value = connection

        payload, status = wsgi._local_matches_payload("live")

        self.assertEqual(status, 200)
        self.assertTrue(payload["success"])
        self.assertIn(
            "(NOW() AT TIME ZONE 'Asia/Kolkata')::date",
            connection.cursor_instance.query,
        )
        self.assertIn("m.match_date", connection.cursor_instance.query)
        self.assertIn("r.match_id IS NULL", connection.cursor_instance.query)
        self.assertIn("ORDER BY CASE WHEN", connection.cursor_instance.query)


if __name__ == "__main__":
    unittest.main()
