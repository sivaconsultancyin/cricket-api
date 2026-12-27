"""Tests for avoiding duplicate PostgreSQL writes from paginated schedule reads."""

import unittest
from unittest.mock import patch

import wsgi


class SchedulePersistenceDedupTests(unittest.TestCase):
    def setUp(self):
        self.previous_digest = wsgi._last_persisted_schedule_digest
        wsgi._last_persisted_schedule_digest = None

    def tearDown(self):
        wsgi._last_persisted_schedule_digest = self.previous_digest

    def test_same_schedule_snapshot_is_persisted_only_once(self):
        fixtures = [{
            "id": 987654,
            "title": "India vs Australia",
            "status": "upcoming",
            "match_format": "T20",
            "start_time": "2027-01-01T10:00:00Z",
            "teams": ["India", "Australia"],
        }]
        with (
            patch.object(wsgi, "_original_schedule_snapshot",
                         return_value=(object(), fixtures, None)),
            patch.object(wsgi.postgres_store, "database_configured",
                         return_value=True),
            patch.object(wsgi.postgres_store, "save_fixtures") as save_fixtures,
            patch.object(wsgi, "_webhook_sender_configured", return_value=False),
        ):
            first = wsgi._schedule_snapshot_with_postgres()
            second = wsgi._schedule_snapshot_with_postgres()

            self.assertEqual(first[1], second[1])
            save_fixtures.assert_called_once_with(
                fixtures, enqueue_webhook=False
            )

            fixtures[0]["title"] = "India vs Australia, 2nd T20"
            wsgi._schedule_snapshot_with_postgres()
            self.assertEqual(save_fixtures.call_count, 2)


if __name__ == "__main__":
    unittest.main()
