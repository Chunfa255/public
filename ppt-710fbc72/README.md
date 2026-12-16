# Academic PPT Template & Layout Adapter (`ppt-710fbc72`)

Harbor Agent Skill for **Academic Presentation Template and Layout Adaptation** (Bohrium Agentic Science Playground `ppt-710fbc72`).

## Directory Contents

- [SKILL.md](./SKILL.md) — Main Agent skill instructions, YAML frontmatter, 5-step workflow (including hybrid/in-place edit escape hatch), and exception handling rules.
- [SUBMISSION.md](./SUBMISSION.md) — Challenge deliverable overview (problem framing, architecture, scope limits, and honest local synthetic verification summary).
- [GITHUB_URL.txt](./GITHUB_URL.txt) — Public GitHub repository link for this skill.
- [resources/layout_rules.json](./resources/layout_rules.json) — Deterministic typography ladder, spacing, CJK/Latin metric-equivalent font fallbacks, and XML/PNG/WCAG audit thresholds consumed directly by `build_deck.py` and `audit_output.py`.
- [resources/output_schema.md](./resources/output_schema.md) — Authoring spec for `deck_spec.json` and provenance contract for `/app/output/result.json`.
- [examples/minimal_example.md](./examples/minimal_example.md) — Illustrative end-to-end CLI invocation, `deck_spec.json`, and `audit_report.json` example.
- `scripts/` — 6 deterministic, low-stdout Python 3 scripts (`sys.dont_write_bytecode = True`):
  1. `inspect_case.py` — Parses `/input/case.json`, `task.md`, `slide-workorder.json`, `material.json`, and `resources.yaml`; classifies `.pptx`/`.potx` templates, starting decks, papers, and figures; extracts `output_contract_keys` (list, dict, JSON Schema `properties`/`required`); emits `case_brief.json` + compact `case_brief.md`.
  2. `inspect_materials.py` — Extracts target `.pptx`/`.potx` primary slide master (`slide_masters[0]`), layouts, per-layout `<p:bg>` + `p:clrMap`/`p:clrMapOvr` light/dark resolution, master logos/header-footer decor zones, starting deck grouped shapes/`PlaceholderPicture` images/native chart series, and reading-order paper blocks (`[pXX_bYYY]`) across PDF/MD/TXT/JSON sources.
  3. `build_deck.py` — Builds an editable `.pptx` directly on top of the target `.pptx`/`.potx` template, safely pruning sample slides and dangling `<p14:sectionLst>` XML refs, enforcing per-layout WCAG ≥ 4.5:1 contrast, zero double-bullets (`<a:buNone/>`), native OOXML sub/superscripts, collision-safe two-column and `Picture with Caption` layout mapping (including simultaneous `callout` clamping), hashed PDF `crop_bbox` rasterization, optimal multi-figure grids, content-weighted tables with actual-height caption placement, master-logo-aware footers, and speaker notes.
  4. `render_deck.py` — Exports `.pptx` → `.pdf` via isolated headless LibreOffice (`soffice`), renders numerically ordered slide PNG previews (`pymupdf` or `pdftoppm` + `pdfinfo`/PNG-count page fallback), cleans stale outputs on re-run, and checks font substitutions strictly on actively used script fonts.
  5. `emit_result.py` — Deterministically assembles and self-verifies contract-compliant `/app/output/result.json` (`contract_ok=True/False`, supporting `--audit`, `--pptx` hybrid mode without `--manifest`, `--extra-json`, and `--contract-map`, without fabricating silent `[]` stubs or unverified `master_inheritance_verified`) plus `evidence_map.md` and `change_log.md`.
  6. `audit_output.py` — Non-blocking (advisory) auditor checking XML theme & master inheritance, `p:clrMapOvr` contrast, `PlaceholderPicture` distortion, title/shape bounds & overlaps, independent text overflow, CJK/EN (including unspaced mixed `及Fig. 3` / `见Table 2`) figure-citation consistency, unfinished placeholder token leaks, rendered PNG blanks/edge-clip/missing-image metrics, and `result.json` contract completeness.

## Scope & Known Limitations
- Theme and master color/decor extraction currently inspects the primary slide master (`slide_masters[0]`); multi-master templates inherit all masters intact on save, though per-layout overrides (`<p:bg>`, `<p:clrMapOvr>`) are resolved relative to the primary theme.
- `crop_bbox` applies to PDF figures (1-based `pdf_page`, coordinates in PDF points) and is logged as ignored on raster `.png`/`.jpg` inputs.
- For targeted edits on an existing deck preserving native editable PowerPoint charts/diagrams, use the hybrid `python-pptx` escape hatch documented in [SKILL.md](./SKILL.md).

## Runtime Dependencies
- Python 3.10+ with `python-pptx`, `Pillow`, `pymupdf` (optional for PDF extraction/rendering), and `lxml`.
- Optional system tools (used automatically when present): `soffice` (LibreOffice), `pdftoppm`, `pdfinfo`, `pdffonts`, `pdftotext`, `fc-list`, `rsvg-convert`, `inkscape`, `tesseract`.
