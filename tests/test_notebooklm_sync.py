"""NotebookLM connector: types, fake client, auth/session state."""

from __future__ import annotations

import pytest

from tui_transcript.services.notebooklm.auth import session_exists, storage_state_path
from tui_transcript.services.notebooklm.client import FakeNotebookLMClient
from tui_transcript.services.notebooklm.types import (
    NotebookInfo,
    NotebookLMAuthError,
    NotebookSource,
)


def _fake() -> FakeNotebookLMClient:
    return FakeNotebookLMClient(
        notebooks=[NotebookInfo(id="nb1", title="Redes Neuronales")],
        sources={
            "nb1": [
                NotebookSource(id="s1", title="Paper LeNet"),
                NotebookSource(id="s2", title="Apuntes tutor"),
            ]
        },
        texts={("nb1", "s1"): "convoluciones y pooling", ("nb1", "s2"): "descenso de gradiente"},
        notes={"nb1": "Resumen generado por NotebookLM"},
    )


def test_fake_client_lists_and_fetches() -> None:
    c = _fake()
    assert [n.title for n in c.list_notebooks()] == ["Redes Neuronales"]
    assert [s.id for s in c.list_sources("nb1")] == ["s1", "s2"]
    assert c.get_source_text("nb1", "s1") == "convoluciones y pooling"
    assert c.get_notebook_notes("nb1") == "Resumen generado por NotebookLM"


def test_fake_client_raises_when_configured_to_fail() -> None:
    c = _fake()
    c.fail_with = NotebookLMAuthError("session expired")
    with pytest.raises(NotebookLMAuthError):
        c.list_notebooks()


def test_session_exists_reflects_storage_state(tmp_path, monkeypatch) -> None:
    import tui_transcript.services.notebooklm.auth as auth

    monkeypatch.setattr(auth, "SESSION_DIR", tmp_path)
    assert session_exists() is False
    storage_state_path().write_text("{}")
    assert session_exists() is True


from tui_transcript.services.notebooklm.sync import sync_link


def _seed_collection(db) -> int:
    db._conn.execute(
        "INSERT INTO collections (name, collection_type, description, created_at, updated_at) "
        "VALUES ('Redes', 'course', '', '2026-06-10', '2026-06-10')"
    )
    db._conn.commit()
    return db._conn.execute("SELECT id FROM collections").fetchone()[0]


def _seed_link(db, cid: int, notebook_id: str = "nb1") -> int:
    cur = db._conn.execute(
        "INSERT INTO notebooklm_links "
        "(collection_id, notebook_id, notebook_title, status, created_at) "
        "VALUES (?, ?, 'Redes Neuronales', 'linked', '2026-06-10')",
        (cid, notebook_id),
    )
    db._conn.commit()
    return cur.lastrowid


@pytest.fixture()
def storage_root(tmp_path, monkeypatch):
    import tui_transcript.services.rag.storage as storage

    monkeypatch.setattr(storage, "MATERIA_FILES_ROOT", tmp_path / "materia_files")
    return tmp_path / "materia_files"


def _file_rows(db, cid):
    return db._conn.execute(
        "SELECT filename, origin, notebooklm_source_id, status, stale "
        "FROM materia_files WHERE collection_id=? ORDER BY notebooklm_source_id",
        (cid,),
    ).fetchall()


def test_sync_imports_sources_and_notes(db, storage_root):
    cid = _seed_collection(db)
    link_id = _seed_link(db, cid)
    enqueued: list[int] = []
    sync_link(link_id=link_id, db=db, client=_fake(), enqueue=enqueued.append)

    rows = _file_rows(db, cid)
    assert len(rows) == 3  # s1, s2, notes
    by_sid = {r[2]: r for r in rows}
    assert by_sid["s1"][0] == "Redes Neuronales / Paper LeNet"
    assert by_sid["s1"][1] == "notebooklm"
    assert by_sid["s1"][3] == "pending"
    assert by_sid["notes-nb1"][0] == "Redes Neuronales — Notas"
    assert len(enqueued) == 3

    link = db._conn.execute(
        "SELECT status, last_synced_at FROM notebooklm_links WHERE id=?", (link_id,)
    ).fetchone()
    assert link[0] == "linked"
    assert link[1] is not None

    # files were materialized on disk with front matter
    paths = db._conn.execute(
        "SELECT storage_path FROM materia_files WHERE collection_id=?", (cid,)
    ).fetchall()
    for (p,) in paths:
        content = open(p, encoding="utf-8").read()
        assert content.startswith("---\n")


