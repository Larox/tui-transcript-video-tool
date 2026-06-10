"""Office/Markdown extractor: pure splitter tests (offline, no fixtures needed)."""

from __future__ import annotations

from tui_transcript.services.rag.extractors.office import split_markdown

SLIDES_MD = """\
<!-- Slide number: 1 -->
# Neural networks
Perceptrons and activation functions.

<!-- Slide number: 2 -->
# Backpropagation
Chain rule applied to the loss.
"""

HEADINGS_MD = """\
Intro paragraph before any heading.

# Regularización
L1 and L2 penalties.

## Dropout
Randomly zeroing activations.
"""

PLAIN_MD = "Just two plain paragraphs.\n\nNo structure at all."


def test_split_on_slide_markers() -> None:
    sections = split_markdown(SLIDES_MD)
    assert len(sections) == 2
    assert sections[0].section_label == "Slide 1"
    assert "Perceptrons" in sections[0].text
    assert sections[1].section_label == "Slide 2"
    assert "Chain rule" in sections[1].text


def test_split_on_headings_with_preamble() -> None:
    sections = split_markdown(HEADINGS_MD)
    assert len(sections) == 3
    assert sections[0].section_label is None          # preamble
    assert "Intro paragraph" in sections[0].text
    assert sections[1].section_label == "Regularización"
    assert sections[2].section_label == "Dropout"


def test_no_structure_yields_single_section() -> None:
    sections = split_markdown(PLAIN_MD)
    assert len(sections) == 1
    assert sections[0].section_label is None
    assert "two plain paragraphs" in sections[0].text


def test_long_heading_label_is_truncated() -> None:
    md = "# " + "x" * 100 + "\nbody"
    sections = split_markdown(md)
    assert sections[0].section_label is not None
    assert len(sections[0].section_label) <= 60
