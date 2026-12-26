import pytest

from app import postgres_store


def test_termux_mode_requires_local_database_url(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("CRICKET_STORAGE_REQUIRED", "1")
    with pytest.raises(RuntimeError, match="DATABASE_URL_REQUIRED"):
        postgres_store.initialize_database()


def test_postgres_storage_can_be_disabled_for_legacy_development(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("CRICKET_STORAGE_REQUIRED", raising=False)
    assert postgres_store.database_configured() is False
    assert postgres_store.persist_score_and_enqueue(
        "123", {"id": "123"}, {"status": "LIVE"}, "digest"
    ) == {"persisted": False, "sequence": 0, "queued": 0}
