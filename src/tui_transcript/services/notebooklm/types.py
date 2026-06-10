"""Shared shapes for the NotebookLM connector."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class NotebookLMError(RuntimeError):
    """Any connector failure."""


class NotebookLMAuthError(NotebookLMError):
    """Saved session missing or expired — user must re-run the login CLI."""


@dataclass
class NotebookInfo:
    id: str
    title: str


@dataclass
class NotebookSource:
    id: str
    title: str


class NotebookLMClient(Protocol):
    def list_notebooks(self) -> list[NotebookInfo]: ...
    def list_sources(self, notebook_id: str) -> list[NotebookSource]: ...
    def get_source_text(self, notebook_id: str, source_id: str) -> str: ...
    def get_notebook_notes(self, notebook_id: str) -> str: ...  # "" when none
