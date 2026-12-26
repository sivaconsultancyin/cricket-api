import os
import unittest
from unittest.mock import patch

from app import postgres_store


class PostgresStoreContractTests(unittest.TestCase):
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

    def test_score_history_persists_when_webhook_delivery_is_disabled(self):
        class FakeCursor:
            def __init__(self):
                self.statements = []
                self.fetchone_calls = 0

            def execute(self, statement, params=None):
                self.statements.append((statement, params))

            def fetchone(self):
                self.fetchone_calls += 1
                return None if self.fetchone_calls == 1 else (0, None, None, 0)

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
