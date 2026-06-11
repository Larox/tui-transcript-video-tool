# Universal Ingestion — Design Spec

**Date:** 2026-06-10
**Status:** Approved
**Branch:** `claude/upbeat-albattani-ff0acb`
**Scope:** Day-1 sources: Office docs (pptx/docx/xlsx), Markdown/plain-text notes, NotebookLM import. PDFs and transcripts already work. Deferred: `.ipynb`, URLs/YouTube, knowledge graph (next spec).

---

## Overview

Extend the per-materia RAG layer so every study source — not just PDFs and class transcripts — joins the same index. Two additions:

1. A **markitdown-based extractor** registered in the existing extractor registry for Office and Markdown formats.
2. A **NotebookLM connector** that imports a notebook's sources and generated notes into a materia as ordinary files.

**Core premise ("materialize, then extract"):** every source becomes a file in `materia_files` storage and flows through the one existing pipeline (extract → chunk → embed → sqlite-vec). NotebookLM content is not federated at query time; it is downloaded once and indexed locally. The tool owns all data — this is what makes the upcoming knowledge-graph spec (and later agents) possible.

**Strategic stance on NotebookLM (decided in brainstorming):** native-first; NotebookLM is *another source*, not the brain. The unofficial `notebooklm-py` library is quarantined in one module so its breakage can never affect ingestion of other sources or anything downstream.

---

## Approach

Approach chosen: **A — materialize, then extract** (over B: bespoke per-format extractors — 4× the code for marginal citation gains; and C: live NotebookLM federation — slow, fragile at query time, content never joins the index/graph).

```
Uploaded files ──────────────┐
(PDF, Office, MD)            │
                             ├─→ materia_files (status machine) ─→ background worker
NotebookLM ─→ connector ─────┘         │
(sources + notes  writes .md files)    ├─ extractor registry by MIME:
                                       │    application/pdf        → pdf.py        (existing)
                                       │    pptx / docx / xlsx     → office.py     (NEW, markitdown)
                                       │    text/markdown, text/plain → office.py  (NEW)
                                       ├─ chunker  (existing, ~800 chars)
                                       ├─ embedder (existing, OpenAI)
                                       └─ sqlite-vec store (existing)

Class videos → transcript.py → same pipeline (existing, unchanged)
```

**New dependencies:** `markitdown[pptx,docx,xlsx]` (v0.1.x, Python ≥3.10), `notebooklm-py` (v0.7.x, unofficial, Python 3.10–3.14) in the main dependencies. The Playwright-based `notebooklm-py[browser]` extra (~170 MB) is needed only for the one-time login, so it lives in a dedicated uv dependency group: `uv run --group nblm-auth tui-transcript-nblm login`. The runtime never needs Playwright.

---

## Data model

All changes follow the existing startup-migration pattern.

```sql
-- rag_chunk_meta: section provenance for non-PDF sources
ALTER TABLE rag_chunk_meta ADD COLUMN section_label TEXT;   -- e.g. 'Slide 4', '§ Backpropagation'

-- materia_files: track where a file came from
ALTER TABLE materia_files ADD COLUMN origin TEXT NOT NULL DEFAULT 'upload';  -- 'upload' | 'notebooklm'
ALTER TABLE materia_files ADD COLUMN notebooklm_source_id TEXT;              -- idempotent re-sync key
ALTER TABLE materia_files ADD COLUMN stale INTEGER NOT NULL DEFAULT 0;       -- removed upstream in NotebookLM

-- which notebook feeds which materia
CREATE TABLE notebooklm_links (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  collection_id   INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
  notebook_id     TEXT NOT NULL,
  notebook_title  TEXT NOT NULL,
  status          TEXT NOT NULL DEFAULT 'linked',   -- 'linked' | 'syncing' | 'error'
  error_message   TEXT,
  last_synced_at  TEXT,
  created_at      TEXT NOT NULL,
  UNIQUE(collection_id, notebook_id)
);
```