def test_sync_is_idempotent_and_updates_content(db, storage_root):
    cid = _seed_collection(db)
    link_id = _seed_link(db, cid)
    client = _fake()
    sync_link(link_id=link_id, db=db, client=client, enqueue=lambda _: None)
    n1 = len(_file_rows(db, cid))
    client.texts[("nb1", "s1")] = "contenido actualizado"
    sync_link(link_id=link_id, db=db, client=client, enqueue=lambda _: None)
    rows = _file_rows(db, cid)
    assert len(rows) == n1  # upsert, no duplicates
    path = db._conn.execute(
        "SELECT storage_path FROM materia_files WHERE notebooklm_source_id='s1'"
    ).fetchone()[0]
    assert "contenido actualizado" in open(path, encoding="utf-8").read()


def test_sync_flags_removed_sources_as_stale(db, storage_root):
    cid = _seed_collection(db)
    link_id = _seed_link(db, cid)
    client = _fake()
    sync_link(link_id=link_id, db=db, client=client, enqueue=lambda _: None)
    client.sources["nb1"] = [s for s in client.sources["nb1"] if s.id != "s2"]
    del client.texts[("nb1", "s2")]
    sync_link(link_id=link_id, db=db, client=client, enqueue=lambda _: None)
    by_sid = {r[2]: r for r in _file_rows(db, cid)}
    assert by_sid["s2"][4] == 1      # stale
    assert by_sid["s1"][4] == 0


def test_sync_failure_sets_link_error_state(db, storage_root):
    cid = _seed_collection(db)
    link_id = _seed_link(db, cid)
    client = _fake()
    client.fail_with = NotebookLMAuthError("session expired")
    sync_link(link_id=link_id, db=db, client=client, enqueue=lambda _: None)
    link = db._conn.execute(
        "SELECT status, error_message FROM notebooklm_links WHERE id=?", (link_id,)
    ).fetchone()
    assert link[0] == "error"
    assert "session expired" in link[1]


def test_sync_skips_stale_flagging_when_notebook_emptied(db, storage_root):
    cid = _seed_collection(db)
    link_id = _seed_link(db, cid)
    client = _fake()
    sync_link(link_id=link_id, db=db, client=client, enqueue=lambda _: None)
    client.sources["nb1"] = []
    client.texts.clear()
    client.notes.clear()
    sync_link(link_id=link_id, db=db, client=client, enqueue=lambda _: None)
    rows = _file_rows(db, cid)
    assert rows, "old imports must remain"
    assert all(r[4] == 0 for r in rows)  # nothing stale-flagged


def test_sync_skips_stale_flagging_with_multiple_links(db, storage_root):
    cid = _seed_collection(db)
    link_id = _seed_link(db, cid)
    _seed_link(db, cid, notebook_id="nb2")
    client = _fake()
    sync_link(link_id=link_id, db=db, client=client, enqueue=lambda _: None)
    client.sources["nb1"] = [s for s in client.sources["nb1"] if s.id != "s2"]
    del client.texts[("nb1", "s2")]
    sync_link(link_id=link_id, db=db, client=client, enqueue=lambda _: None)
    by_sid = {r[2]: r for r in _file_rows(db, cid)}
    assert by_sid["s2"][4] == 0  # NOT flagged: two links -> detection skipped


def test_real_client_requires_session(tmp_path, monkeypatch) -> None:
    import tui_transcript.services.notebooklm.auth as auth_mod
    from tui_transcript.services.notebooklm.real import RealNotebookLMClient
    from tui_transcript.services.notebooklm.types import NotebookLMAuthError

    monkeypatch.setattr(auth_mod, "SESSION_DIR", tmp_path)  # no session file here
    with pytest.raises(NotebookLMAuthError):
        RealNotebookLMClient()
