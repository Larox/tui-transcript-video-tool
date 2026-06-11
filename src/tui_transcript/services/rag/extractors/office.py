"""Office/Markdown/plain-text extraction via markitdown.

One converter covers pptx/docx/xlsx/md/txt. Output markdown is split into
sections on slide markers (pptx) or top-level headings, giving citations a
section_label ('Slide 4', heading text). PDFs intentionally stay on pdf.py.
"""

from __future__ import annotations

import re
from pathlib import Path

from tui_transcript.services.rag.chunker import ExtractedSection

_SLIDE_RE = re.compile(r"<!--\s*[Ss]lide number:\s*(\d+)\s*-->")
_HEADING_RE = re.compile(r"^#{1,2}\s+(.+)$", re.MULTILINE)
_MAX_LABEL = 60

_converter = None


def _get_converter():
    global _converter
    if _converter is None:
        from markitdown import MarkItDown

        _converter = MarkItDown(enable_plugins=False)
    return _converter


def extract_office(path: Path) -> list[ExtractedSection]:
    result = _get_converter().convert(str(path))
    markdown = (result.text_content or "").strip()
    if not markdown:
        return []
    return split_markdown(markdown)


def split_markdown(markdown: str) -> list[ExtractedSection]:
    """Pure function: markdown string -> labeled sections."""
    sections = _split_on_slides(markdown)
    if sections:
        return sections
    sections = _split_on_headings(markdown)
    if sections:
        return sections
    return [ExtractedSection(text=markdown)]


def _split_on_slides(md: str) -> list[ExtractedSection]:
    matches = list(_SLIDE_RE.finditer(md))
    if not matches:
        return []
    out: list[ExtractedSection] = []
    preamble = md[: matches[0].start()].strip()
    if preamble:
        out.append(ExtractedSection(text=preamble))
    for i, m in enumerate(matches):
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(md)
        text = md[start:end].strip()
        if text:
            out.append(
                ExtractedSection(text=text, section_label=f"Slide {m.group(1)}")
            )
    return out


def _split_on_headings(md: str) -> list[ExtractedSection]:
    matches = list(_HEADING_RE.finditer(md))
    if not matches:
        return []
    out: list[ExtractedSection] = []
    preamble = md[: matches[0].start()].strip()
    if preamble:
        out.append(ExtractedSection(text=preamble))
    for i, m in enumerate(matches):
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(md)
        text = md[start:end].strip()
        if text:
            label = m.group(1).strip()[:_MAX_LABEL]
            out.append(ExtractedSection(text=text, section_label=label))
    return out
