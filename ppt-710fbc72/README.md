# Academic PPT Template & Layout Adapter (`ppt-710fbc72`)

Harbor Agent Skill for **Academic Presentation Template and Layout Adaptation** (Bohrium Agentic Science Playground `ppt-710fbc72`).

## Directory Contents

- [SKILL.md](./SKILL.md) — Main Agent skill instructions, YAML frontmatter, 5-step workflow, and exception handling rules.
- [SUBMISSION.md](./SUBMISSION.md) — Challenge deliverable overview (problem framing, architecture, and local synthetic verification summary).
- [GITHUB_URL.txt](./GITHUB_URL.txt) — Public GitHub repository link for this skill.
- [resources/layout_rules.json](./resources/layout_rules.json) — Bounded typography ladder, spacing ratios, metric-equivalent font fallbacks, and XML/PNG audit thresholds.
- [resources/output_schema.md](./resources/output_schema.md) — Concise `deck_spec.json` authoring spec and `/app/output/result.json` provenance contract.
- [examples/minimal_example.md](./examples/minimal_example.md) — Illustrative end-to-end CLI invocation, `deck_spec.json`, and `audit_report.json` example.
- `scripts/` — 5 deterministic, low-stdout Python 3 scripts:
  1. `inspect_case.py` — Parses `/input/case.json` & `task.md`, classifies templates/source decks/papers/figures, probes tools & installed fonts (`fc-list`).
  2. `inspect_materials.py` — Extracts target template masters/layouts/placeholders/theme XML, source deck text/tables/notes/images (with distortion detection), and reading-order paper blocks (`[pXX_bYYY]`).
  3. `build_deck.py` — Builds an editable `.pptx` directly on top of the target template with true master inheritance, safe placeholder geometry, bounded typography ladder, aspect-ratio-locked figures, theme-styled tables, consistent footers/slide numbers, and speaker notes.
  4. `render_deck.py` — Exports `.pptx` → `.pdf` via isolated headless LibreOffice (`soffice`), renders per-slide PNG previews, and detects PDF font substitutions.
  5. `audit_output.py` — Non-blocking (advisory) auditor checking XML master inheritance, bounds/overlaps/collapsed boxes, font floors, image distortion, rendered PNG blanks/edge clipping/missing images, and `result.json` contract compliance.

## Runtime Dependencies

Designed for the Harbor scientific Python & Office rendering environment:
- Python 3.10+ with `python-pptx`, `Pillow`, `pymupdf` (`fitz`), and `lxml`.
- Optional system tools (used automatically when present): `soffice` (LibreOffice), `pdftoppm`, `pdffonts`, `pdftotext`, `fc-list`, `rsvg-convert`.

## Quick Start

See [SKILL.md](./SKILL.md) and [examples/minimal_example.md](./examples/minimal_example.md) for the exact 5-step CLI commands.
