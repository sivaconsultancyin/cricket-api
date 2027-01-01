import os
import unittest
from unittest.mock import patch

from app import postgres_store


class PostgresStoreContractTests(unittest.TestCase):
    def test_fixture_digest_ignores_ball_by_ball_commentary_but_tracks_completion(self):
        fixture = {
            "title": "Mumbai vs Rajasthan",
            "status": "Rajasthan need 169 runs",
            "venue": "Ground A",
            "start_time": "2026-12-27T09:00:00Z",
        }
        common = ("match-1", "Domestic Cup", "2026-12-27", "ODI", "Mumbai", "Rajasthan")
        first = postgres_store._fixture_event_digest(fixture, *common)
        changed_commentary = dict(fixture, status="Rajasthan need 150 runs")
        second = postgres_store._fixture_event_digest(changed_commentary, *common)
        completed = dict(fixture, status="Match completed")
        third = postgres_store._fixture_event_digest(completed, *common)

        self.assertEqual(first, second)
        self.assertNotEqual(first, third)

    def test_fixture_events_are_not_enqueued_when_sender_is_disabled(self):
        class FakeCursor:
            def __init__(self):
                self.statements = []

            def execute(self, statement, params=None):
                self.statements.append((statement, params))

            def fetchone(self):
                return None

        class FakeConnection:
            def __init__(self):
                self.cursor_instance = FakeCursor()
                self.committed = False

            def cursor(self):
                return self.cursor_instance

            def commit(self):
                self.committed = True

            def rollback(self):
                raise AssertionError("unexpected rollback")

            def close(self):
                pass

        connection = FakeConnection()
        fixture = {
            "id": "fixture-disabled",
            "title": "Team A vs Team B",
            "teams": ["Team A", "Team B"],
            "status": "Upcoming",
            "match_date": "2026-12-27",
            "match_format": "ODI",
        }
        with patch.dict(os.environ, {"DATABASE_URL": "postgresql://test@localhost/test"}):
            with patch.object(postgres_store, "_connect", return_value=connection):
                self.assertEqual(
                    postgres_store.save_fixtures([fixture], enqueue_webhook=False), 1
                )

        statements = [sql for sql, _ in connection.cursor_instance.statements]
        self.assertFalse(any("INSERT INTO cricket_webhook_outbox" in sql for sql in statements))
        self.assertTrue(any("last_fixture_hash" in sql for sql in statements))
        self.assertTrue(connection.committed)

    def test_termux_mode_requires_local_database_url(self):
        with patch.dict(os.environ, {"CRICKET_STORAGE_REQUIRED": "1"}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "DATABASE_URL_REQUIRED"):
                postgres_store.initialize_database()

    def test_postgres_storage_can_be_disabled_for_legacy_development(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(postgres_store.database_configured())
            self.assertEqual(
                postgres_store.persist_score_and_enqueue(
                    "123", {"id": "123"}, {"status": "LIVE"}, "digest"
                ),
                {"persisted": False, "sequence": 0, "queued": 0},
            )


    def test_enabling_webhook_queues_only_compact_live_score(self):
        class FakeCursor:
            def __init__(self):
                self.statements = []

            def execute(self, statement, params=None):
                self.statements.append((statement, params))

            def fetchone(self):
                # The score was observed while delivery was disabled. It has no
                # corresponding queued/delivered webhook digest yet.
                return (1, "same-live-digest", "same-card-digest", 4, None, None)

        class FakeConnection:
            def __init__(self):
                self.cursor_instance = FakeCursor()
                self.committed = False

            def cursor(self):
                return self.cursor_instance

            def commit(self):
                self.committed = True

            def rollback(self):
                raise AssertionError("unexpected rollback")

            def close(self):
                pass

        connection = FakeConnection()
        score = {
            "status": "LIVE", "runs": 42, "wickets": 1, "overs": "6.2",
            "batting": [{"name": "Batter", "runs": 20}],
        }
        with patch.dict(os.environ, {"DATABASE_URL": "postgresql://test@localhost/test"}):
            with patch.object(postgres_store, "_connect", return_value=connection):
                result = postgres_store.persist_score_and_enqueue(
                    "123", {"id": "123", "teams": ["A", "B"]}, score,
                    "same-live-digest", scorecard_digest="same-card-digest",
                    enqueue_webhook=True,
                )

        statements = [sql for sql, _ in connection.cursor_instance.statements]
        outbox_inserts = [sql for sql in statements if "INSERT INTO cricket_webhook_outbox" in sql]
        self.assertEqual(len(outbox_inserts), 1)
        self.assertEqual(result["queued"], 1)
        self.assertTrue(any("last_webhook_score_hash" in sql for sql in statements))
        self.assertFalse(any("UPDATE cricket_matches SET last_webhook_scorecard_hash" in sql for sql in statements))
        self.assertTrue(connection.committed)

    def test_score_history_persists_when_webhook_delivery_is_disabled(self):
        class FakeCursor:
            def __init__(self):
                self.statements = []
                self.fetchone_calls = 0

            def execute(self, statement, params=None):
                self.statements.append((statement, params))

            def fetchone(self):
                self.fetchone_calls += 1
                return None if self.fetchone_calls == 1 else (0, None, None, 0, None, None)

        class FakeConnection:
            def __init__(self):
                self.cursor_instance = FakeCursor()
                self.committed = False

            def cursor(self):
                return self.cursor_instance

            def commit(self):
                self.committed = True

            def rollback(self):
                raise AssertionError("unexpected rollback")

            def close(self):
                pass

        connection = FakeConnection()
        with patch.dict(os.environ, {"DATABASE_URL": "postgresql://test@localhost/test"}):
            with patch.object(postgres_store, "_connect", return_value=connection):
                result = postgres_store.persist_score_and_enqueue(
                    "123",
                    {"id": "123", "teams": ["A", "B"]},
                    {"status": "LIVE", "runs": 10, "wickets": 1},
                    "score-digest",
                    enqueue_webhook=False,
                )

        statements = [statement for statement, _ in connection.cursor_instance.statements]
        self.assertTrue(result["persisted"])
        self.assertEqual(result["queued"], 0)
        self.assertTrue(connection.committed)
        self.assertTrue(any("INSERT INTO cricket_score_history" in sql for sql in statements))
        self.assertFalse(any("INSERT INTO cricket_webhook_outbox" in sql for sql in statements))


if __name__ == "__main__":
    unittest.main()
