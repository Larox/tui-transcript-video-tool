"""NotebookLM HTTP routes with a fake client injected."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tui_transcript.services.notebooklm import client as nblm_client
from tui_transcript.services.notebooklm.client import FakeNotebookLMClient
from tui_transcript.services.notebooklm.types import NotebookInfo, NotebookSource


@pytest.fixture(autouse=True)
def fake_nblm():
    fake = FakeNotebookLMClient(
        notebooks=[NotebookInfo(id="nb1", title="Redes Neuronales")],
        sources={"nb1": [NotebookSource(id="s1", title="Paper LeNet")]},
        texts={("nb1", "s1"): "convoluciones"},
        notes={},
    )
    nblm_client.set_client(fake)
    yield fake
    nblm_client.set_client(None)


@pytest.fixture()
def client(monkeypatch, tmp_path):
    # Same harness as tests/test_rag_api.py: tmp DB, tmp storage, fake worker.
    from tui_transcript.services.history import HistoryDB
    import tui_transcript.services.rag.storage as rag_storage

    db_path = tmp_path / "h.db"
    monkeypatch.setattr("tui_transcript.services.history.DB_PATH", db_path)
    monkeypatch.setattr(rag_storage, "MATERIA_FILES_ROOT", tmp_path / "files")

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

    from tui_transcript.api.main import app

    db = HistoryDB(db_path)
    db._conn.execute(
        "INSERT INTO collections (name, collection_type, description, created_at, updated_at) "
        "VALUES ('M', 'course', '', '2026-06-10', '2026-06-10')"
    )
    db._conn.commit()
    db.close()

    with TestClient(app) as c:
        yield c
    background.shutdown()


def test_status_reports_shape(client):
    res = client.get("/api/notebooklm/status")
    assert res.status_code == 200
    assert set(res.json()) == {"session_saved", "reachable", "error"}


def test_list_notebooks(client):
    res = client.get("/api/notebooklm/notebooks")
    assert res.status_code == 200
    assert res.json() == [{"id": "nb1", "title": "Redes Neuronales"}]


def test_link_sync_and_unlink_flow(client):
    # link
    res = client.post(
        "/api/materias/1/notebooklm-links", json={"notebook_id": "nb1"}
    )
    assert res.status_code == 201, res.text
    link = res.json()
    assert link["notebook_title"] == "Redes Neuronales"
    assert link["status"] == "linked"

    # duplicate link -> 409
    res = client.post(
        "/api/materias/1/notebooklm-links", json={"notebook_id": "nb1"}
    )
    assert res.status_code == 409

    # list links
    res = client.get("/api/materias/1/notebooklm-links")
    assert res.status_code == 200
    assert len(res.json()) == 1

    # sync -> 202 (job runs on the fake-backed worker)
    res = client.post(f"/api/notebooklm-links/{link['id']}/sync")
    assert res.status_code == 202

    # let the enqueued sync (and the ingest it spawns) finish on the app's
    # event loop before asserting further — also guarantees teardown happens
    # with no in-flight job.
    from tui_transcript.services.rag import background

    client.portal.call(background.drain)

    # the sync materialized the fake notebook source as an imported file
    files = client.get("/api/materias/1/files").json()
    assert any(f["origin"] == "notebooklm" for f in files)

    # unlink succeeds; imported files stay
    res = client.delete(f"/api/materias/1/notebooklm-links/{link['id']}")
    assert res.status_code == 200
    files = client.get("/api/materias/1/files").json()
    assert any(f["origin"] == "notebooklm" for f in files)


def test_link_unknown_notebook_404(client):
    res = client.post(
        "/api/materias/1/notebooklm-links", json={"notebook_id": "nope"}
    )
    assert res.status_code == 404


def test_sync_route_sets_syncing_before_returning(client, monkeypatch):
    from tui_transcript.services.rag import background

    res = client.post("/api/materias/1/notebooklm-links", json={"notebook_id": "nb1"})
    link_id = res.json()["id"]

    enqueued: list[int] = []
    monkeypatch.setattr(background, "enqueue_sync_notebooklm", enqueued.append)
    res = client.post(f"/api/notebooklm-links/{link_id}/sync")
    assert res.status_code == 202
    assert enqueued == [link_id]

    links = client.get("/api/materias/1/notebooklm-links").json()
    assert links[0]["status"] == "syncing"

    # second POST while 'syncing' -> 409
    res = client.post(f"/api/notebooklm-links/{link_id}/sync")
    assert res.status_code == 409
