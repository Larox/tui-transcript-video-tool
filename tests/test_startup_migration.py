"""Verify legacy env-based output dir is auto-registered when no directories exist."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from tui_transcript.services.history import HistoryDB


@pytest.fixture()
def _tmp_db(tmp_path):
    db_path = tmp_path / "startup.db"
    orig_init = HistoryDB.__init__

    def patched(self, p=db_path):
        orig_init(self, p)

    with patch.object(HistoryDB, "__init__", patched):
        yield db_path


def test_auto_registers_env_dir_when_empty(tmp_path, _tmp_db, monkeypatch):
    legacy = tmp_path / "legacy_output"
    legacy.mkdir()
    monkeypatch.setenv("MARKDOWN_OUTPUT_DIR", str(legacy))
    monkeypatch.setenv("COURSE_NAME", "Old Course")

    from tui_transcript.api.main import auto_register_legacy_output_dir

    auto_register_legacy_output_dir()

    db = HistoryDB()
    try:
        dirs = db.list_directories()
    finally:
        db.close()
    assert len(dirs) == 1
    assert dirs[0]["name"] == "Old Course"
    assert Path(dirs[0]["path"]) == legacy.resolve()


def test_skips_when_directories_already_exist(tmp_path, _tmp_db, monkeypatch):
    existing = tmp_path / "Already"
    existing.mkdir()
    db = HistoryDB()
    try:
        db.register_directory("Already", str(existing.resolve()))
    finally:
        db.close()

    legacy = tmp_path / "legacy"
    legacy.mkdir()
    monkeypatch.setenv("MARKDOWN_OUTPUT_DIR", str(legacy))

    from tui_transcript.api.main import auto_register_legacy_output_dir

    auto_register_legacy_output_dir()

    db = HistoryDB()
    try:
        dirs = db.list_directories()
    finally:
        db.close()
    assert len(dirs) == 1
    assert dirs[0]["name"] == "Already"


def test_skips_when_env_dir_does_not_exist(tmp_path, _tmp_db, monkeypatch):
    monkeypatch.setenv("MARKDOWN_OUTPUT_DIR", str(tmp_path / "nope"))

    from tui_transcript.api.main import auto_register_legacy_output_dir

    auto_register_legacy_output_dir()

    db = HistoryDB()
    try:
        dirs = db.list_directories()
    finally:
        db.close()
    assert dirs == []


# ---------------------------------------------------------------------------
# Universal-ingestion schema tests (2026-06-10)
# ---------------------------------------------------------------------------

import sqlite3  # noqa: E402


def _cols(db: HistoryDB, table: str) -> set[str]:
    return {r[1] for r in db._conn.execute(f"PRAGMA table_info({table})").fetchall()}


def test_fresh_db_has_universal_ingestion_columns(tmp_path):
    db = HistoryDB(tmp_path / "fresh.db")
    try:
        assert "section_label" in _cols(db, "rag_chunk_meta")
        assert {"origin", "notebooklm_source_id", "stale"} <= _cols(db, "materia_files")
        tables = {
            r[0]
            for r in db._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "notebooklm_links" in tables
    finally:
        db.close()


def test_old_db_gains_universal_ingestion_columns(tmp_path):
    """Simulate a pre-2026-06 database: old-shape rag tables, then open HistoryDB."""
    path = tmp_path / "old.db"
    conn = sqlite3.connect(str(path))
    conn.executescript("""
        CREATE TABLE materia_files (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            collection_id   INTEGER NOT NULL,
            filename        TEXT NOT NULL,
            storage_path    TEXT NOT NULL,
            mime_type       TEXT NOT NULL,
            size_bytes      INTEGER NOT NULL,
            status          TEXT NOT NULL,
            error_message   TEXT,
            uploaded_at     TEXT NOT NULL,
            indexed_at      TEXT
        );
        CREATE TABLE rag_chunk_meta (
            rowid           INTEGER PRIMARY KEY,
            collection_id   INTEGER NOT NULL,
            source_type     TEXT NOT NULL,
            source_id       TEXT NOT NULL,
            chunk_index     INTEGER NOT NULL,
            text            TEXT NOT NULL,
            page_number     INTEGER,
            embedding_model TEXT NOT NULL,
            UNIQUE(source_type, source_id, chunk_index, embedding_model)
        );
    """)
    conn.execute(
        "INSERT INTO materia_files (collection_id, filename, storage_path, mime_type, "
        "size_bytes, status, uploaded_at) VALUES (1, 'a.pdf', '/x/a.pdf', "
        "'application/pdf', 10, 'indexed', '2026-01-01')"
    )
    conn.commit()
    conn.close()

    db = HistoryDB(path)
    try:
        assert "section_label" in _cols(db, "rag_chunk_meta")
        assert {"origin", "notebooklm_source_id", "stale"} <= _cols(db, "materia_files")
        row = db._conn.execute(
            "SELECT origin, stale FROM materia_files WHERE filename='a.pdf'"
        ).fetchone()
        assert row == ("upload", 0)
    finally:
        db.close()


def test_migration_is_idempotent_for_new_tables(tmp_path):
    path = tmp_path / "idem.db"
    HistoryDB(path).close()
    db = HistoryDB(path)  # second open must not raise
    try:
        assert "notebooklm_links" in {
            r[0]
            for r in db._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    finally:
        db.close()


def test_historydb_default_path_is_late_bound(tmp_path, monkeypatch):
    """Monkeypatching DB_PATH must redirect no-arg HistoryDB() — guards test isolation."""
    import tui_transcript.services.history as history

    patched = tmp_path / "redirected.db"
    monkeypatch.setattr(history, "DB_PATH", patched)
    db = HistoryDB()
    try:
        assert patched.exists()
    finally:
        db.close()