`rag_chunk_meta.source_type` gains values `'office'`, `'note'`, `'notebooklm'` alongside existing `'pdf'` / `'transcript'`. Assignment rule in `ingest.py`: files with `origin='notebooklm'` → `'notebooklm'` regardless of format; otherwise by MIME — `application/pdf` → `'pdf'`, the three Office MIME types → `'office'`, `text/markdown`/`text/plain` → `'note'`. Citation rendering per type:

| source_type | citation example |
|---|---|
| `pdf` | `PDF: cap3_redes.pdf, p.12` |
| `office` | `Slides: tema4.pptx — Slide 7` / `Doc: apuntes.docx — § Regularización` |
| `note` | `Nota: resumen_clase3.md` |
| `notebooklm` | `NotebookLM: <notebook> / <source title>` |
| `transcript` | `Clase: Lección 3 (transcripción)` (existing) |

A notebook links to exactly one materia; a materia may link several notebooks.

---

## Module layout

```
src/tui_transcript/services/rag/extractors/
  office.py            # NEW: markitdown-backed extractor (Office + MD + TXT)
  __init__.py          # registry gains 5 MIME entries → extract_office

src/tui_transcript/services/notebooklm/    # NEW module
  __init__.py
  client.py            # the ONLY file that imports notebooklm-py; thin typed wrapper
  sync.py              # sync orchestration: list sources → fetch fulltext → write files → enqueue ingest
  auth.py              # session storage under ~/.tui_transcript/notebooklm/; login CLI helper

src/tui_transcript/api/routes/notebooklm.py   # NEW routes (below)

frontend/src/components/MateriaFiles.tsx      # extended: accept new types, origin badge, stale badge
frontend/src/components/NotebookLMCard.tsx    # NEW: link notebook, sync button, status, re-auth banner
frontend/src/api/notebooklm.ts                # NEW client

pyproject.toml          # markitdown[pptx,docx,xlsx], notebooklm-py
                        # new script: tui-transcript-nblm = notebooklm CLI (login/status)
```

**Chunker interface change (additive):** `ExtractedSection` and `ChunkOut` gain `section_label: str | None = None`, threaded into `rag_chunk_meta.section_label` by `ingest.py`. PDFs keep `page_number`; the two fields are mutually exclusive in practice but both nullable.

---

## Office/Markdown extractor

- `extract_office(path) -> list[ExtractedSection]`:
  1. Run markitdown → one markdown string.
  2. Split into sections: pptx on slide markers (markitdown emits per-slide separators), docx/md on top-level headings (`#`/`##`).
  3. Each section → `ExtractedSection(text, section_label=...)` where the label is `Slide N` or the heading text (truncated ~60 chars).
  4. No structure found → single section with `section_label=None`. The chunker handles size regardless.
- Registered MIME types: the two `application/vnd.openxmlformats-officedocument.*` types for pptx/docx, the spreadsheet type for xlsx, `text/markdown`, `text/plain`.
- **Upload allowlist = registry keys.** The upload route validates against `REGISTRY.keys()` — one source of truth. Frontend `accept` attribute extends to `.pdf,.pptx,.docx,.xlsx,.md,.txt`.
- xlsx converts to markdown tables; acceptable v1 (tables chunk fine; no per-sheet labels until someone needs them).

---

## NotebookLM connector

**Auth.** One-time CLI login: `uv run tui-transcript-nblm login` opens the notebooklm-py sign-in flow and persists the Google session to `~/.tui_transcript/notebooklm/storage_state.json` (chmod 600). The FastAPI backend only ever *reuses* this saved session — it never drives a browser. `uv run tui-transcript-nblm status` checks validity. On expiry, API calls fail with a typed `AuthExpired` error; the UI shows a banner with the re-login command. Never silent.

**Routes.**

| Route | Purpose |
|---|---|
| `GET  /api/notebooklm/status` | auth ok? library reachable? |
| `GET  /api/notebooklm/notebooks` | list notebooks for the picker |
| `POST /api/materias/{cid}/notebooklm-links` | link notebook to materia `{notebook_id}` |
| `DELETE /api/materias/{cid}/notebooklm-links/{link_id}` | unlink (imported files stay; user deletes them individually if wanted) |
| `POST /api/notebooklm-links/{link_id}/sync` | enqueue sync job; 409 if already syncing |

