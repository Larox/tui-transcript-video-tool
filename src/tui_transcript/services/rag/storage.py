"""Filesystem layout for materia files. Shared by upload routes and connectors."""

from __future__ import annotations

from pathlib import Path

MATERIA_FILES_ROOT = Path.home() / ".tui_transcript" / "materia_files"


def materia_dir(collection_id: int) -> Path:
    import tui_transcript.services.rag.storage as storage  # late, for monkeypatching

    d = storage.MATERIA_FILES_ROOT / str(collection_id)
    d.mkdir(parents=True, exist_ok=True)
    return d
