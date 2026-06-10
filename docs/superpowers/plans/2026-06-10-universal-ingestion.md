# Universal Ingestion Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every study source — Office docs, Markdown notes, and NotebookLM notebooks — joins the existing per-materia RAG index through the one existing pipeline.

**Architecture:** "Materialize, then extract": all sources become files in `materia_files` storage; a new markitdown-backed extractor handles Office/MD/TXT; a NotebookLM connector (unofficial `notebooklm-py`, quarantined in `services/notebooklm/client.py`) downloads notebook sources as markdown files into the same flow. A new `section_label` column threads slide/heading provenance from extractor to citations.

**Tech Stack:** Python 3.12, FastAPI, sqlite (existing `HistoryDB` migrations), `markitdown[pptx,docx,xlsx]`, `notebooklm-py`, React 19 + TanStack Query frontend.

**Spec:** `docs/superpowers/specs/2026-06-10-universal-ingestion-design.md`

**Conventions used throughout:**
- Run tests with `uv run pytest <path> -v` from the repo root.
- All RAG tests are offline: `FakeEmbedder` (`services/rag/embedder.py:33`), `FakeVectorStore` (`services/rag/store.py:172`).
- DB test fixture `db` comes from `tests/conftest.py` (fresh `HistoryDB` in tmp dir).
- Commit after every task (each task ends green).

---

## File structure (what gets created/modified)

```
src/tui_transcript/services/history.py                 # MODIFY: migration block
src/tui_transcript/services/rag/chunker.py             # MODIFY: section_label on dataclasses
src/tui_transcript/services/rag/store.py               # MODIFY: section_label through Chunk/StoreHit/SQL/Fake
src/tui_transcript/services/rag/ingest.py              # MODIFY: source_type rule, thread section_label
src/tui_transcript/services/rag/storage.py             # CREATE: shared materia-files storage paths
src/tui_transcript/services/rag/extractors/office.py   # CREATE: markitdown extractor + pure splitter
src/tui_transcript/services/rag/extractors/__init__.py # MODIFY: 5 new MIME entries
src/tui_transcript/services/rag/retrieve.py            # MODIFY: Hit.section_label, hydrate file types
src/tui_transcript/services/rag/background.py          # MODIFY: sync job kind + recovery
src/tui_transcript/services/notebooklm/__init__.py     # CREATE
src/tui_transcript/services/notebooklm/types.py        # CREATE: NotebookInfo, NotebookSource, errors, Protocol
src/tui_transcript/services/notebooklm/client.py       # CREATE: Fake client + process-wide singleton
src/tui_transcript/services/notebooklm/real.py         # CREATE: notebooklm-py adapter (Task 12)
src/tui_transcript/services/notebooklm/auth.py         # CREATE: session paths + CLI (login/status)
src/tui_transcript/services/notebooklm/sync.py         # CREATE: sync_link orchestration
src/tui_transcript/api/routes/materia_files.py         # MODIFY: allowlist, origin/stale, delete fix
src/tui_transcript/api/routes/notebooklm.py            # CREATE: status/notebooks/links/sync routes
src/tui_transcript/api/main.py                         # MODIFY: register router
src/tui_transcript/api/schemas.py                      # MODIFY: new fields + new models
src/tui_transcript_mcp/tools.py                        # MODIFY: citation formats
frontend/src/api/rag.ts                                # MODIFY: new fields
frontend/src/api/notebooklm.ts                         # CREATE: API client
frontend/src/components/MateriaFiles.tsx               # MODIFY: accept types, badges
frontend/src/components/NotebookLMCard.tsx             # CREATE: link/sync UI
frontend/src/pages/CourseDetail.tsx                    # MODIFY: mount card
pyproject.toml                                         # MODIFY: deps, script, marker, dep-group
tests/fixtures/make_office_fixtures.py                 # CREATE: fixture generator (committed)
tests/fixtures/{slides.pptx,report.docx,grades.xlsx}   # CREATE: committed binaries
tests/test_startup_migration.py                        # MODIFY: new migration tests
tests/test_rag_chunker.py                              # MODIFY: section_label tests
tests/test_rag_store_sqlite_vec.py                     # MODIFY: section_label round-trip
tests/test_rag_ingest.py                               # MODIFY: source_type tests
tests/test_rag_extractor_office.py                     # CREATE: splitter + fixture tests
tests/test_rag_api.py                                  # MODIFY: allowlist + new fields
tests/test_rag_retrieve.py                             # MODIFY: hydration tests
tests/test_mcp_tools.py                                # MODIFY: citation tests
tests/test_notebooklm_sync.py                          # CREATE: sync orchestration tests
tests/test_notebooklm_api.py                           # CREATE: route tests
tests/test_notebooklm_live.py                          # CREATE: opt-in -m notebooklm
```

---

### Task 1: Schema migration

**Files:**
- Modify: `src/tui_transcript/services/history.py` (the `_migrate` method, RAG block at ~line 362)
- Test: `tests/test_startup_migration.py`

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_startup_migration.py`:

```python
import sqlite3

from tui_transcript.services.history import HistoryDB


def _cols(db: HistoryDB, table: str) -> set[str]:
    return {r[1] for r in db._conn.execute(f"PRAGMA table_info({table})").fetchall()}