**Sync job** (runs on the existing background asyncio queue, concurrency 1):

1. Set link `status='syncing'`. List the notebook's sources via `client.py`.
2. For each source: fetch indexed fulltext → write `~/.tui_transcript/materia_files/{cid}/nblm-{source_id}.md` with a small front-matter header (title, notebook, fetched_at) → upsert `materia_files` row keyed on `notebooklm_source_id` (`origin='notebooklm'`, `status='pending'`, `stale=0`) → enqueue normal `ingest_file`.
3. Notebook-level generated notes → one extra file with `notebooklm_source_id = "notes-{notebook_id}"` (file `nblm-notes-{notebook_id}.md`), same flow, `source_type='notebooklm'`.
4. Sources previously imported but no longer in the notebook → set `stale=1` (UI badge "ya no está en NotebookLM"). Never auto-delete; deletion stays manual.
5. Set link `status='linked'`, `last_synced_at=now`. Any exception → `status='error'` + message; partial progress is kept (files already enqueued continue ingesting).

Re-sync is idempotent end to end: file rows upsert by `notebooklm_source_id`, and `ingest_file` already starts by deleting the source's chunks.

**Sync is manual-only in v1** (button per link). No polling of Google on a schedule.

**UI** (CourseDetail → Archivos tab): a NotebookLM card listing linked notebooks with last-sync time, Sync/Unlink buttons, link-notebook picker (from `GET /notebooks`), error banner with retry, auth banner when the session is expired. Imported files appear in the existing files list with an origin badge.

---

## Error handling

- Per-file extraction/embedding failures → existing `materia_files` status machine (`error` + message + "Reintentar").
- Connector/API failures → `notebooklm_links.status='error'` + message + retry button.
- Auth expiry → dedicated state on `/api/notebooklm/status`, banner with the exact command to run.
- Existing 2M-token per-source cost cap and $1/day warning apply unchanged to all new source types.
- markitdown runs in-process on user-owned files (trusted input; same posture as pypdf today).

---

## Testing

Offline by default, matching the RAG suite conventions:

- **Extractor unit tests:** checked-in tiny fixtures (`.pptx`, `.docx`, `.xlsx`, `.md`) → assert section counts, labels, text content. Fixtures generated once (python-pptx/docx at authoring time) and committed.
- **Section-splitting tests:** slide-marker split, heading split, no-structure fallback.
- **Connector tests:** `FakeNotebookLMClient` (dict-backed) → sync flow: upsert by source id, idempotent re-sync, stale flagging, notes file, error path, partial-failure behavior. No network.
- **Migration test:** new columns/table exist after startup; existing rows get `origin='upload'`.
- **Auth tests:** missing/expired session → typed error → `/status` reports it.
- One opt-in live test against real NotebookLM (`pytest -m notebooklm`), skipped by default — mirrors the existing `-m openai` marker.
- No frontend tests (existing convention).

---

## Knowledge-graph readiness (explicitly *not* built here)

The graph spec consumes what this spec produces; nothing extra is added now (YAGNI):

- Stable chunk identity already exists: `(source_type, source_id, chunk_index, embedding_model)`.
- `section_label` gives the graph human-readable anchors for concept provenance.
- Concept extraction will be a post-ingest enrichment job reading `rag_chunk_meta` — no hooks needed in this spec's code.

---

## Out of scope (explicit)

- `.ipynb` and `.py` extractors (registry-ready; fast-follow).
- URL / YouTube ingestion (needs a URL input path; fast-follow).
- Auto-scheduled NotebookLM sync; push *to* NotebookLM (import is one-way).
- Live "ask NotebookLM" MCP tool (possible later bonus; not core).
- Concept extraction, knowledge graph, graph UI (next spec, starts after this one).
- Reranker / hybrid search (unchanged from RAG spec).
- Multi-user / auth (unchanged).
