---
name: academic-ppt-template-adapter
description: >
  Academic presentation template and layout adaptation workflow. Use when organizing a research paper
  or migrating an existing academic slide deck into a target PPTX master/layout template while
  preserving true master/placeholder inheritance, readable typography ladders, CJK/Latin font
  consistency, aspect-ratio-locked figures, deck-wide consistency, speaker notes, rendered PDF/PNG
  verification, and slide-level source evidence mapping.
---

# Academic PPT Template & Layout Adapter (`academic-ppt-template-adapter`)

Adapt research papers and existing academic slide decks into a target editable `.pptx` template with verifiable master inheritance, zero figure distortion, font/render fidelity checks, and slide-level evidence provenance.

## Core Design Principles
1. **True Template Inheritance (母版与版式真实继承)**: Always build directly on the target `.pptx` file (`Presentation(template_path)`), preserve its `slideMasters`, `slideLayouts`, `clrScheme`, and `fontScheme`, and populate native placeholders first. Only fall back to safe-box shapes when a required placeholder is absent—and log every fallback in `change_records`.
2. **Readability Over Cramming (可读字号底线)**: Apply the bounded typography ladder (`resources/layout_rules.json`: body ≥ 12pt, captions/footers ≥ 9.5pt). Never shrink text to unreadable sizes to force overflow into a box; trim wording or split into two slides instead.
3. **Zero-Distortion Visuals (图表等比适配与编号一致)**: Fit every figure proportionally inside its container (`0%` aspect-ratio stretch), auto-arrange multi-figure grids with gutters, and align every figure/table label with body citations.
4. **Export Rendering Closed Loop (导出渲染与字体替换核查)**: Export `.pptx` → `.pdf` → per-slide `.png`, compare PPTX declared fonts vs. actual PDF fonts, check page counts, blank/clipped frames, and missing rendered images.
5. **Slide-Level Provenance & Honesty (页级证据映射与诚实标注)**: Ground every claim, number, figure, and table in verbatim source IDs (`paper:pXX_bYYY`, `deck:sXX`). Report missing materials, low-res figures, font fallbacks, or render limits honestly in `uncertainty` and `change_records`—never fabricate scientific data.

## Skill Root & Runtime Paths
Locate the installed skill directory before running commands:
```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -d "$SKILL_DIR/scripts" ] || SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)"
```
Keep intermediate files under `/app/work` and write all final deliverables under `/app/output`.

## Mandatory 5-Step Workflow (Budget-Safe for 64 Requests / 900s)

### Step 1: Inspect Case Contract, Inputs, and Environment
Read `/input/case.json` and `/input/task.md` first—never assume input roles, slide counts, or output filenames from guesses:
```bash
mkdir -p /app/work/materials /app/output/previews
python3 "$SKILL_DIR/scripts/inspect_case.py" \
  --case /input/case.json --task /input/task.md --input-dir /input \
  --out /app/work/case_brief.json
```
Read `/app/work/case_brief.json` and `/input/task.md` to confirm:
- Exact `case_id`, audience, presentation time, target slide count, language, and required `/app/output/` filenames.
- Target template `.pptx` path, optional starting/draft `.pptx` path, source paper `.pdf`/text paths, and standalone figures.
- Installed system fonts (`fc-list`) and Office/PDF tools (`soffice`, `pdftoppm`, `pdffonts`).

### Step 2: Deeply Inspect Template, Starting Deck, and Source Paper
Extract the target template's master/layout geometry, theme colors/fonts, any starting deck content/assets, and reading-order paper blocks with `[pXX_bYYY]` provenance IDs:
```bash
python3 "$SKILL_DIR/scripts/inspect_materials.py" \
  --template "<TARGET_TEMPLATE_PPTX>" \
  [--source-deck "<STARTING_DECK_PPTX>"] \
  [--paper "<PAPER_PDF>"] \
  [--figures "<FIGURES_DIR_OR_FILE>"] \
  --out-dir /app/work/materials
```
Read `/app/work/materials/template_summary.md`, and read `source_deck.md` / `source_paper.md` (as present).
- Check `template_summary.md` for available `layout_idx` and `role` (`cover`, `section`, `title_content`, `two_column`, `picture_caption`, `title_only`).
- If `source_index.json` flags `ocr_recommended_pages`, run `tesseract` or inspect rendered PDF pages before citing numbers—never guess illegible values.