def test_fresh_db_has_universal_ingestion_columns(tmp_path):
    db = HistoryDB(tmp_path / "fresh.db")
    try:
        assert "section_label" in _cols(db, "rag_chunk_meta")
        assert {"origin", "notebooklm_source_id", "stale"} <= _cols(db, "materia_files")
        tables = {
            r[0]
            for r in db._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "notebooklm_links" in tables
    finally:
        db.close()


def test_old_db_gains_universal_ingestion_columns(tmp_path):
    """Simulate a pre-2026-06 database: old-shape rag tables, then open HistoryDB."""
    path = tmp_path / "old.db"
    conn = sqlite3.connect(str(path))
    conn.executescript("""
        CREATE TABLE materia_files (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            collection_id   INTEGER NOT NULL,
            filename        TEXT NOT NULL,
            storage_path    TEXT NOT NULL,
            mime_type       TEXT NOT NULL,
            size_bytes      INTEGER NOT NULL,
            status          TEXT NOT NULL,
            error_message   TEXT,
            uploaded_at     TEXT NOT NULL,
            indexed_at      TEXT
        );
        CREATE TABLE rag_chunk_meta (
            rowid           INTEGER PRIMARY KEY,
            collection_id   INTEGER NOT NULL,
            source_type     TEXT NOT NULL,
            source_id       TEXT NOT NULL,
            chunk_index     INTEGER NOT NULL,
            text            TEXT NOT NULL,
            page_number     INTEGER,
            embedding_model TEXT NOT NULL,
            UNIQUE(source_type, source_id, chunk_index, embedding_model)
        );
    """)
    conn.execute(
        "INSERT INTO materia_files (collection_id, filename, storage_path, mime_type, "
        "size_bytes, status, uploaded_at) VALUES (1, 'a.pdf', '/x/a.pdf', "
        "'application/pdf', 10, 'indexed', '2026-01-01')"
    )
    conn.commit()
    conn.close()

    db = HistoryDB(path)
    try:
        assert "section_label" in _cols(db, "rag_chunk_meta")
        assert {"origin", "notebooklm_source_id", "stale"} <= _cols(db, "materia_files")
        row = db._conn.execute(
            "SELECT origin, stale FROM materia_files WHERE filename='a.pdf'"
        ).fetchone()
        assert row == ("upload", 0)
    finally:
        db.close()


def test_migration_is_idempotent_for_new_tables(tmp_path):
    path = tmp_path / "idem.db"
    HistoryDB(path).close()
    db = HistoryDB(path)  # second open must not raise
    try:
        assert "notebooklm_links" in {
            r[0]
            for r in db._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    finally:
        db.close()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_startup_migration.py -v -k universal or idempotent_for_new`
Expected: FAIL — `section_label` not in columns / `notebooklm_links` missing.

- [ ] **Step 3: Implement the migration**

In `src/tui_transcript/services/history.py`, inside `_migrate`, find the `--- RAG schema (idempotent) ---` executescript (~line 363). First, **edit the two CREATE TABLE statements inside it** so fresh databases get the full shape:

In `CREATE TABLE IF NOT EXISTS materia_files (...)` add three lines before the closing paren:

```sql
                indexed_at      TEXT,
                origin          TEXT NOT NULL DEFAULT 'upload',
                notebooklm_source_id TEXT,
                stale           INTEGER NOT NULL DEFAULT 0
```

In `CREATE TABLE IF NOT EXISTS rag_chunk_meta (...)` add after `page_number    INTEGER,`:

```sql
                section_label   TEXT,
```

Then, **immediately after** that executescript (still before `self._conn.commit()`), add the upgrade path for existing databases plus the new table:

```python
        # --- Universal ingestion (2026-06-10): upgrade path for existing DBs ---
        rag_meta_cols = {
            row[1]
            for row in self._conn.execute("PRAGMA table_info(rag_chunk_meta)").fetchall()
        }
        if "section_label" not in rag_meta_cols:
            self._conn.execute("ALTER TABLE rag_chunk_meta ADD COLUMN section_label TEXT")
        mf_cols = {
            row[1]
            for row in self._conn.execute("PRAGMA table_info(materia_files)").fetchall()
        }
        if "origin" not in mf_cols:
            self._conn.execute(
                "ALTER TABLE materia_files ADD COLUMN origin TEXT NOT NULL DEFAULT 'upload'"
            )
        if "notebooklm_source_id" not in mf_cols:
            self._conn.execute(
                "ALTER TABLE materia_files ADD COLUMN notebooklm_source_id TEXT"
            )
        if "stale" not in mf_cols:
            self._conn.execute(
                "ALTER TABLE materia_files ADD COLUMN stale INTEGER NOT NULL DEFAULT 0"
            )
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS notebooklm_links (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                collection_id   INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
                notebook_id     TEXT NOT NULL,
                notebook_title  TEXT NOT NULL,
                status          TEXT NOT NULL DEFAULT 'linked',
                error_message   TEXT,
                last_synced_at  TEXT,
                created_at      TEXT NOT NULL,
                UNIQUE(collection_id, notebook_id)
            )
        """)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_startup_migration.py -v`
Expected: all PASS.

- [ ] **Step 5: Run the full suite (migration touches every test that opens HistoryDB)**

Run: `uv run pytest -q`
Expected: all pass (live `-m openai` tests auto-skip).

- [ ] **Step 6: Commit**

```bash
git add src/tui_transcript/services/history.py tests/test_startup_migration.py
git commit -m "feat(db): universal-ingestion schema — section_label, origin/stale, notebooklm_links"
```

---

### Task 2: `section_label` through the chunker

**Files:**
- Modify: `src/tui_transcript/services/rag/chunker.py` (dataclasses + `chunk_sections`)
- Test: `tests/test_rag_chunker.py`

- [ ] **Step 1: Write the failing test**

Append to `tests/test_rag_chunker.py`:

```python
from tui_transcript.services.rag.chunker import ExtractedSection, chunk_sections


def test_chunks_carry_section_label():
    sections = [
        ExtractedSection(text="alpha " * 300, section_label="Slide 2"),
        ExtractedSection(text="short", section_label=None),
    ]
    chunks = chunk_sections(sections)
    labeled = [c for c in chunks if c.section_label == "Slide 2"]
    assert len(labeled) >= 2  # the long section split into several chunks, all labeled
    assert chunks[-1].section_label is None
    assert all(c.page_number is None for c in chunks)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_rag_chunker.py::test_chunks_carry_section_label -v`
Expected: FAIL — `ExtractedSection.__init__() got an unexpected keyword argument 'section_label'`.

- [ ] **Step 3: Implement**

In `src/tui_transcript/services/rag/chunker.py`:

```python
@dataclass
class ExtractedSection:
    """One unit of upstream content (e.g. one PDF page, one slide, one heading block)."""

    text: str
    page_number: int | None = None
    section_label: str | None = None


@dataclass
class ChunkOut:
    """One produced chunk, before embedding."""

    text: str
    chunk_index: int
    page_number: int | None
    section_label: str | None = None
```

And in `chunk_sections`, change the append line to:

```python
            out.append(
                ChunkOut(
                    text=piece,
                    chunk_index=idx,
                    page_number=sec.page_number,
                    section_label=sec.section_label,
                )
            )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_rag_chunker.py -v`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add src/tui_transcript/services/rag/chunker.py tests/test_rag_chunker.py
git commit -m "feat(rag): thread section_label through chunker"
```

---

### Task 3: `section_label` through the vector store

**Files:**
- Modify: `src/tui_transcript/services/rag/store.py` (`Chunk`, `StoreHit`, `SqliteVecStore.upsert/query`, `FakeVectorStore.query`)
- Test: `tests/test_rag_store_sqlite_vec.py`

- [ ] **Step 1: Write the failing test**

Append to `tests/test_rag_store_sqlite_vec.py` (reuse the file's existing helper for building a `Chunk` if one exists; otherwise this standalone test — note `db` fixture comes from conftest):

```python
from tui_transcript.services.rag.store import Chunk, FakeVectorStore, SqliteVecStore


def _mk_chunk(label: str | None) -> Chunk:
    return Chunk(
        collection_id=1,
        source_type="office",
        source_id="42",
        chunk_index=0,
        text="backprop is gradient descent through the chain rule",
        page_number=None,
        embedding_model="fake-embedder-v1",
        embedding=[1.0] + [0.0] * 1535,
        section_label=label,
    )


def test_sqlite_store_roundtrips_section_label(db):
    store = SqliteVecStore(db=db)
    store.upsert([_mk_chunk("Slide 7")])
    hits = store.query(
        [1.0] + [0.0] * 1535,
        collection_id=1,
        embedding_model="fake-embedder-v1",
        k=1,
    )
    assert hits[0].section_label == "Slide 7"


def test_fake_store_roundtrips_section_label():
    store = FakeVectorStore()
    store.upsert([_mk_chunk("§ Regularización")])
    hits = store.query(
        [1.0] + [0.0] * 1535,
        collection_id=1,
        embedding_model="fake-embedder-v1",
        k=1,
    )
    assert hits[0].section_label == "§ Regularización"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_rag_store_sqlite_vec.py -v -k section_label`
Expected: FAIL — unexpected keyword argument `section_label`.

- [ ] **Step 3: Implement**

In `src/tui_transcript/services/rag/store.py`:

1. Add to `Chunk` (after `page_number`): nothing positional changes —

```python
@dataclass
class Chunk:
    """One chunk ready to write to the index."""

    collection_id: int
    source_type: str            # 'pdf' | 'office' | 'note' | 'notebooklm' | 'transcript'
    source_id: str
    chunk_index: int
    text: str
    page_number: int | None
    embedding_model: str
    embedding: list[float]
    section_label: str | None = None
```

2. Add to `StoreHit` (last field): `section_label: str | None = None`

3. In `SqliteVecStore.upsert`, replace the INSERT with:

```python
            cur = conn.execute(
                "INSERT INTO rag_chunk_meta "
                "(collection_id, source_type, source_id, chunk_index, text, page_number, "
                "section_label, embedding_model) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    c.collection_id,
                    c.source_type,
                    c.source_id,
                    c.chunk_index,
                    c.text,
                    c.page_number,
                    c.section_label,
                    c.embedding_model,
                ),
            )
```

4. In `SqliteVecStore.query`, add `m.section_label` to the SELECT list (after `m.page_number`) and build hits with `section_label=r[8]`:

```python
        sql = (
            "SELECT v.rowid, v.distance, m.collection_id, m.source_type, m.source_id, "
            "m.chunk_index, m.text, m.page_number, m.section_label "
            "FROM rag_chunks v "
            "JOIN rag_chunk_meta m ON m.rowid = v.rowid "
            "WHERE v.embedding MATCH ? AND k = ? AND m.embedding_model = ?"
        )
```

and in the `StoreHit(...)` constructor inside the loop add `section_label=r[8],`.

5. In `FakeVectorStore.query`, add `section_label=c.section_label,` to its `StoreHit(...)` constructor.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_rag_store_sqlite_vec.py tests/test_rag_retrieve.py tests/test_rag_ingest.py -v`
Expected: all PASS (existing callers unaffected — new fields are defaulted).

- [ ] **Step 5: Commit**

```bash
git add src/tui_transcript/services/rag/store.py tests/test_rag_store_sqlite_vec.py
git commit -m "feat(rag): persist section_label in vector store"
```

---

### Task 4: source-type rule in ingest + delete-route fix

**Files:**
- Modify: `src/tui_transcript/services/rag/ingest.py`
- Modify: `src/tui_transcript/api/routes/materia_files.py` (delete route, ~line 96)
- Test: `tests/test_rag_ingest.py`

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_rag_ingest.py`:

```python
from tui_transcript.services.rag.ingest import source_type_for_file

PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def test_source_type_rule():
    assert source_type_for_file("application/pdf", "upload") == "pdf"
    assert source_type_for_file(PPTX_MIME, "upload") == "office"
    assert source_type_for_file(DOCX_MIME, "upload") == "office"
    assert source_type_for_file(XLSX_MIME, "upload") == "office"
    assert source_type_for_file("text/markdown", "upload") == "note"
    assert source_type_for_file("text/plain", "upload") == "note"
    # origin wins regardless of format
    assert source_type_for_file("text/markdown", "notebooklm") == "notebooklm"
    assert source_type_for_file("application/pdf", "notebooklm") == "notebooklm"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_rag_ingest.py::test_source_type_rule -v`
Expected: FAIL — `ImportError: cannot import name 'source_type_for_file'`.

- [ ] **Step 3: Implement in `ingest.py`**

Add near the top of `src/tui_transcript/services/rag/ingest.py` (after `EMBED_BATCH = 100`):

```python
OFFICE_MIME_TYPES = {
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
NOTE_MIME_TYPES = {"text/markdown", "text/plain"}


def source_type_for_file(mime_type: str, origin: str) -> str:
    """Spec rule: NotebookLM origin wins; otherwise by MIME."""
    if origin == "notebooklm":
        return "notebooklm"
    if mime_type == "application/pdf":
        return "pdf"
    if mime_type in OFFICE_MIME_TYPES:
        return "office"
    if mime_type in NOTE_MIME_TYPES:
        return "note"
    return "file"
```

In `ingest_file`, replace the row SELECT and the two hardcoded `"pdf"` usages:

```python
        row = db._conn.execute(
            "SELECT collection_id, storage_path, mime_type, origin FROM materia_files WHERE id = ?",
            (file_id,),
        ).fetchone()
        if row is None:
            raise RuntimeError(f"materia_files id {file_id} not found")
        collection_id, storage_path, mime_type, origin = row
        source_type = source_type_for_file(mime_type, origin)
```

then `store.delete(source_type=source_type, ...)` and `_embed_and_upsert(..., source_type=source_type, ...)`.

In `_embed_and_upsert`, add `section_label=c.section_label,` to the `Chunk(...)` constructor (after `page_number=c.page_number,`).

- [ ] **Step 4: Fix the delete route**

In `src/tui_transcript/api/routes/materia_files.py` `delete_file` (~line 85), the chunk deletion hardcodes `source_type="pdf"`, which would orphan chunks of non-PDF files. Replace:

```python
        row = db._conn.execute(
            "SELECT storage_path, mime_type, origin FROM materia_files WHERE id=? AND collection_id=?",
            (file_id, collection_id),
        ).fetchone()
        if row is None:
            raise HTTPException(404, f"File {file_id} not in materia {collection_id}")
        storage_path, mime_type, origin = row
        try:
            Path(storage_path).unlink(missing_ok=True)
        except OSError:
            pass
        # Drop chunks too.
        from tui_transcript.services.rag.store import SqliteVecStore
        from tui_transcript.services.rag.embedder import OpenAIEmbedder
        from tui_transcript.services.rag.ingest import source_type_for_file
        store = SqliteVecStore(db=db)
        store.delete(
            source_type=source_type_for_file(mime_type, origin),
            source_id=str(file_id),
            embedding_model=OpenAIEmbedder.model,
        )
```

- [ ] **Step 5: Run tests to verify they pass (plus regression)**

Run: `uv run pytest tests/test_rag_ingest.py tests/test_rag_api.py -v`
Expected: all PASS (PDF flow unchanged: origin defaults to `'upload'`).

- [ ] **Step 6: Commit**

```bash
git add src/tui_transcript/services/rag/ingest.py src/tui_transcript/api/routes/materia_files.py tests/test_rag_ingest.py
git commit -m "feat(rag): derive source_type from mime+origin; fix delete for non-pdf"
```

---

### Task 5: Office/Markdown extractor (pure splitter first)

**Files:**
- Create: `src/tui_transcript/services/rag/extractors/office.py`
- Modify: `src/tui_transcript/services/rag/extractors/__init__.py`
- Modify: `pyproject.toml` (markitdown dependency)
- Test: `tests/test_rag_extractor_office.py` (new file)

- [ ] **Step 1: Add the dependency**

```bash
uv add "markitdown[pptx,docx,xlsx]"
```

Expected: `pyproject.toml` gains `markitdown[pptx,docx,xlsx]>=0.1.6` (or current) in `dependencies`, `uv.lock` updates.

- [ ] **Step 2: Write the failing tests for the pure splitter**

Create `tests/test_rag_extractor_office.py`:

```python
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


def test_split_on_slide_markers():
    sections = split_markdown(SLIDES_MD)
    assert len(sections) == 2
    assert sections[0].section_label == "Slide 1"
    assert "Perceptrons" in sections[0].text
    assert sections[1].section_label == "Slide 2"
    assert "Chain rule" in sections[1].text


def test_split_on_headings_with_preamble():
    sections = split_markdown(HEADINGS_MD)
    assert len(sections) == 3
    assert sections[0].section_label is None          # preamble
    assert "Intro paragraph" in sections[0].text
    assert sections[1].section_label == "Regularización"
    assert sections[2].section_label == "Dropout"


def test_no_structure_yields_single_section():
    sections = split_markdown(PLAIN_MD)
    assert len(sections) == 1
    assert sections[0].section_label is None
    assert "two plain paragraphs" in sections[0].text


def test_long_heading_label_is_truncated():
    md = "# " + "x" * 100 + "\nbody"
    sections = split_markdown(md)
    assert sections[0].section_label is not None
    assert len(sections[0].section_label) <= 60
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `uv run pytest tests/test_rag_extractor_office.py -v`
Expected: FAIL — `ModuleNotFoundError: ...extractors.office`.

- [ ] **Step 4: Implement `office.py`**

Create `src/tui_transcript/services/rag/extractors/office.py`:

```python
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
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/test_rag_extractor_office.py -v`
Expected: all PASS.

- [ ] **Step 6: Register the MIME types**

In `src/tui_transcript/services/rag/extractors/__init__.py`:

```python
from tui_transcript.services.rag.extractors.office import extract_office
from tui_transcript.services.rag.extractors.pdf import extract_pdf

Extractor = Callable[[Path], list[ExtractedSection]]

REGISTRY: dict[str, Extractor] = {
    "application/pdf": extract_pdf,
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": extract_office,
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": extract_office,
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": extract_office,
    "text/markdown": extract_office,
    "text/plain": extract_office,
}
```

- [ ] **Step 7: Run the rag suite**

Run: `uv run pytest tests/ -q -k "rag"`
Expected: all PASS.

- [ ] **Step 8: Commit**

```bash
git add pyproject.toml uv.lock src/tui_transcript/services/rag/extractors/ tests/test_rag_extractor_office.py
git commit -m "feat(rag): markitdown extractor for office/markdown with section labels"
```

---

### Task 6: Binary fixtures + extractor integration + end-to-end ingest

**Files:**
- Create: `tests/fixtures/make_office_fixtures.py` (committed generator)
- Create: `tests/fixtures/slides.pptx`, `tests/fixtures/report.docx`, `tests/fixtures/grades.xlsx` (committed binaries)
- Test: `tests/test_rag_extractor_office.py` (extend)
- Test: `tests/test_rag_ingest.py` (extend)

- [ ] **Step 1: Write the fixture generator**

Create `tests/fixtures/make_office_fixtures.py`:

```python
"""Generate the committed Office fixtures. Re-run only if fixtures need changing:

    uv run --with python-pptx --with python-docx --with openpyxl \
        python tests/fixtures/make_office_fixtures.py
"""

from pathlib import Path

HERE = Path(__file__).parent


def make_pptx() -> None:
    from pptx import Presentation

    prs = Presentation()
    layout = prs.slide_layouts[1]  # title + content
    s1 = prs.slides.add_slide(layout)
    s1.shapes.title.text = "Neural networks"
    s1.placeholders[1].text = "Perceptrons and activation functions."
    s2 = prs.slides.add_slide(layout)
    s2.shapes.title.text = "Backpropagation"
    s2.placeholders[1].text = "Chain rule applied to the loss."
    prs.save(HERE / "slides.pptx")


def make_docx() -> None:
    from docx import Document

    doc = Document()
    doc.add_heading("Regularización", level=1)
    doc.add_paragraph("L1 and L2 penalties shrink the weights.")
    doc.add_heading("Dropout", level=1)
    doc.add_paragraph("Randomly zeroing activations during training.")
    doc.save(HERE / "report.docx")


def make_xlsx() -> None:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Notas"
    ws.append(["Alumno", "Nota"])
    ws.append(["Ada", 95])
    ws.append(["Alan", 88])
    wb.save(HERE / "grades.xlsx")


if __name__ == "__main__":
    make_pptx()
    make_docx()
    make_xlsx()
    print("fixtures written to", HERE)
```

- [ ] **Step 2: Generate and commit the fixtures**

```bash
uv run --with python-pptx --with python-docx --with openpyxl python tests/fixtures/make_office_fixtures.py
ls -la tests/fixtures/slides.pptx tests/fixtures/report.docx tests/fixtures/grades.xlsx
```

Expected: three files exist, each a few KB.

- [ ] **Step 3: Write the failing integration tests**

Append to `tests/test_rag_extractor_office.py`:

```python
from pathlib import Path

from tui_transcript.services.rag.extractors.office import extract_office

FIXTURES = Path(__file__).parent / "fixtures"


def test_extract_pptx_fixture():
    sections = extract_office(FIXTURES / "slides.pptx")
    joined = "\n".join(s.text for s in sections)
    assert "Neural networks" in joined
    assert "Backpropagation" in joined
    assert len(sections) >= 2
    assert any(s.section_label for s in sections)


def test_extract_docx_fixture():
    sections = extract_office(FIXTURES / "report.docx")
    joined = "\n".join(s.text for s in sections)
    assert "L1 and L2 penalties" in joined
    labels = [s.section_label for s in sections if s.section_label]
    assert any("Regularización" in lbl for lbl in labels)
    assert any("Dropout" in lbl for lbl in labels)


def test_extract_xlsx_fixture():
    sections = extract_office(FIXTURES / "grades.xlsx")
    joined = "\n".join(s.text for s in sections)
    assert "Ada" in joined
    assert len(sections) >= 1


def test_extract_markdown_file(tmp_path):
    md = tmp_path / "notes.md"
    md.write_text("# Tema uno\ncontenido uno\n\n# Tema dos\ncontenido dos\n")
    sections = extract_office(md)
    assert len(sections) == 2
    assert sections[0].section_label == "Tema uno"
```

> If `test_extract_pptx_fixture` finds only 1 section: print `extract_office`'s raw markdown (`_get_converter().convert(...).text_content`) for `slides.pptx` and check what slide separator the installed markitdown version emits; adjust `_SLIDE_RE` to match it. The pure-splitter tests in Task 5 pin our splitting logic; this test pins real markitdown output.

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_rag_extractor_office.py -v`
Expected: all PASS (adjust `_SLIDE_RE` per the note above if the pptx one fails).

- [ ] **Step 5: Write the failing end-to-end ingest tests**

Append to `tests/test_rag_ingest.py`:

```python
def test_ingest_markdown_file_sets_note_source_type(db, tmp_path):
    cid = _seed_collection(db)
    md = tmp_path / "apuntes.md"
    md.write_text("# Tema\nuno dos tres cuatro cinco.")
    cur = db._conn.execute(
        "INSERT INTO materia_files "
        "(collection_id, filename, storage_path, mime_type, size_bytes, status, uploaded_at) "
        "VALUES (?, 'apuntes.md', ?, 'text/markdown', 10, 'pending', '2026-06-10')",
        (cid, str(md)),
    )
    db._conn.commit()
    store = FakeVectorStore()
    ingest_file(file_id=cur.lastrowid, db=db, embedder=FakeEmbedder(), store=store)
    assert store._items, "expected chunks"
    assert all(c.source_type == "note" for c in store._items)
    assert all(c.section_label == "Tema" for c in store._items)


def test_ingest_notebooklm_origin_sets_notebooklm_source_type(db, tmp_path):
    cid = _seed_collection(db)
    md = tmp_path / "nblm-src1.md"
    md.write_text("Texto importado de NotebookLM, suficiente para un chunk.")
    cur = db._conn.execute(
        "INSERT INTO materia_files "
        "(collection_id, filename, storage_path, mime_type, size_bytes, status, uploaded_at, "
        "origin, notebooklm_source_id) "
        "VALUES (?, 'Fuente 1', ?, 'text/markdown', 10, 'pending', '2026-06-10', "
        "'notebooklm', 'src1')",
        (cid, str(md)),
    )
    db._conn.commit()
    store = FakeVectorStore()
    ingest_file(file_id=cur.lastrowid, db=db, embedder=FakeEmbedder(), store=store)
    assert store._items
    assert all(c.source_type == "notebooklm" for c in store._items)
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `uv run pytest tests/test_rag_ingest.py -v`
Expected: all PASS (no production code should be needed — Tasks 4+5 built it; if something fails, fix before committing).

- [ ] **Step 7: Commit**

```bash
git add tests/fixtures/ tests/test_rag_extractor_office.py tests/test_rag_ingest.py
git commit -m "test(rag): office fixtures + end-to-end ingest for note/notebooklm types"
```

---

### Task 7: Upload allowlist + `origin`/`stale` in the files API

**Files:**
- Modify: `src/tui_transcript/api/routes/materia_files.py`
- Modify: `src/tui_transcript/api/schemas.py` (`MateriaFileEntry`, ~line 534)
- Test: `tests/test_rag_api.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_rag_api.py` already has a `client` fixture (it patches `DB_PATH` + `STORAGE_ROOT` into tmp, boots the worker with fakes, seeds collection id **1**). Append these tests — they use that fixture and collection id `1`:

```python
def test_upload_markdown_is_accepted(client) -> None:
    res = client.post(
        "/api/materias/1/files",
        files={"file": ("notas.md", b"# Tema\nhola", "text/markdown")},
    )
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["origin"] == "upload"
    assert body["stale"] is False


def test_upload_unsupported_type_is_rejected(client) -> None:
    res = client.post(
        "/api/materias/1/files",
        files={"file": ("virus.exe", b"MZ", "application/octet-stream")},
    )
    assert res.status_code == 415


def test_upload_mime_is_derived_from_extension(client) -> None:
    # Browsers often send octet-stream for .md — extension must win.
    res = client.post(
        "/api/materias/1/files",
        files={"file": ("notas.md", b"# T\nx", "application/octet-stream")},
    )
    assert res.status_code == 201, res.text
    assert res.json()["mime_type"] == "text/markdown"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_rag_api.py -v -k upload`
Expected: FAIL — 415 test gets 201, `origin` KeyError, etc.

- [ ] **Step 3: Implement**

In `src/tui_transcript/api/routes/materia_files.py`:

1. Add after `STORAGE_ROOT`:

```python
from tui_transcript.services.rag.extractors import get_extractor

EXT_TO_MIME = {
    ".pdf": "application/pdf",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".txt": "text/plain",
}


def resolve_mime(filename: str | None, content_type: str | None) -> str:
    """Extension wins (browsers lie about office/markdown MIME types)."""
    suffix = Path(filename or "").suffix.lower()
    return EXT_TO_MIME.get(suffix) or content_type or "application/octet-stream"
```

2. In `upload_file`, after the collection existence check and before writing bytes:

```python
        mime = resolve_mime(file.filename, file.content_type)
        if get_extractor(mime) is None:
            raise HTTPException(
                415,
                f"Tipo de archivo no soportado: {file.filename}. "
                "Soportados: .pdf .pptx .docx .xlsx .md .txt",
            )
```

and use `mime` instead of `file.content_type or "application/octet-stream"` in the INSERT.

3. Extend both SELECTs (in `upload_file` and `list_files`) to also fetch `origin, stale`:

```sql
SELECT id, collection_id, filename, mime_type, size_bytes, status,
       error_message, uploaded_at, indexed_at, origin, stale FROM materia_files ...
```

4. Extend `_row_to_entry`:

```python
def _row_to_entry(r) -> MateriaFileEntry:
    return MateriaFileEntry(
        id=r[0],
        collection_id=r[1],
        filename=r[2],
        mime_type=r[3],
        size_bytes=r[4],
        status=r[5],
        error_message=r[6],
        uploaded_at=r[7],
        indexed_at=r[8],
        origin=r[9],
        stale=bool(r[10]),
    )
```

5. In `src/tui_transcript/api/schemas.py`, extend `MateriaFileEntry`:

```python
class MateriaFileEntry(BaseModel):
    id: int
    collection_id: int
    filename: str
    mime_type: str
    size_bytes: int
    status: str
    error_message: str | None
    uploaded_at: str
    indexed_at: str | None
    origin: str = "upload"
    stale: bool = False
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_rag_api.py -v`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add src/tui_transcript/api/routes/materia_files.py src/tui_transcript/api/schemas.py tests/test_rag_api.py
git commit -m "feat(api): upload allowlist from extractor registry; expose origin/stale"
```

---

### Task 8: Retrieval hydration + MCP citations

**Files:**
- Modify: `src/tui_transcript/services/rag/retrieve.py`
- Modify: `src/tui_transcript/api/schemas.py` (`RagSearchHit`, ~line 546)
- Modify: `frontend/src/api/rag.ts` is handled in Task 13 — backend only here
- Modify: `src/tui_transcript_mcp/tools.py` (`_to_mcp`, ~line 116)
- Test: `tests/test_rag_retrieve.py`, `tests/test_mcp_tools.py`

- [ ] **Step 1: Write the failing retrieval test**

Append to `tests/test_rag_retrieve.py` (reuse its existing seeding helpers — read the file first; the pattern below seeds directly like `test_rag_ingest.py` does):

```python
from tui_transcript.services.rag.embedder import FakeEmbedder
from tui_transcript.services.rag.retrieve import search
from tui_transcript.services.rag.store import Chunk, FakeVectorStore


def test_search_hydrates_office_file_label_and_section(db):
    db._conn.execute(
        "INSERT INTO collections (name, collection_type, description, created_at, updated_at) "
        "VALUES ('Redes', 'course', '', '2026-06-10', '2026-06-10')"
    )
    cid = db._conn.execute("SELECT id FROM collections").fetchone()[0]
    cur = db._conn.execute(
        "INSERT INTO materia_files "
        "(collection_id, filename, storage_path, mime_type, size_bytes, status, uploaded_at) "
        "VALUES (?, 'tema4.pptx', '/x/tema4.pptx', "
        "'application/vnd.openxmlformats-officedocument.presentationml.presentation', "
        "1, 'indexed', '2026-06-10')",
        (cid,),
    )
    db._conn.commit()
    fid = cur.lastrowid

    embedder = FakeEmbedder()
    store = FakeVectorStore()
    text = "softmax convierte logits en probabilidades"
    store.upsert([
        Chunk(
            collection_id=cid,
            source_type="office",
            source_id=str(fid),
            chunk_index=0,
            text=text,
            page_number=None,
            embedding_model=embedder.model,
            embedding=embedder.embed([text])[0],
            section_label="Slide 7",
        )
    ])
    hits = search("softmax probabilidades", db=db, embedder=embedder, store=store)
    assert hits, "expected a hit"
    assert hits[0].source_type == "office"
    assert hits[0].source_label == "tema4.pptx"
    assert hits[0].section_label == "Slide 7"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_rag_retrieve.py -v -k office`
Expected: FAIL — `Hit` has no `section_label` / label falls to `else` branch returning source_id.

- [ ] **Step 3: Implement in `retrieve.py`**

1. Add to the `Hit` dataclass (after `page_number`):

```python
    page_number: int | None
    section_label: str | None
    chunk_index: int
```

2. In `_hydrate`, replace the `if h.source_type == "pdf":` condition with all file-backed types (they are all `materia_files` rows):

```python
    if h.source_type in ("pdf", "office", "note", "notebooklm"):
        row = db._conn.execute(
            "SELECT filename FROM materia_files WHERE id = ?", (int(h.source_id),)
        ).fetchone()
        source_label = row[0] if row else h.source_id
```

3. Add `section_label=h.section_label,` to the `Hit(...)` constructor in `_hydrate`.

4. In `src/tui_transcript/api/schemas.py`, add to `RagSearchHit` (after `page_number`): `section_label: str | None = None`. The route already does `RagSearchHit(**h.__dict__)` (`api/routes/rag.py:28`), so no route change is needed.

- [ ] **Step 4: Write the failing MCP citation tests**

Append to `tests/test_mcp_tools.py` (reuse the file's existing helpers for building `Hit`s if present; otherwise test `_to_mcp` directly):

```python
from tui_transcript.services.rag.retrieve import Hit
from tui_transcript_mcp.tools import _to_mcp


def _hit(source_type: str, label: str, section: str | None = None) -> Hit:
    return Hit(
        text="t",
        score=0.9,
        collection_id=1,
        collection_name="Redes",
        source_type=source_type,
        source_label=label,
        source_id="1",
        page_number=None,
        section_label=section,
        chunk_index=0,
    )


def test_mcp_citation_office_slides():
    assert _to_mcp(_hit("office", "tema4.pptx", "Slide 7")).source == "Slides: tema4.pptx — Slide 7"


def test_mcp_citation_office_doc():
    assert _to_mcp(_hit("office", "apuntes.docx", "Regularización")).source == "Doc: apuntes.docx — Regularización"


def test_mcp_citation_note():
    assert _to_mcp(_hit("note", "resumen.md")).source == "Nota: resumen.md"


def test_mcp_citation_notebooklm():
    assert _to_mcp(_hit("notebooklm", "Redes / Fuente 1")).source == "NotebookLM: Redes / Fuente 1"
```

- [ ] **Step 5: Run to verify they fail, then implement `_to_mcp`**

Run: `uv run pytest tests/test_mcp_tools.py -v -k citation` → FAIL.

In `src/tui_transcript_mcp/tools.py`, replace `_to_mcp`:

```python
def _to_mcp(h: Hit) -> McpHit:
    if h.source_type == "pdf":
        page = f", p.{h.page_number}" if h.page_number else ""
        source = f"PDF: {h.source_label}{page}"
    elif h.source_type == "transcript":
        source = f"Clase: {h.source_label} (transcripción)"
    elif h.source_type == "office":
        sec = f" — {h.section_label}" if h.section_label else ""
        kind = "Slides" if h.source_label.lower().endswith(".pptx") else "Doc"
        source = f"{kind}: {h.source_label}{sec}"
    elif h.source_type == "note":
        source = f"Nota: {h.source_label}"
    elif h.source_type == "notebooklm":
        source = f"NotebookLM: {h.source_label}"
    else:
        source = f"{h.source_type}: {h.source_label}"
    return McpHit(text=h.text, source=source, materia=h.collection_name, score=h.score)
```

- [ ] **Step 6: Run all affected suites**

Run: `uv run pytest tests/test_rag_retrieve.py tests/test_mcp_tools.py tests/test_rag_api.py tests/test_search.py -v`
Expected: all PASS. Note: existing `Hit(...)` constructions in tests may now need the `section_label` argument — if any old test fails with a missing-argument error, that construction site needs `section_label=None` added (field is positional-ordered before `chunk_index`; keep the dataclass field order exactly as shown in Step 3).

- [ ] **Step 7: Commit**

```bash
git add src/tui_transcript/services/rag/retrieve.py src/tui_transcript/api/schemas.py src/tui_transcript_mcp/tools.py tests/test_rag_retrieve.py tests/test_mcp_tools.py
git commit -m "feat(rag): hydrate all file-backed source types; richer MCP citations"
```

---

### Task 9: NotebookLM package — types, fake client, auth/session

**Files:**
- Create: `src/tui_transcript/services/notebooklm/__init__.py` (empty)
- Create: `src/tui_transcript/services/notebooklm/types.py`
- Create: `src/tui_transcript/services/notebooklm/client.py`
- Create: `src/tui_transcript/services/notebooklm/auth.py`
- Test: `tests/test_notebooklm_sync.py` (started here with client/auth tests)

- [ ] **Step 1: Write the failing tests**

Create `tests/test_notebooklm_sync.py`:

```python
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


def test_fake_client_lists_and_fetches():
    c = _fake()
    assert [n.title for n in c.list_notebooks()] == ["Redes Neuronales"]
    assert [s.id for s in c.list_sources("nb1")] == ["s1", "s2"]
    assert c.get_source_text("nb1", "s1") == "convoluciones y pooling"
    assert c.get_notebook_notes("nb1") == "Resumen generado por NotebookLM"


def test_fake_client_raises_when_configured_to_fail():
    c = _fake()
    c.fail_with = NotebookLMAuthError("session expired")
    with pytest.raises(NotebookLMAuthError):
        c.list_notebooks()


def test_session_exists_reflects_storage_state(tmp_path, monkeypatch):
    import tui_transcript.services.notebooklm.auth as auth

    monkeypatch.setattr(auth, "SESSION_DIR", tmp_path)
    assert session_exists() is False
    storage_state_path().write_text("{}")
    assert session_exists() is True
```

> Note: for the monkeypatch to work, `storage_state_path()` and `session_exists()` must read `SESSION_DIR` at call time (module attribute), not capture it at import.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_notebooklm_sync.py -v`
Expected: FAIL — `ModuleNotFoundError`.

- [ ] **Step 3: Implement**

`src/tui_transcript/services/notebooklm/__init__.py`:

```python
"""NotebookLM connector. client.py is the ONLY module importing notebooklm-py."""
```

`src/tui_transcript/services/notebooklm/types.py`:

```python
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
```

`src/tui_transcript/services/notebooklm/client.py` (Fake now; Real comes in Task 12):

```python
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
        self.notebooks = notebooks or []
        self.sources = sources or {}
        self.texts = texts or {}
        self.notes = notes or {}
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
```

`src/tui_transcript/services/notebooklm/auth.py`:

```python
"""Session storage + CLI for NotebookLM auth.

Login (one-time, needs the nblm-auth dependency group for Playwright):

    uv run --group nblm-auth tui-transcript-nblm login

Status check (no browser):

    uv run tui-transcript-nblm status
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

SESSION_DIR = Path.home() / ".tui_transcript" / "notebooklm"


def storage_state_path() -> Path:
    import tui_transcript.services.notebooklm.auth as auth  # late, for monkeypatching

    return auth.SESSION_DIR / "storage_state.json"


def session_exists() -> bool:
    return storage_state_path().is_file()


def _cmd_status() -> int:
    if session_exists():
        print(f"OK: sesión guardada en {storage_state_path()}")
        return 0
    print("Sin sesión. Ejecuta: uv run --group nblm-auth tui-transcript-nblm login")
    return 1


def _cmd_login() -> int:
    path = storage_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # notebooklm-py drives the Google sign-in and persists the session.
    # Exact call verified in Task 12 against the installed version's README.
    from notebooklm import login  # type: ignore[import-not-found]

    login(storage_state=str(path))
    path.chmod(0o600)
    print(f"Sesión guardada en {path}")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="tui-transcript-nblm")
    parser.add_argument("command", choices=["login", "status"])
    args = parser.parse_args()
    sys.exit(_cmd_login() if args.command == "login" else _cmd_status())
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_notebooklm_sync.py -v`
Expected: all PASS (the `real` module and `notebooklm` import are inside functions — nothing imports them yet).

- [ ] **Step 5: Commit**

```bash
git add src/tui_transcript/services/notebooklm/ tests/test_notebooklm_sync.py
git commit -m "feat(notebooklm): connector package — types, fake client, auth/session"
```

---

### Task 10: Shared storage helper + sync orchestration

**Files:**
- Create: `src/tui_transcript/services/rag/storage.py`
- Modify: `src/tui_transcript/api/routes/materia_files.py` (use the shared helper)
- Create: `src/tui_transcript/services/notebooklm/sync.py`
- Test: `tests/test_notebooklm_sync.py` (extend)

- [ ] **Step 1: Extract the storage-root constant**

Create `src/tui_transcript/services/rag/storage.py`:

```python
"""Filesystem layout for materia files. Shared by upload routes and connectors."""

from __future__ import annotations

from pathlib import Path

MATERIA_FILES_ROOT = Path.home() / ".tui_transcript" / "materia_files"


def materia_dir(collection_id: int) -> Path:
    import tui_transcript.services.rag.storage as storage  # late, for monkeypatching

    d = storage.MATERIA_FILES_ROOT / str(collection_id)
    d.mkdir(parents=True, exist_ok=True)
    return d
```

In `src/tui_transcript/api/routes/materia_files.py`, delete the `STORAGE_ROOT` constant and replace its two uses in `upload_file`:

```python
from tui_transcript.services.rag.storage import materia_dir
...
        target_dir = materia_dir(collection_id)
        storage_path = target_dir / f"{uuid.uuid4()}-{file.filename}"
```

**This breaks the `client` fixture in `tests/test_rag_api.py`**, which monkeypatches the now-deleted constant (`monkeypatch.setattr(mf_routes, "STORAGE_ROOT", tmp_path / "files")`, line ~21). Update the fixture to patch the new home instead:

```python
    import tui_transcript.services.rag.storage as rag_storage
    monkeypatch.setattr(rag_storage, "MATERIA_FILES_ROOT", tmp_path / "files")
```

(and drop the `mf_routes` import if now unused).

Run: `uv run pytest tests/test_rag_api.py -q` → still green before continuing.

- [ ] **Step 2: Write the failing sync tests**

Append to `tests/test_notebooklm_sync.py`:

```python
from tui_transcript.services.notebooklm.sync import sync_link


def _seed_collection(db) -> int:
    db._conn.execute(
        "INSERT INTO collections (name, collection_type, description, created_at, updated_at) "
        "VALUES ('Redes', 'course', '', '2026-06-10', '2026-06-10')"
    )
    db._conn.commit()
    return db._conn.execute("SELECT id FROM collections").fetchone()[0]


def _seed_link(db, cid: int, notebook_id: str = "nb1") -> int:
    cur = db._conn.execute(
        "INSERT INTO notebooklm_links "
        "(collection_id, notebook_id, notebook_title, status, created_at) "
        "VALUES (?, ?, 'Redes Neuronales', 'linked', '2026-06-10')",
        (cid, notebook_id),
    )
    db._conn.commit()
    return cur.lastrowid


@pytest.fixture()
def storage_root(tmp_path, monkeypatch):
    import tui_transcript.services.rag.storage as storage

    monkeypatch.setattr(storage, "MATERIA_FILES_ROOT", tmp_path / "materia_files")
    return tmp_path / "materia_files"


def _file_rows(db, cid):
    return db._conn.execute(
        "SELECT filename, origin, notebooklm_source_id, status, stale "
        "FROM materia_files WHERE collection_id=? ORDER BY notebooklm_source_id",
        (cid,),
    ).fetchall()


def test_sync_imports_sources_and_notes(db, storage_root):
    cid = _seed_collection(db)
    link_id = _seed_link(db, cid)
    enqueued: list[int] = []
    sync_link(link_id=link_id, db=db, client=_fake(), enqueue=enqueued.append)

    rows = _file_rows(db, cid)
    assert len(rows) == 3  # s1, s2, notes
    by_sid = {r[2]: r for r in rows}
    assert by_sid["s1"][0] == "Redes Neuronales / Paper LeNet"
    assert by_sid["s1"][1] == "notebooklm"
    assert by_sid["s1"][3] == "pending"
    assert by_sid["notes-nb1"][0] == "Redes Neuronales — Notas"
    assert len(enqueued) == 3

    link = db._conn.execute(
        "SELECT status, last_synced_at FROM notebooklm_links WHERE id=?", (link_id,)
    ).fetchone()
    assert link[0] == "linked"
    assert link[1] is not None

    # files were materialized on disk with front matter
    paths = db._conn.execute(
        "SELECT storage_path FROM materia_files WHERE collection_id=?", (cid,)
    ).fetchall()
    for (p,) in paths:
        content = open(p, encoding="utf-8").read()
        assert content.startswith("---\n")


def test_sync_is_idempotent_and_updates_content(db, storage_root):
    cid = _seed_collection(db)
    link_id = _seed_link(db, cid)
    client = _fake()
    sync_link(link_id=link_id, db=db, client=client, enqueue=lambda _: None)
    n1 = len(_file_rows(db, cid))
    client.texts[("nb1", "s1")] = "contenido actualizado"
    sync_link(link_id=link_id, db=db, client=client, enqueue=lambda _: None)
    rows = _file_rows(db, cid)
    assert len(rows) == n1  # upsert, no duplicates
    path = db._conn.execute(
        "SELECT storage_path FROM materia_files WHERE notebooklm_source_id='s1'"
    ).fetchone()[0]
    assert "contenido actualizado" in open(path, encoding="utf-8").read()


def test_sync_flags_removed_sources_as_stale(db, storage_root):
    cid = _seed_collection(db)
    link_id = _seed_link(db, cid)
    client = _fake()
    sync_link(link_id=link_id, db=db, client=client, enqueue=lambda _: None)
    client.sources["nb1"] = [s for s in client.sources["nb1"] if s.id != "s2"]
    del client.texts[("nb1", "s2")]
    sync_link(link_id=link_id, db=db, client=client, enqueue=lambda _: None)
    by_sid = {r[2]: r for r in _file_rows(db, cid)}
    assert by_sid["s2"][4] == 1      # stale
    assert by_sid["s1"][4] == 0


def test_sync_failure_sets_link_error_state(db, storage_root):
    cid = _seed_collection(db)
    link_id = _seed_link(db, cid)
    client = _fake()
    client.fail_with = NotebookLMAuthError("session expired")
    sync_link(link_id=link_id, db=db, client=client, enqueue=lambda _: None)
    link = db._conn.execute(
        "SELECT status, error_message FROM notebooklm_links WHERE id=?", (link_id,)
    ).fetchone()
    assert link[0] == "error"
    assert "session expired" in link[1]
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `uv run pytest tests/test_notebooklm_sync.py -v -k sync`
Expected: FAIL — no module `sync`.

- [ ] **Step 4: Implement `sync.py`**

Create `src/tui_transcript/services/notebooklm/sync.py`:

```python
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

        # Anything previously imported but missing now -> stale. Only safe when
        # this materia has exactly one linked notebook (else another notebook's
        # imports would be wrongly flagged); with multiple links we skip stale
        # detection — documented v1 limitation.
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
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/test_notebooklm_sync.py -v && uv run pytest tests/test_rag_api.py -q`
Expected: all PASS.

- [ ] **Step 6: Commit**

```bash
git add src/tui_transcript/services/rag/storage.py src/tui_transcript/services/notebooklm/sync.py src/tui_transcript/api/routes/materia_files.py tests/test_notebooklm_sync.py
git commit -m "feat(notebooklm): sync orchestration — materialize sources, idempotent, stale flags"
```

---

### Task 11: Background worker integration + API routes

**Files:**
- Modify: `src/tui_transcript/services/rag/background.py`
- Create: `src/tui_transcript/api/routes/notebooklm.py`
- Modify: `src/tui_transcript/api/main.py` (import + `app.include_router`)
- Modify: `src/tui_transcript/api/schemas.py`
- Test: `tests/test_notebooklm_api.py` (new)

- [ ] **Step 1: Write the failing API tests**

The `client` fixture in `tests/test_rag_api.py` is file-local, so this file gets its own copy (same pattern, post-Task-10 storage patch, plus the fake NotebookLM client; collection id is **1**). Create `tests/test_notebooklm_api.py`:

```python
"""NotebookLM HTTP routes with a fake client injected."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tui_transcript.services.notebooklm import client as nblm_client
from tui_transcript.services.notebooklm.client import FakeNotebookLMClient
from tui_transcript.services.notebooklm.types import NotebookInfo, NotebookSource


@pytest.fixture(autouse=True)
def fake_nblm():
    fake = FakeNotebookLMClient(
        notebooks=[NotebookInfo(id="nb1", title="Redes Neuronales")],
        sources={"nb1": [NotebookSource(id="s1", title="Paper LeNet")]},
        texts={("nb1", "s1"): "convoluciones"},
        notes={},
    )
    nblm_client.set_client(fake)
    yield fake
    nblm_client.set_client(None)


@pytest.fixture()
def client(monkeypatch, tmp_path):
    # Same harness as tests/test_rag_api.py: tmp DB, tmp storage, fake worker.
    from tui_transcript.services.history import HistoryDB
    import tui_transcript.services.rag.storage as rag_storage

    db_path = tmp_path / "h.db"
    monkeypatch.setattr("tui_transcript.services.history.DB_PATH", db_path)
    monkeypatch.setattr(rag_storage, "MATERIA_FILES_ROOT", tmp_path / "files")

    from tui_transcript.services.rag import background
    from tui_transcript.services.rag.embedder import FakeEmbedder
    from tui_transcript.services.rag.store import FakeVectorStore

    background.shutdown()
    real_start = background.start

    def fake_start(*, db=None, embedder=None, store=None):
        real_start(
            db=db,
            embedder=embedder or FakeEmbedder(),
            store=store or FakeVectorStore(),
        )

    monkeypatch.setattr(background, "start", fake_start)

    from tui_transcript.api.main import app

    db = HistoryDB(db_path)
    db._conn.execute(
        "INSERT INTO collections (name, collection_type, description, created_at, updated_at) "
        "VALUES ('M', 'course', '', '2026-06-10', '2026-06-10')"
    )
    db._conn.commit()
    db.close()

    with TestClient(app) as c:
        yield c
    background.shutdown()


def test_status_reports_shape(client):
    res = client.get("/api/notebooklm/status")
    assert res.status_code == 200
    assert set(res.json()) == {"session_saved", "reachable", "error"}


def test_list_notebooks(client):
    res = client.get("/api/notebooklm/notebooks")
    assert res.status_code == 200
    assert res.json() == [{"id": "nb1", "title": "Redes Neuronales"}]


def test_link_sync_and_unlink_flow(client):
    # link
    res = client.post(
        "/api/materias/1/notebooklm-links", json={"notebook_id": "nb1"}
    )
    assert res.status_code == 201, res.text
    link = res.json()
    assert link["notebook_title"] == "Redes Neuronales"
    assert link["status"] == "linked"

    # duplicate link -> 409
    res = client.post(
        "/api/materias/1/notebooklm-links", json={"notebook_id": "nb1"}
    )
    assert res.status_code == 409

    # list links
    res = client.get("/api/materias/1/notebooklm-links")
    assert res.status_code == 200
    assert len(res.json()) == 1

    # sync -> 202 (job runs on the fake-backed worker)
    res = client.post(f"/api/notebooklm-links/{link['id']}/sync")
    assert res.status_code == 202

    # unlink succeeds; imported files (if any landed yet) stay
    res = client.delete(f"/api/materias/1/notebooklm-links/{link['id']}")
    assert res.status_code == 200


def test_link_unknown_notebook_404(client):
    res = client.post(
        "/api/materias/1/notebooklm-links", json={"notebook_id": "nope"}
    )
    assert res.status_code == 404
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_notebooklm_api.py -v`
Expected: FAIL — 404s (router not registered).

- [ ] **Step 3: Add schemas**

Append to `src/tui_transcript/api/schemas.py`:

```python
class NotebookLMStatus(BaseModel):
    session_saved: bool
    reachable: bool
    error: str | None


class NotebookEntry(BaseModel):
    id: str
    title: str


class NotebookLMLinkCreate(BaseModel):
    notebook_id: str


class NotebookLMLinkEntry(BaseModel):
    id: int
    collection_id: int
    notebook_id: str
    notebook_title: str
    status: str
    error_message: str | None
    last_synced_at: str | None
    created_at: str
```

- [ ] **Step 4: Implement the routes**

Create `src/tui_transcript/api/routes/notebooklm.py`:

```python
"""NotebookLM link management. Read path goes through the injected client."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException

from tui_transcript.api.schemas import (
    NotebookEntry,
    NotebookLMLinkCreate,
    NotebookLMLinkEntry,
    NotebookLMStatus,
)
from tui_transcript.services.history import HistoryDB
from tui_transcript.services.notebooklm import auth
from tui_transcript.services.notebooklm.client import get_client
from tui_transcript.services.notebooklm.types import NotebookLMError
from tui_transcript.services.rag import background

router = APIRouter(tags=["notebooklm"])

_LINK_COLS = (
    "id, collection_id, notebook_id, notebook_title, status, "
    "error_message, last_synced_at, created_at"
)


def _row_to_link(r) -> NotebookLMLinkEntry:
    return NotebookLMLinkEntry(
        id=r[0],
        collection_id=r[1],
        notebook_id=r[2],
        notebook_title=r[3],
        status=r[4],
        error_message=r[5],
        last_synced_at=r[6],
        created_at=r[7],
    )


@router.get("/notebooklm/status", response_model=NotebookLMStatus)
def status() -> NotebookLMStatus:
    session_saved = auth.session_exists()
    if not session_saved:
        return NotebookLMStatus(session_saved=False, reachable=False, error=None)
    try:
        get_client().list_notebooks()
        return NotebookLMStatus(session_saved=True, reachable=True, error=None)
    except Exception as exc:
        return NotebookLMStatus(session_saved=True, reachable=False, error=str(exc))


@router.get("/notebooklm/notebooks", response_model=list[NotebookEntry])
def list_notebooks() -> list[NotebookEntry]:
    try:
        return [
            NotebookEntry(id=n.id, title=n.title) for n in get_client().list_notebooks()
        ]
    except NotebookLMError as exc:
        raise HTTPException(503, str(exc))


@router.get(
    "/materias/{collection_id}/notebooklm-links",
    response_model=list[NotebookLMLinkEntry],
)
def list_links(collection_id: int) -> list[NotebookLMLinkEntry]:
    db = HistoryDB()
    try:
        rows = db._conn.execute(
            f"SELECT {_LINK_COLS} FROM notebooklm_links WHERE collection_id=? "
            "ORDER BY created_at",
            (collection_id,),
        ).fetchall()
        return [_row_to_link(r) for r in rows]
    finally:
        db.close()


@router.post(
    "/materias/{collection_id}/notebooklm-links",
    response_model=NotebookLMLinkEntry,
    status_code=201,
)
def create_link(collection_id: int, body: NotebookLMLinkCreate) -> NotebookLMLinkEntry:
    db = HistoryDB()
    try:
        if db._conn.execute(
            "SELECT 1 FROM collections WHERE id=?", (collection_id,)
        ).fetchone() is None:
            raise HTTPException(404, f"Collection {collection_id} not found")
        try:
            notebooks = {n.id: n for n in get_client().list_notebooks()}
        except NotebookLMError as exc:
            raise HTTPException(503, str(exc))
        nb = notebooks.get(body.notebook_id)
        if nb is None:
            raise HTTPException(404, f"Notebook {body.notebook_id} not found")
        try:
            cur = db._conn.execute(
                "INSERT INTO notebooklm_links "
                "(collection_id, notebook_id, notebook_title, status, created_at) "
                "VALUES (?, ?, ?, 'linked', ?)",
                (
                    collection_id,
                    nb.id,
                    nb.title,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(409, "Notebook ya vinculado a esta materia")
        db._conn.commit()
        row = db._conn.execute(
            f"SELECT {_LINK_COLS} FROM notebooklm_links WHERE id=?",
            (cur.lastrowid,),
        ).fetchone()
        return _row_to_link(row)
    finally:
        db.close()


@router.delete("/materias/{collection_id}/notebooklm-links/{link_id}")
def delete_link(collection_id: int, link_id: int) -> dict:
    """Unlink only — imported files stay (user deletes them individually)."""
    db = HistoryDB()
    try:
        cur = db._conn.execute(
            "DELETE FROM notebooklm_links WHERE id=? AND collection_id=?",
            (link_id, collection_id),
        )
        db._conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(404, f"Link {link_id} not in materia {collection_id}")
        return {"ok": True}
    finally:
        db.close()


@router.post("/notebooklm-links/{link_id}/sync", status_code=202)
def sync_link_route(link_id: int) -> dict:
    db = HistoryDB()
    try:
        row = db._conn.execute(
            "SELECT status FROM notebooklm_links WHERE id=?", (link_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(404, f"Link {link_id} not found")
        if row[0] == "syncing":
            raise HTTPException(409, "Sync ya en curso")
        background.enqueue_sync_notebooklm(link_id)
        return {"ok": True}
    finally:
        db.close()
```

- [ ] **Step 5: Wire the background worker**

In `src/tui_transcript/services/rag/background.py`:

1. Add enqueue function (after `enqueue_reindex_transcript`):

```python
def enqueue_sync_notebooklm(link_id: int) -> None:
    if _queue is None:
        raise RuntimeError("worker not started")
    _queue.put_nowait(("sync_notebooklm", {"link_id": link_id}))
```

2. Add a dispatch branch in `_dispatch`:

```python
    elif kind == "sync_notebooklm":
        from tui_transcript.services.notebooklm.client import get_client
        from tui_transcript.services.notebooklm.sync import sync_link

        sync_link(
            db=_db,
            client=get_client(),
            enqueue=enqueue_ingest_file,
            **kwargs,
        )
```

3. Extend `_recover_stuck_jobs` (links stuck in `syncing` after a crash become retriable errors):

```python
def _recover_stuck_jobs() -> None:
    assert _db is not None
    rows = _db._conn.execute(
        "SELECT id FROM materia_files WHERE status IN ('extracting', 'embedding')"
    ).fetchall()
    for (file_id,) in rows:
        enqueue_ingest_file(file_id)
    _db._conn.execute(
        "UPDATE notebooklm_links SET status='error', "
        "error_message='Sync interrumpido por reinicio' WHERE status='syncing'"
    )
    _db._conn.commit()
```

4. In `src/tui_transcript/api/main.py`, add `notebooklm` to the `from tui_transcript.api.routes import (...)` list and register it where the other routers are included (find the existing `app.include_router(materia_files.router, prefix="/api")` block and mirror it):

```python
app.include_router(notebooklm.router, prefix="/api")
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `uv run pytest tests/test_notebooklm_api.py tests/test_rag_background.py -v`
Expected: all PASS.

- [ ] **Step 7: Commit**

```bash
git add src/tui_transcript/services/rag/background.py src/tui_transcript/api/routes/notebooklm.py src/tui_transcript/api/main.py src/tui_transcript/api/schemas.py tests/test_notebooklm_api.py
git commit -m "feat(api): notebooklm link/sync routes + background sync job"
```

---

### Task 12: Real client, CLI script, live test, pyproject

**Files:**
- Create: `src/tui_transcript/services/notebooklm/real.py`
- Modify: `pyproject.toml`
- Test: `tests/test_notebooklm_live.py` (opt-in)

- [ ] **Step 1: Add dependency + script + marker + dep group**

```bash
uv add notebooklm-py
```

Then edit `pyproject.toml`:

```toml
[project.scripts]
tui-transcript = "tui_transcript.app:main"
tui-transcript-api = "tui_transcript.api.main:run"
tui-transcript-mcp = "tui_transcript_mcp.server:main"
tui-transcript-nblm = "tui_transcript.services.notebooklm.auth:main"

[dependency-groups]
dev = [
    "httpx>=0.28.1",
    "pytest>=9.0.3",
    "pytest-asyncio>=0.23",
    "reportlab>=4.0",
]
nblm-auth = [
    "notebooklm-py[browser]",
]

[tool.pytest.ini_options]
asyncio_mode = "auto"
markers = [
    "openai: integration test that hits the live OpenAI API; opt-in via -m openai",
    "notebooklm: integration test that hits live NotebookLM with a saved session; opt-in via -m notebooklm",
]
```

Run: `uv sync && uv run tui-transcript-nblm status`
Expected: prints "Sin sesión..." and exits 1 (or OK if a session exists).

- [ ] **Step 2: VERIFY the installed notebooklm-py API surface before writing `real.py`**

The library is unofficial and the exact call names must come from the installed version, not from this plan:

```bash
uv run python -c "import notebooklm; print(notebooklm.__version__); print([n for n in dir(notebooklm) if not n.startswith('_')])"
uv run python -m pydoc notebooklm | head -80
```

Also read its README: `https://github.com/teng-lin/notebooklm-py` (the client class, how to construct it from a saved `storage_state.json`, how to list notebooks/sources, fetch source fulltext, and read notes, plus what `login` helper it exports for `auth._cmd_login`). Update `auth._cmd_login` if the import path differs from `from notebooklm import login`.

- [ ] **Step 3: Implement `real.py` against the verified API**

Create `src/tui_transcript/services/notebooklm/real.py` with this shape, substituting the verified calls (the wrapper contract is fixed by `types.NotebookLMClient`; only the bodies adapt):

```python
"""Real notebooklm-py adapter. Unofficial API — keep every import lazy and
wrap every failure in NotebookLMError/NotebookLMAuthError so callers never
see notebooklm-py exception types."""

from __future__ import annotations

from tui_transcript.services.notebooklm import auth
from tui_transcript.services.notebooklm.types import (
    NotebookInfo,
    NotebookLMAuthError,
    NotebookLMError,
    NotebookSource,
)


class RealNotebookLMClient:
    def __init__(self) -> None:
        if not auth.session_exists():
            raise NotebookLMAuthError(
                "Sin sesión de NotebookLM. Ejecuta: "
                "uv run --group nblm-auth tui-transcript-nblm login"
            )
        try:
            # Substitute the verified constructor, e.g.:
            # from notebooklm import NotebookLMClient as _Client
            # self._c = _Client(storage_state=str(auth.storage_state_path()))
            from notebooklm import NotebookLMClient as _Client  # type: ignore

            self._c = _Client(storage_state=str(auth.storage_state_path()))
        except Exception as exc:
            raise NotebookLMError(f"No se pudo iniciar notebooklm-py: {exc}") from exc

    def list_notebooks(self) -> list[NotebookInfo]:
        try:
            return [NotebookInfo(id=n.id, title=n.title) for n in self._c.list_notebooks()]
        except Exception as exc:
            raise self._wrap(exc)

    def list_sources(self, notebook_id: str) -> list[NotebookSource]:
        try:
            return [
                NotebookSource(id=s.id, title=s.title)
                for s in self._c.list_sources(notebook_id)
            ]
        except Exception as exc:
            raise self._wrap(exc)

    def get_source_text(self, notebook_id: str, source_id: str) -> str:
        try:
            return self._c.get_source_fulltext(notebook_id, source_id) or ""
        except Exception as exc:
            raise self._wrap(exc)

    def get_notebook_notes(self, notebook_id: str) -> str:
        try:
            notes = self._c.list_notes(notebook_id)
            return "\n\n---\n\n".join(n.content for n in notes) if notes else ""
        except Exception as exc:
            raise self._wrap(exc)

    @staticmethod
    def _wrap(exc: Exception) -> NotebookLMError:
        msg = str(exc)
        if "auth" in msg.lower() or "login" in msg.lower() or "401" in msg:
            return NotebookLMAuthError(msg)
        return NotebookLMError(msg)
```

- [ ] **Step 4: Write the opt-in live smoke test**

Create `tests/test_notebooklm_live.py`:

```python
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
```

- [ ] **Step 5: Verify default suite stays offline + live test runs if session exists**

Run: `uv run pytest -q` → all pass, `notebooklm`-marked tests deselected/skipped.
Run (only if you have logged in): `uv run pytest -m notebooklm -v` → PASS or explicit skip. If the real API calls fail here, fix `real.py` mappings against the README from Step 2 — this is the designated place where the unofficial API gets pinned.

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml uv.lock src/tui_transcript/services/notebooklm/real.py tests/test_notebooklm_live.py
git commit -m "feat(notebooklm): real notebooklm-py adapter, login CLI, opt-in live test"
```

---

### Task 13: Frontend — accept types, badges, NotebookLM card

**Files:**
- Modify: `frontend/src/api/rag.ts`
- Create: `frontend/src/api/notebooklm.ts`
- Modify: `frontend/src/components/MateriaFiles.tsx`
- Create: `frontend/src/components/NotebookLMCard.tsx`
- Modify: `frontend/src/pages/CourseDetail.tsx` (~line 267)

No frontend tests (project convention). Verification is `npm run build` + manual smoke.

- [ ] **Step 1: Update `rag.ts` types**

In `frontend/src/api/rag.ts`:

```ts
export interface MateriaFileEntry {
  id: number;
  collection_id: number;
  filename: string;
  mime_type: string;
  size_bytes: number;
  status: 'pending' | 'extracting' | 'embedding' | 'indexed' | 'error';
  error_message: string | null;
  uploaded_at: string;
  indexed_at: string | null;
  origin: 'upload' | 'notebooklm';
  stale: boolean;
}

export interface RagSearchHit {
  text: string;
  score: number;
  collection_id: number;
  collection_name: string;
  source_type: 'pdf' | 'office' | 'note' | 'notebooklm' | 'transcript';
  source_label: string;
  source_id: string;
  page_number: number | null;
  section_label: string | null;
  chunk_index: number;
}
```

- [ ] **Step 2: Create `frontend/src/api/notebooklm.ts`**

```ts
const API_BASE = '/api';

export interface NotebookLMStatus {
  session_saved: boolean;
  reachable: boolean;
  error: string | null;
}

export interface NotebookEntry {
  id: string;
  title: string;
}

export interface NotebookLMLinkEntry {
  id: number;
  collection_id: number;
  notebook_id: string;
  notebook_title: string;
  status: 'linked' | 'syncing' | 'error';
  error_message: string | null;
  last_synced_at: string | null;
  created_at: string;
}

async function jsonOrThrow<T>(res: Response, fallback: string): Promise<T> {
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error((err as { detail?: string }).detail || fallback);
  }
  return res.json();
}

