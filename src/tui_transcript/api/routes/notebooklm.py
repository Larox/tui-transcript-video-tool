"""NotebookLM link management. Read path goes through the injected client."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException

from tui_transcript.api.schemas import (
    NotebookEntry,
    NotebookLMLinkCreate,
    NotebookLMLinkEntry,
    NotebookLMStatus,
)
from tui_transcript.services.history import HistoryDB
from tui_transcript.services.notebooklm import auth
from tui_transcript.services.notebooklm.client import get_client
from tui_transcript.services.notebooklm.types import NotebookLMError
from tui_transcript.services.rag import background

router = APIRouter(tags=["notebooklm"])

_LINK_COLS = (
    "id, collection_id, notebook_id, notebook_title, status, "
    "error_message, last_synced_at, created_at"
)


def _row_to_link(r) -> NotebookLMLinkEntry:
    return NotebookLMLinkEntry(
        id=r[0],
        collection_id=r[1],
        notebook_id=r[2],
        notebook_title=r[3],
        status=r[4],
        error_message=r[5],
        last_synced_at=r[6],
        created_at=r[7],
    )


@router.get("/notebooklm/status", response_model=NotebookLMStatus)
def status() -> NotebookLMStatus:
    session_saved = auth.session_exists()
    if not session_saved:
        return NotebookLMStatus(session_saved=False, reachable=False, error=None)
    try:
        get_client().list_notebooks()
        return NotebookLMStatus(session_saved=True, reachable=True, error=None)
    except Exception as exc:
        return NotebookLMStatus(session_saved=True, reachable=False, error=str(exc))


@router.get("/notebooklm/notebooks", response_model=list[NotebookEntry])
def list_notebooks() -> list[NotebookEntry]:
    try:
        return [
            NotebookEntry(id=n.id, title=n.title) for n in get_client().list_notebooks()
        ]
    except NotebookLMError as exc:
        raise HTTPException(503, str(exc))


@router.get(
    "/materias/{collection_id}/notebooklm-links",
    response_model=list[NotebookLMLinkEntry],
)
def list_links(collection_id: int) -> list[NotebookLMLinkEntry]:
    db = HistoryDB()
    try:
        rows = db._conn.execute(
            f"SELECT {_LINK_COLS} FROM notebooklm_links WHERE collection_id=? "
            "ORDER BY created_at",
            (collection_id,),
        ).fetchall()
        return [_row_to_link(r) for r in rows]
    finally:
        db.close()


@router.post(
    "/materias/{collection_id}/notebooklm-links",
    response_model=NotebookLMLinkEntry,
    status_code=201,
)
def create_link(collection_id: int, body: NotebookLMLinkCreate) -> NotebookLMLinkEntry:
    db = HistoryDB()
    try:
        if db._conn.execute(
            "SELECT 1 FROM collections WHERE id=?", (collection_id,)
        ).fetchone() is None:
            raise HTTPException(404, f"Collection {collection_id} not found")
        try:
            notebooks = {n.id: n for n in get_client().list_notebooks()}
        except NotebookLMError as exc:
            raise HTTPException(503, str(exc))
        nb = notebooks.get(body.notebook_id)
        if nb is None:
            raise HTTPException(404, f"Notebook {body.notebook_id} not found")
        try:
            cur = db._conn.execute(
                "INSERT INTO notebooklm_links "
                "(collection_id, notebook_id, notebook_title, status, created_at) "
                "VALUES (?, ?, ?, 'linked', ?)",
                (
                    collection_id,
                    nb.id,
                    nb.title,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(409, "Notebook ya vinculado a esta materia")
        db._conn.commit()
        row = db._conn.execute(
            f"SELECT {_LINK_COLS} FROM notebooklm_links WHERE id=?",
            (cur.lastrowid,),
        ).fetchone()
        return _row_to_link(row)
    finally:
        db.close()


@router.delete("/materias/{collection_id}/notebooklm-links/{link_id}")
def delete_link(collection_id: int, link_id: int) -> dict:
    """Unlink only — imported files stay (user deletes them individually)."""
    db = HistoryDB()
    try:
        cur = db._conn.execute(
            "DELETE FROM notebooklm_links WHERE id=? AND collection_id=?",
            (link_id, collection_id),
        )
        db._conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(404, f"Link {link_id} not in materia {collection_id}")
        return {"ok": True}
    finally:
        db.close()


@router.post("/notebooklm-links/{link_id}/sync", status_code=202)
def sync_link_route(link_id: int) -> dict:
    db = HistoryDB()
    try:
        row = db._conn.execute(
            "SELECT status FROM notebooklm_links WHERE id=?", (link_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(404, f"Link {link_id} not found")
        if row[0] == "syncing":
            raise HTTPException(409, "Sync ya en curso")
        # Flip to 'syncing' before enqueueing so (a) the UI's first refetch
        # already sees it and starts polling, and (b) a second POST in the
        # enqueue window 409s instead of double-enqueueing.
        db._conn.execute(
            "UPDATE notebooklm_links SET status='syncing', error_message=NULL WHERE id=?",
            (link_id,),
        )
        db._conn.commit()
        try:
            background.enqueue_sync_notebooklm(link_id)
        except RuntimeError as exc:
            db._conn.execute(
                "UPDATE notebooklm_links SET status='error', error_message=? WHERE id=?",
                (str(exc), link_id),
            )
            db._conn.commit()
            raise HTTPException(503, "Worker no disponible; reintenta")
        return {"ok": True}
    finally:
        db.close()
