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


if __name__ == "__main__":
    unittest.main()