export async function getNotebookLMStatus(): Promise<NotebookLMStatus> {
  return jsonOrThrow(await fetch(`${API_BASE}/notebooklm/status`), 'Status failed');
}

export async function listNotebooks(): Promise<NotebookEntry[]> {
  return jsonOrThrow(await fetch(`${API_BASE}/notebooklm/notebooks`), 'List failed');
}

export async function listNotebookLinks(
  collectionId: number,
): Promise<NotebookLMLinkEntry[]> {
  return jsonOrThrow(
    await fetch(`${API_BASE}/materias/${collectionId}/notebooklm-links`),
    'List links failed',
  );
}

export async function createNotebookLink(
  collectionId: number,
  notebookId: string,
): Promise<NotebookLMLinkEntry> {
  return jsonOrThrow(
    await fetch(`${API_BASE}/materias/${collectionId}/notebooklm-links`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ notebook_id: notebookId }),
    }),
    'Link failed',
  );
}

export async function deleteNotebookLink(
  collectionId: number,
  linkId: number,
): Promise<void> {
  const res = await fetch(
    `${API_BASE}/materias/${collectionId}/notebooklm-links/${linkId}`,
    { method: 'DELETE' },
  );
  if (!res.ok) throw new Error('Unlink failed');
}

export async function syncNotebookLink(linkId: number): Promise<void> {
  const res = await fetch(`${API_BASE}/notebooklm-links/${linkId}/sync`, {
    method: 'POST',
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error((err as { detail?: string }).detail || 'Sync failed');
  }
}
```

- [ ] **Step 3: Update `MateriaFiles.tsx`**

Three edits:

1. `const ACCEPT = '.pdf,.pptx,.docx,.xlsx,.md,.txt';`
2. Button label `Subir PDF` → `Subir archivos`; empty-state text → `No hay archivos en esta materia. Sube PDFs, presentaciones, documentos o apuntes.`
3. In the file row (inside the `files.map` card, next to the size/status line), render origin + stale badges:

```tsx
<p className="text-xs text-muted-foreground">
  {formatSize(f.size_bytes)} · {f.status}
  {f.origin === 'notebooklm' ? ' · NotebookLM' : ''}
  {f.stale ? ' · ya no está en NotebookLM' : ''}
  {f.error_message ? ` — ${f.error_message}` : ''}
</p>
```

- [ ] **Step 4: Create `frontend/src/components/NotebookLMCard.tsx`**

```tsx
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { AlertCircle, BookOpen, Link2, Loader2, RefreshCw, Trash2 } from 'lucide-react';
import {
  createNotebookLink,
  deleteNotebookLink,
  getNotebookLMStatus,
  listNotebookLinks,
  listNotebooks,
  syncNotebookLink,
  type NotebookLMLinkEntry,
} from '@/api/notebooklm';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';

function LinkRow({
  link,
  collectionId,
}: {
  link: NotebookLMLinkEntry;
  collectionId: number;
}) {
  const queryClient = useQueryClient();
  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ['notebooklm-links', collectionId] });
    queryClient.invalidateQueries({ queryKey: ['materia-files', collectionId] });
  };
  const syncMutation = useMutation({
    mutationFn: () => syncNotebookLink(link.id),
    onSettled: invalidate,
  });
  const unlinkMutation = useMutation({
    mutationFn: () => deleteNotebookLink(collectionId, link.id),
    onSettled: invalidate,
  });
  return (
    <Card className="py-0">
      <CardContent className="px-4 py-3 flex items-center gap-3">
      <BookOpen className="size-4 text-muted-foreground shrink-0" />
      <div className="flex-1 min-w-0">
        <p className="text-sm font-medium truncate">{link.notebook_title}</p>
        <p className="text-xs text-muted-foreground">
          {link.status === 'syncing'
            ? 'Sincronizando…'
            : link.last_synced_at
              ? `Última sincronización: ${new Date(link.last_synced_at).toLocaleString()}`
              : 'Sin sincronizar'}
          {link.error_message ? ` — ${link.error_message}` : ''}
        </p>
      </div>
      {link.status === 'error' && (
        <AlertCircle className="size-4 text-destructive shrink-0" />
      )}
      <Button
        variant="outline"
        size="sm"
        onClick={() => syncMutation.mutate()}
        disabled={syncMutation.isPending || link.status === 'syncing'}
      >
        {link.status === 'syncing' ? (
          <Loader2 className="size-3.5 mr-1.5 animate-spin" />
        ) : (
          <RefreshCw className="size-3.5 mr-1.5" />
        )}
        Sincronizar
      </Button>
      <Button
        variant="ghost"
        size="icon"
        className="size-7 text-muted-foreground hover:text-destructive"
        onClick={() => unlinkMutation.mutate()}
        disabled={unlinkMutation.isPending}
      >
        <Trash2 className="size-3.5" />
      </Button>
      </CardContent>
    </Card>
  );
}

