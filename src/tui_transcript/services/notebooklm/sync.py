"""Sync one notebooklm_links row: materialize sources as files, enqueue ingestion.

Idempotent: rows upsert by (collection_id, notebooklm_source_id); ingest_file
re-deletes chunks before re-embedding. Sources gone upstream get stale=1.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Callable

from tui_transcript.services.history import HistoryDB
from tui_transcript.services.notebooklm.types import NotebookLMClient
from tui_transcript.services.rag.storage import materia_dir

logger = logging.getLogger(__name__)


def sync_link(
    *,
    link_id: int,
    db: HistoryDB,
    client: NotebookLMClient,
    enqueue: Callable[[int], None],
) -> None:
    conn = db._conn
    link = conn.execute(
        "SELECT collection_id, notebook_id, notebook_title FROM notebooklm_links WHERE id=?",
        (link_id,),
    ).fetchone()
    if link is None:
        raise RuntimeError(f"notebooklm_links id {link_id} not found")
    collection_id, notebook_id, notebook_title = link

    conn.execute(
        "UPDATE notebooklm_links SET status='syncing', error_message=NULL WHERE id=?",
        (link_id,),
    )
    conn.commit()
    try:
        sources = client.list_sources(notebook_id)
        seen: set[str] = set()
        for src in sources:
            text = client.get_source_text(notebook_id, src.id)
            if not text.strip():
                continue
            fid = _materialize(
                db,
                collection_id=collection_id,
                notebooklm_source_id=src.id,
                # Spec citation format is "NotebookLM: <notebook> / <source title>"
                # and retrieval uses materia_files.filename as the label.
                display_name=f"{notebook_title} / {src.title}",
                notebook_title=notebook_title,
                body=text,
            )
            seen.add(src.id)
            enqueue(fid)

        notes = client.get_notebook_notes(notebook_id)
        if notes.strip():
            notes_sid = f"notes-{notebook_id}"
            fid = _materialize(
                db,
                collection_id=collection_id,
                notebooklm_source_id=notes_sid,
                display_name=f"{notebook_title} — Notas",
                notebook_title=notebook_title,
                body=notes,
            )
            seen.add(notes_sid)
            enqueue(fid)

        # Anything previously imported but missing now -> stale. Two deliberate
        # limitations: (a) only safe when this materia has exactly one linked
        # notebook (else another notebook's imports would be wrongly flagged);
        # (b) when `seen` is empty (notebook emptied upstream or all sources
        # empty) we skip flagging entirely rather than stale-ing everything —
        # old imports stay queryable; deletion is always manual.
        n_links = conn.execute(
            "SELECT COUNT(*) FROM notebooklm_links WHERE collection_id=?",
            (collection_id,),
        ).fetchone()[0]
        if seen and n_links == 1:
            placeholders = ",".join("?" for _ in seen)
            conn.execute(
                f"UPDATE materia_files SET stale=1 "
                f"WHERE collection_id=? AND origin='notebooklm' "
                f"AND notebooklm_source_id NOT IN ({placeholders})",
                (collection_id, *seen),
            )
        conn.execute(
            "UPDATE notebooklm_links SET status='linked', last_synced_at=? WHERE id=?",
            (datetime.now(timezone.utc).isoformat(), link_id),
        )
        conn.commit()
    except Exception as exc:
        logger.exception("notebooklm sync failed for link_id=%s", link_id)
        conn.execute(
            "UPDATE notebooklm_links SET status='error', error_message=? WHERE id=?",
            (str(exc), link_id),
        )
        conn.commit()


def _materialize(
    db: HistoryDB,
    *,
    collection_id: int,
    notebooklm_source_id: str,
    display_name: str,
    notebook_title: str,
    body: str,
) -> int:
    """Write the markdown file and upsert its materia_files row. Returns file id."""
    path = materia_dir(collection_id) / f"nblm-{notebooklm_source_id}.md"
    content = (
        "---\n"
        f"title: {display_name}\n"
        f"notebook: {notebook_title}\n"
        f"fetched_at: {datetime.now(timezone.utc).isoformat()}\n"
        "---\n\n"
        f"{body}\n"
    )
    path.write_text(content, encoding="utf-8")

    conn = db._conn
    now = datetime.now(timezone.utc).isoformat()
    row = conn.execute(
        "SELECT id FROM materia_files WHERE collection_id=? AND notebooklm_source_id=?",
        (collection_id, notebooklm_source_id),
    ).fetchone()
    if row is not None:
        fid = row[0]
        conn.execute(
            "UPDATE materia_files SET filename=?, storage_path=?, size_bytes=?, "
            "status='pending', error_message=NULL, stale=0, uploaded_at=? WHERE id=?",
            (display_name, str(path), len(content.encode()), now, fid),
        )
    else:
        cur = conn.execute(
            "INSERT INTO materia_files "
            "(collection_id, filename, storage_path, mime_type, size_bytes, status, "
            "uploaded_at, origin, notebooklm_source_id) "
            "VALUES (?, ?, ?, 'text/markdown', ?, 'pending', ?, 'notebooklm', ?)",
            (
                collection_id,
                display_name,
                str(path),
                len(content.encode()),
                now,
                notebooklm_source_id,
            ),
        )
        fid = cur.lastrowid
    conn.commit()
    return fid
