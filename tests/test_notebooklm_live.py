"""Live NotebookLM smoke test. Requires a saved session:

    uv run --group nblm-auth tui-transcript-nblm login
    uv run pytest -m notebooklm -v
"""

from __future__ import annotations

import pytest

from tui_transcript.services.notebooklm import auth

pytestmark = pytest.mark.notebooklm


@pytest.mark.skipif(not auth.session_exists(), reason="no saved NotebookLM session")
def test_live_list_notebooks_and_read_one_source():
    from tui_transcript.services.notebooklm.real import RealNotebookLMClient

    client = RealNotebookLMClient()
    notebooks = client.list_notebooks()
    assert isinstance(notebooks, list)
    if not notebooks:
        pytest.skip("account has no notebooks")
    sources = client.list_sources(notebooks[0].id)
    if not sources:
        pytest.skip("first notebook has no sources")
    text = client.get_source_text(notebooks[0].id, sources[0].id)
    assert isinstance(text, str)
