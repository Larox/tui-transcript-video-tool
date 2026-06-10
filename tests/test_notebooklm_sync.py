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
