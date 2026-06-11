"""Real notebooklm-py adapter. Unofficial API — keep every import lazy and
wrap every failure in NotebookLMError/NotebookLMAuthError so callers never
see notebooklm-py exception types.

notebooklm-py (0.7.x) is fully **async**: the canonical entry point is
``NotebookLMClient.from_storage(path)`` used as an ``async with`` context
manager, exposing namespaced sub-clients (``notebooks``, ``sources``,
``notes``). Our Protocol is synchronous, so each method bridges to async via
``asyncio.run()``.

Why ``asyncio.run`` per call is safe here: the sync orchestration (``sync.py``)
is invoked by the background worker through ``asyncio.to_thread`` (see
``rag/background.py``), so these methods execute on a worker thread that has no
running event loop. ``asyncio.run`` therefore never collides with an active
loop. Caveat: one client is opened/closed per call (a fresh token fetch each
time) rather than reused across a sync run — correct and simple, but not the
cheapest. A single sync pass opens a handful of clients; fine for our volume.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Awaitable, TypeVar

from tui_transcript.services.notebooklm import auth
from tui_transcript.services.notebooklm.types import (
    NotebookInfo,
    NotebookLMAuthError,
    NotebookLMError,
    NotebookSource,
)

if TYPE_CHECKING:  # import only for type checkers; never at runtime/import time
    from pathlib import Path

_T = TypeVar("_T")


class RealNotebookLMClient:
    """Synchronous wrapper over the async notebooklm-py client.

    Construction validates that a saved session exists and that notebooklm-py
    is importable. Per-call, it opens ``NotebookLMClient.from_storage`` against
    that session file. Any notebooklm-py exception is mapped to our error
    hierarchy via :meth:`_wrap`.
    """

    def __init__(self) -> None:
        if not auth.session_exists():
            raise NotebookLMAuthError(
                "Sin sesión de NotebookLM. Ejecuta: "
                "uv run --group nblm-auth tui-transcript-nblm login"
            )
        self._storage_path: Path = auth.storage_state_path()
        try:
            # Lazy import: importing notebooklm pulls in httpx etc.; we keep it
            # out of module import so `import real` stays cheap and offline.
            import notebooklm  # noqa: F401
        except Exception as exc:  # pragma: no cover - import failure is environmental
            raise NotebookLMError(
                f"No se pudo iniciar notebooklm-py: {exc}"
            ) from exc

    # -- Protocol methods -------------------------------------------------

    def list_notebooks(self) -> list[NotebookInfo]:
        try:
            return self._run(self._list_notebooks())
        except Exception as exc:
            raise self._wrap(exc) from exc

    def list_sources(self, notebook_id: str) -> list[NotebookSource]:
        try:
            return self._run(self._list_sources(notebook_id))
        except Exception as exc:
            raise self._wrap(exc) from exc

    def get_source_text(self, notebook_id: str, source_id: str) -> str:
        try:
            return self._run(self._get_source_text(notebook_id, source_id))
        except Exception as exc:
            raise self._wrap(exc) from exc

    def get_notebook_notes(self, notebook_id: str) -> str:
        try:
            return self._run(self._get_notebook_notes(notebook_id))
        except Exception as exc:
            raise self._wrap(exc) from exc

    # -- Async implementations (one client per call) ----------------------

    async def _list_notebooks(self) -> list[NotebookInfo]:
        import notebooklm

        async with notebooklm.NotebookLMClient.from_storage(
            str(self._storage_path)
        ) as client:
            notebooks = await client.notebooks.list()
        return [NotebookInfo(id=nb.id, title=nb.title or "") for nb in notebooks]

    async def _list_sources(self, notebook_id: str) -> list[NotebookSource]:
        import notebooklm

        async with notebooklm.NotebookLMClient.from_storage(
            str(self._storage_path)
        ) as client:
            sources = await client.sources.list(notebook_id)
        # Source.title is `str | None`; fall back to "" so downstream display
        # ("<notebook> / <title>") never renders "None".
        return [
            NotebookSource(id=src.id, title=src.title or "") for src in sources
        ]

    async def _get_source_text(self, notebook_id: str, source_id: str) -> str:
        import notebooklm

        async with notebooklm.NotebookLMClient.from_storage(
            str(self._storage_path)
        ) as client:
            fulltext = await client.sources.get_fulltext(notebook_id, source_id)
        # SourceFulltext.content carries the indexed/extracted text.
        return fulltext.content or ""

    async def _get_notebook_notes(self, notebook_id: str) -> str:
        import notebooklm

        async with notebooklm.NotebookLMClient.from_storage(
            str(self._storage_path)
        ) as client:
            notes = await client.notes.list(notebook_id)
        # Concatenate every saved note (title + body). Empty -> "" per Protocol.
        chunks: list[str] = []
        for note in notes:
            title = (note.title or "").strip()
            content = (note.content or "").strip()
            if title and content:
                chunks.append(f"# {title}\n\n{content}")
            elif content:
                chunks.append(content)
            elif title:
                chunks.append(f"# {title}")
        return "\n\n".join(chunks)

    # -- helpers ----------------------------------------------------------

    @staticmethod
    def _run(coro: Awaitable[_T]) -> _T:
        import asyncio

        # Safe: callers run us inside asyncio.to_thread (no loop on this thread).
        return asyncio.run(coro)  # type: ignore[arg-type]

    @staticmethod
    def _wrap(exc: Exception) -> NotebookLMError:
        if isinstance(exc, NotebookLMError):
            return exc
        # Prefer the library's own auth-error class when present, then fall back
        # to a message sniff (unofficial lib; class names may drift).
        auth_exc_type: Any = None
        try:
            import notebooklm

            auth_exc_type = getattr(notebooklm, "AuthError", None)
        except Exception:  # pragma: no cover - import already validated in __init__
            auth_exc_type = None
        msg = str(exc) or exc.__class__.__name__
        if auth_exc_type is not None and isinstance(exc, auth_exc_type):
            return NotebookLMAuthError(msg)
        lowered = msg.lower()
        if "auth" in lowered or "login" in lowered or "401" in lowered:
            return NotebookLMAuthError(msg)
        return NotebookLMError(msg)
