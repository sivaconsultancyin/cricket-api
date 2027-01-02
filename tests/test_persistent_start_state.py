import os
import unittest
from unittest.mock import patch

from app import postgres_store


class PersistentStartStateTests(unittest.TestCase):
    def test_restart_restore_reads_only_started_unfinished_matches(self):
        class FakeCursor:
            def __init__(self):
                self.statement = ""
            def execute(self, statement, params=None):
                self.statement = statement
            def fetchall(self):
                return [("123",), ("456",)]

        class FakeConnection:
            def __init__(self):
                self.cursor_instance = FakeCursor()
            def cursor(self):
                return self.cursor_instance
            def close(self):
                pass

        connection = FakeConnection()
        with patch.dict(os.environ, {"DATABASE_URL": "postgresql://test@localhost/test"}):
            with patch.object(postgres_store, "_connect", return_value=connection):
                result = postgres_store.get_started_match_ids()

        self.assertEqual(result, [123, 456])
        self.assertIn("score_collection_started=TRUE", connection.cursor_instance.statement)
        self.assertIn("cricket_match_results", connection.cursor_instance.statement)
        self.assertIn("started_at", connection.cursor_instance.statement)

    def test_schema_adds_persistent_start_columns_for_existing_termux_databases(self):
        class FakeCursor:
            def __init__(self):
                self.statements = []
            def execute(self, statement, params=None):
                self.statements.append(statement)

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
                self.assertTrue(postgres_store.initialize_database())

        schema = "\\n".join(connection.cursor_instance.statements)
        self.assertIn("ADD COLUMN IF NOT EXISTS score_collection_started", schema)
        self.assertIn("ADD COLUMN IF NOT EXISTS started_at", schema)
        self.assertTrue(connection.committed)


if __name__ == "__main__":
    unittest.main()
