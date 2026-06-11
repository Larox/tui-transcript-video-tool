"""In-process asyncio worker for RAG ingestion.

Single concurrency. The FastAPI app starts this in its lifespan; tests start
it explicitly. On start, every materia_files row stuck in pending/extracting/
embedding is re-enqueued and interrupted notebooklm syncs are marked as error
(recovery from crash/restart).
"""

from __future__ import annotations

import asyncio
import logging

from tui_transcript.services.history import HistoryDB
from tui_transcript.services.rag.embedder import Embedder, OpenAIEmbedder
from tui_transcript.services.rag.ingest import ingest_file, reindex_transcript
from tui_transcript.services.rag.store import (
    SqliteVecStore,
    VectorStore,
)

logger = logging.getLogger(__name__)


_queue: asyncio.Queue | None = None
_task: asyncio.Task | None = None
_db: HistoryDB | None = None
_embedder: Embedder | None = None
_store: VectorStore | None = None


def start(
    *,
    db: HistoryDB | None = None,
    embedder: Embedder | None = None,
    store: VectorStore | None = None,
) -> None:
    """Start the worker. Idempotent."""
    global _queue, _task, _db, _embedder, _store
    if _task is not None and not _task.done():
        return
    _db = db or HistoryDB()
    _embedder = embedder or OpenAIEmbedder()
    _store = store or SqliteVecStore(db=_db)
    _queue = asyncio.Queue()
    _task = asyncio.create_task(_run())
    _recover_stuck_jobs()


def shutdown() -> None:
    """Stop the worker and drop state. Safe to call multiple times."""
    global _queue, _task, _db, _embedder, _store
    if _task is not None and not _task.done():
        _task.cancel()
    _queue = None
    _task = None
    _db = None
    _embedder = None
    _store = None


def get_components() -> tuple[Embedder | None, VectorStore | None]:
    """Return the (embedder, store) the worker was booted with, or (None, None)
    if the worker is down. Used by HTTP routes that want to reuse the same
    embedding stack as the worker (so tests get fakes for free).
    """
    return _embedder, _store


def enqueue_ingest_file(file_id: int) -> None:
    if _queue is None:
        raise RuntimeError("worker not started")
    _queue.put_nowait(("ingest_file", {"file_id": file_id}))


def enqueue_reindex_transcript(video_id: int, collection_id: int) -> None:
    if _queue is None:
        raise RuntimeError("worker not started")
    _queue.put_nowait(
        ("reindex_transcript", {"video_id": video_id, "collection_id": collection_id})
    )


def enqueue_sync_notebooklm(link_id: int) -> None:
    if _queue is None:
        raise RuntimeError("worker not started")
    _queue.put_nowait(("sync_notebooklm", {"link_id": link_id}))


async def drain() -> None:
    """Block until the queue is empty AND the in-flight job finishes. Test helper."""
    if _queue is None:
        return
    await _queue.join()


async def _run() -> None:
    # Local reference: shutdown() nulls the global mid-job; the in-flight
    # iteration must still be able to call task_done() on the real queue.
    q = _queue
    assert q is not None
    while True:
        try:
            kind, kwargs = await q.get()
        except asyncio.CancelledError:
            return
        try:
            await asyncio.to_thread(_dispatch, kind, kwargs)
        except Exception:
            logger.exception("background worker job %s failed", kind)
        finally:
            q.task_done()


def _dispatch(kind: str, kwargs: dict) -> None:
    if kind == "ingest_file":
        ingest_file(db=_db, embedder=_embedder, store=_store, **kwargs)
    elif kind == "reindex_transcript":
        reindex_transcript(db=_db, embedder=_embedder, store=_store, **kwargs)
    elif kind == "sync_notebooklm":
        from tui_transcript.services.notebooklm.client import get_client
        from tui_transcript.services.notebooklm.sync import sync_link

        sync_link(
            db=_db,
            client=get_client(),
            enqueue=enqueue_ingest_file,
            **kwargs,
        )
    else:
        raise RuntimeError(f"unknown job kind: {kind}")


def _recover_stuck_jobs() -> None:
    assert _db is not None
    # 'pending' rows were enqueued in a previous process life and lost with it;
    # extracting/embedding rows were mid-flight. Re-enqueue all three.
    rows = _db._conn.execute(
        "SELECT id FROM materia_files WHERE status IN ('pending', 'extracting', 'embedding')"
    ).fetchall()
    for (file_id,) in rows:
        enqueue_ingest_file(file_id)
    # Links caught mid-sync by a shutdown: either still 'syncing', or already
    # flipped to 'error' by the in-flight job when its enqueue hit the torn-down
    # queue ('worker not started'). Both mean the same thing — interrupted.
    _db._conn.execute(
        "UPDATE notebooklm_links SET status='error', "
        "error_message='Sync interrumpido por reinicio' "
        "WHERE status='syncing' OR (status='error' AND error_message='worker not started')"
    )
    _db._conn.commit()