export function NotebookLMCard({ collectionId }: { collectionId: number }) {
  const queryClient = useQueryClient();
  const [picking, setPicking] = useState(false);

  const { data: status } = useQuery({
    queryKey: ['notebooklm-status'],
    queryFn: getNotebookLMStatus,
    staleTime: 60_000,
  });

  const { data: links = [] } = useQuery({
    queryKey: ['notebooklm-links', collectionId],
    queryFn: () => listNotebookLinks(collectionId),
    refetchInterval: (q) => {
      const items = (q.state.data ?? []) as NotebookLMLinkEntry[];
      return items.some((l) => l.status === 'syncing') ? 2000 : false;
    },
  });

  const { data: notebooks = [], isLoading: loadingNotebooks } = useQuery({
    queryKey: ['notebooklm-notebooks'],
    queryFn: listNotebooks,
    enabled: picking && Boolean(status?.session_saved),
  });

  const linkMutation = useMutation({
    mutationFn: (notebookId: string) => createNotebookLink(collectionId, notebookId),
    onSettled: () => {
      setPicking(false);
      queryClient.invalidateQueries({ queryKey: ['notebooklm-links', collectionId] });
    },
  });

  const linkedIds = new Set(links.map((l) => l.notebook_id));
  const candidates = notebooks.filter((n) => !linkedIds.has(n.id));

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-base font-semibold">NotebookLM</h2>
        <Button
          variant="outline"
          size="sm"
          onClick={() => setPicking((v) => !v)}
          disabled={!status?.session_saved}
        >
          <Link2 className="size-3.5 mr-1.5" />
          Vincular notebook
        </Button>
      </div>

      {status && !status.session_saved && (
        <p className="text-xs text-muted-foreground">
          Sin sesión de NotebookLM. En una terminal:{' '}
          <code className="font-mono">uv run --group nblm-auth tui-transcript-nblm login</code>
        </p>
      )}
      {status?.session_saved && status.error && (
        <p className="text-xs text-destructive">
          NotebookLM no responde: {status.error}
        </p>
      )}

      {picking && (
        <Card className="py-0">
          <CardContent className="px-4 py-3 space-y-2">
            {loadingNotebooks ? (
              <Loader2 className="size-4 animate-spin text-muted-foreground" />
            ) : candidates.length === 0 ? (
              <p className="text-xs text-muted-foreground italic">
                No hay notebooks disponibles para vincular.
              </p>
            ) : (
              candidates.map((n) => (
                <button
                  key={n.id}
                  className="block w-full text-left text-sm hover:underline"
                  onClick={() => linkMutation.mutate(n.id)}
                  disabled={linkMutation.isPending}
                >
                  {n.title}
                </button>
              ))
            )}
          </CardContent>
        </Card>
      )}

      {links.map((l) => (
        <LinkRow key={l.id} link={l} collectionId={collectionId} />
      ))}
    </div>
  );
}
```

- [ ] **Step 5: Mount in `CourseDetail.tsx`**

At the import block: `import { NotebookLMCard } from '@/components/NotebookLMCard';`

Change line ~267 from:

```tsx
{activeTab === 'archivos' && <MateriaFiles collectionId={collection.id} />}
```

to:

```tsx
{activeTab === 'archivos' && (
  <div className="space-y-6">
    <NotebookLMCard collectionId={collection.id} />
    <MateriaFiles collectionId={collection.id} />
  </div>
)}
```

- [ ] **Step 6: Build + lint**

Run: `cd frontend && npm run build && npm run lint`
Expected: build succeeds, no new lint errors.

- [ ] **Step 7: Manual smoke (backend + frontend)**

Run `uv run tui-transcript-api` and `cd frontend && npm run dev`, open a materia → Archivos:
- Upload a `.md` and a `.pptx` → both index, status chips progress to `indexed`.
- NotebookLM card shows the no-session hint (or the picker if logged in).
- `curl -s localhost:8000/api/notebooklm/status` returns JSON.

- [ ] **Step 8: Commit**

```bash
git add frontend/src/api/rag.ts frontend/src/api/notebooklm.ts frontend/src/components/MateriaFiles.tsx frontend/src/components/NotebookLMCard.tsx frontend/src/pages/CourseDetail.tsx
git commit -m "feat(frontend): multi-format upload, origin/stale badges, NotebookLM card"
```

---

### Task 14: Docs + final verification

**Files:**
- Modify: `README.md`

- [ ] **Step 1: Document the new capabilities in README.md**

Add under the existing API endpoint list:

```markdown
### Materia files & NotebookLM

Upload PDFs, PowerPoint, Word, Excel, Markdown and plain-text notes per materia
(`Archivos` tab) — everything is chunked, embedded, and searchable via RAG + MCP.

To import a NotebookLM notebook into a materia:

1. One-time login: `uv run --group nblm-auth tui-transcript-nblm login`
2. In the web app: materia → Archivos → NotebookLM → Vincular notebook → Sincronizar

NotebookLM access uses the unofficial `notebooklm-py` library; if Google changes
their internals, syncs fail with a visible error (already-imported content stays
indexed). Check session state with `uv run tui-transcript-nblm status`.
```

- [ ] **Step 2: Full suite + build, one last time**

```bash
uv run pytest -q
cd frontend && npm run build
```

Expected: everything green.

- [ ] **Step 3: Commit**

```bash
git add README.md
git commit -m "docs: universal ingestion usage (multi-format upload + NotebookLM import)"
```

---

## Out of scope (per spec — do not build)

- `.ipynb` / URL / YouTube ingestion, auto-sync, push-to-NotebookLM, live "ask NotebookLM" MCP tool, concept extraction / knowledge graph, reranker/hybrid search, multi-user.
