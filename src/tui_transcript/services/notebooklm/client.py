"""NotebookLM clients. This module is the only place notebooklm-py is imported."""

from __future__ import annotations

from tui_transcript.services.notebooklm.types import (
    NotebookInfo,
    NotebookLMClient,
    NotebookSource,
)

_client: NotebookLMClient | None = None


def get_client() -> NotebookLMClient:
    """Process-wide client. Tests inject a fake via set_client()."""
    global _client
    if _client is None:
        from tui_transcript.services.notebooklm.real import RealNotebookLMClient

        _client = RealNotebookLMClient()
    return _client


def set_client(client: NotebookLMClient | None) -> None:
    global _client
    _client = client


class FakeNotebookLMClient:
    """Dict-backed client for offline tests."""

    def __init__(
        self,
        *,
        notebooks: list[NotebookInfo] | None = None,
        sources: dict[str, list[NotebookSource]] | None = None,
        texts: dict[tuple[str, str], str] | None = None,
        notes: dict[str, str] | None = None,
    ) -> None:
        self.notebooks = list(notebooks) if notebooks is not None else []
        self.sources = dict(sources) if sources is not None else {}
        self.texts = dict(texts) if texts is not None else {}
        self.notes = dict(notes) if notes is not None else {}
        self.fail_with: Exception | None = None

    def _maybe_fail(self) -> None:
        if self.fail_with is not None:
            raise self.fail_with

    def list_notebooks(self) -> list[NotebookInfo]:
        self._maybe_fail()
        return list(self.notebooks)

    def list_sources(self, notebook_id: str) -> list[NotebookSource]:
        self._maybe_fail()
        return list(self.sources.get(notebook_id, []))

    def get_source_text(self, notebook_id: str, source_id: str) -> str:
        self._maybe_fail()
        return self.texts.get((notebook_id, source_id), "")

    def get_notebook_notes(self, notebook_id: str) -> str:
        self._maybe_fail()
        return self.notes.get(notebook_id, "")