### Step 3: Author `deck_spec.json` and Build Template-Faithful PPTX
Synthesize the paper/deck storyline (Problem → Motivation/Gap → Method → Key Results/Figures/Tables → Limitations & Conclusion) into `/app/work/deck_spec.json` following `resources/output_schema.md`:
- Respect target slide count, audience, and language from `task.md`.
- Write takeaway-first slide titles (1–2 crisp lines) and scannable bullets (≤ 4–5 concise points per content zone; move detailed narrative to `notes`).
- Assign each slide a real template `layout_role` or `layout_idx` (avoid dumping slides into `blank`).
- Map every figure to its real extracted/input file path with exact figure number and source caption.
- Attach `source_refs` (`paper:pXX_bYYY`, `deck:sXX`) to every slide.

Build the editable `.pptx` and save an early deliverable under `/app/output/`:
```bash
python3 "$SKILL_DIR/scripts/build_deck.py" \
  --template "<TARGET_TEMPLATE_PPTX>" \
  --profile /app/work/materials/template_profile.json \
  --spec /app/work/deck_spec.json \
  --rules "$SKILL_DIR/resources/layout_rules.json" \
  --out /app/output/<OUTPUT_PPTX_NAME>.pptx \
  --manifest /app/work/build_manifest.json
```
Check stdout for any `[OVERFLOW_WARN]` lines before moving on.

### Step 4: Render PDF + Per-Slide PNG Previews & Check Font Fidelity
Export the generated `.pptx` via headless LibreOffice and render PNG previews for every slide:
```bash
python3 "$SKILL_DIR/scripts/render_deck.py" \
  --pptx /app/output/<OUTPUT_PPTX_NAME>.pptx \
  --pdf /app/output/<OUTPUT_PDF_NAME>.pdf \
  --previews-dir /app/output/previews \
  --report /app/work/render_report.json \
  --dpi 150
```
Inspect `/app/work/render_report.json`:
- Verify `render_status == "completed"` and `page_count_match == true`.
- Check `font_substitutions`: if a declared template font was substituted during PDF export and caused layout shift, either pick a metric-compatible installed font in `deck_spec.json` (`preferred_latin_font` / `preferred_cjk_font`) or document the exact font substitution in `change_records` and `uncertainty`.

### Step 5: Write `result.json`, Run Advisory Audit, and Refine Once
Write `/app/output/result.json` (save an honest draft early!) containing:
1. Exact `case_id` and **every** field required by `/input/case.json`'s `output_contract`.
2. Mandatory provenance fields: `status`, `deliverables`, `template_adaptation_summary`, `slide_evidence_map`, `sources`, `uncertainty`, and `change_records` (incorporating entries from `build_manifest.json` and `render_report.json`).

Run the non-blocking XML + rendered-PNG + contract auditor:
```bash
python3 "$SKILL_DIR/scripts/audit_output.py" \
  --pptx /app/output/<OUTPUT_PPTX_NAME>.pptx \
  --template "<TARGET_TEMPLATE_PPTX>" \
  --manifest /app/work/build_manifest.json \
  --render-report /app/work/render_report.json \
  --previews-dir /app/output/previews \
  --result /app/output/result.json \
  --case /input/case.json \
  --rules "$SKILL_DIR/resources/layout_rules.json" \
  --out /app/work/audit_report.json
```
- Review `/app/work/audit_report.json` (`errors`, `warnings`, `fix_hints`).
- If any high-impact issue appears (`shape_out_of_bounds`, `shape_overlap`, `image_aspect_distortion`, `estimated_text_overflow`, `possible_missing_rendered_image`, `missing_output_contract_fields`), revise `deck_spec.json` or `result.json` cleanly, re-run Steps 3–5 once, and verify `"passed": true`.

## Exception & Degradation Handling
- **Missing layout or placeholder in template**: `build_deck.py` automatically selects the closest inherited layout and places missing slots strictly inside `safe_content_box`, logging `layout_role_fallback` / `placeholder_fallback` in `change_records`.
- **Missing or unreadable figure file**: Never invent or substitute unrelated graphics. `build_deck.py` renders an explicit placeholder notice and logs `figure_missing`; report the exact missing asset in `uncertainty`.
- **Template vs. starting deck aspect-ratio shift (e.g., 4:3 → 16:9)**: Re-flow content into target 16:9 placeholders via `deck_spec.json` (`two_column` for text + figure) rather than stretching old shapes; re-insert extracted images at natural aspect ratio.
- **LibreOffice unavailable or export failure**: Keep the valid editable `.pptx`, record `render_status` honestly in `result.json` (`uncertainty`), and never fabricate PDF/PNG paths.
- **Native charts / vector diagrams in starting deck**: If `source_deck.json` reports `native_chart` or `group_shape`, recreate quantitative tables/charts accurately from verified source values or document visual-asset handoff honestly in `uncertainty`.
