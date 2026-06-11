"""Materia files routes + /rag/search."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(monkeypatch, tmp_path):
    # Force HistoryDB and the materia_files storage root into tmp_path.
    from tui_transcript.services.history import HistoryDB
    import tui_transcript.services.rag.storage as rag_storage

    db_path = tmp_path / "h.db"
    monkeypatch.setattr(
        "tui_transcript.services.history.DB_PATH", db_path
    )
    monkeypatch.setattr(rag_storage, "MATERIA_FILES_ROOT", tmp_path / "files")

    # Use FakeEmbedder + FakeVectorStore for the worker. Patch the start()
    # function so the FastAPI lifespan boots the worker with fakes inside
    # the running event loop (we can't call asyncio.create_task from the
    # main test thread because there's no loop there).
    from tui_transcript.services.rag import background
    from tui_transcript.services.rag.embedder import FakeEmbedder
    from tui_transcript.services.rag.store import FakeVectorStore

    background.shutdown()

    real_start = background.start

    def fake_start(*, db=None, embedder=None, store=None):
        real_start(
            db=db,
            embedder=embedder or FakeEmbedder(),
            store=store or FakeVectorStore(),
        )

    monkeypatch.setattr(background, "start", fake_start)

    # Build app AFTER patches so lifespan picks them up.
    from tui_transcript.api.main import app

    # Seed a collection.
    db = HistoryDB(db_path)
    db._conn.execute(
        "INSERT INTO collections (name, collection_type, description, created_at, updated_at) "
        "VALUES ('M', 'course', '', '2026-05-09', '2026-05-09')"
    )
    db._conn.commit()
    db.close()

    with TestClient(app) as c:
        yield c
    background.shutdown()


def test_upload_lists_then_deletes(client) -> None:
    pdf = Path(__file__).parent / "fixtures" / "two_pages.pdf"
    with open(pdf, "rb") as fh:
        r = client.post(
            "/api/materias/1/files",
            files={"file": ("two_pages.pdf", fh, "application/pdf")},
        )
    assert r.status_code == 201, r.text
    fid = r.json()["id"]

    listing = client.get("/api/materias/1/files").json()
    assert any(f["id"] == fid for f in listing)

    deleted = client.delete(f"/api/materias/1/files/{fid}")
    assert deleted.status_code == 200

    listing2 = client.get("/api/materias/1/files").json()
    assert all(f["id"] != fid for f in listing2)


def test_rag_search_returns_hits_after_ingest(client) -> None:
    import time
    pdf = Path(__file__).parent / "fixtures" / "two_pages.pdf"
    with open(pdf, "rb") as fh:
        upload = client.post(
            "/api/materias/1/files",
            files={"file": ("two_pages.pdf", fh, "application/pdf")},
        )
    fid = upload.json()["id"]

    # Drain the worker by polling the file's status until it leaves the
    # pending/extracting/embedding states. The worker runs on the lifespan
    # event loop (in the TestClient's worker thread); calling drain() from
    # this thread would cross loops.
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        listing = client.get("/api/materias/1/files").json()
        match = next((f for f in listing if f["id"] == fid), None)
        if match and match["status"] in ("indexed", "error"):
            break
        time.sleep(0.1)
    assert match is not None and match["status"] == "indexed", match

    r = client.post(
        "/api/rag/search",
        json={"query": "redes neuronales", "collection_id": 1, "k": 4},
    )
    assert r.status_code == 200
    hits = r.json()
    assert len(hits) >= 1
    assert hits[0]["collection_id"] == 1


def test_reindex_endpoint(client) -> None:
    r = client.post("/api/materias/1/reindex")
    assert r.status_code == 202


def test_upload_markdown_is_accepted(client) -> None:
    res = client.post(
        "/api/materias/1/files",
        files={"file": ("notas.md", b"# Tema\nhola", "text/markdown")},
    )
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["origin"] == "upload"
    assert body["stale"] is False


def test_upload_unsupported_type_is_rejected(client) -> None:
    res = client.post(
        "/api/materias/1/files",
        files={"file": ("virus.exe", b"MZ", "application/octet-stream")},
    )
    assert res.status_code == 415


def test_upload_mime_is_derived_from_extension(client) -> None:
    # Browsers often send octet-stream for .md — extension must win.
    res = client.post(
        "/api/materias/1/files",
        files={"file": ("notas.md", b"# T\nx", "application/octet-stream")},
    )
    assert res.status_code == 201, res.text
    assert res.json()["mime_type"] == "text/markdown"
