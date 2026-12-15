---
name: academic-ppt-template-adapter
description: >
  Academic presentation template and layout adaptation workflow. Use when organizing a research paper
  or migrating an existing academic slide deck into a target PPTX/POTX master/layout template while
  preserving true master/placeholder/theme/logo inheritance, readable typography ladders, dark/light
  WCAG contrast, CJK/Latin font consistency, aspect-ratio-locked figures, deck-wide consistency,
  speaker notes, rendered PDF/PNG verification, and slide-level source evidence mapping.
---

# Academic PPT Template & Layout Adapter (`academic-ppt-template-adapter`)

Adapt research papers, material bundles, and existing academic slide decks into a target editable `.pptx` template with verifiable master/theme inheritance, zero figure distortion, contrast & font/render fidelity checks, and slide-level evidence provenance.

## Non-Negotiable Rules
1. **True Template Inheritance**: Always build directly on the supplied `.pptx`/`.potx` (`Presentation(template_path)`), preserving `slideMasters`, `slideLayouts`, `clrScheme`, `fontScheme`, `clrMap`/`clrMapOvr`, and master logos/header-footer bars. Populate native placeholders first and log fallbacks in `change_records`.
2. **Readability & Contrast Floor**: Follow `resources/layout_rules.json` (L0 body ≥ 12pt, sub-bullets/callouts ≥ 11pt, table cells ≥ 10pt, captions ≥ 9.5pt, footers ≥ 9pt) and keep ≥ 4.5:1 WCAG contrast on light, dark, and mixed-background layouts. Never shrink body text below floor—tighten text or split slides instead.
3. **Zero-Distortion Visuals & Accurate Citations**: Fit figures proportionally (`0%` stretch), auto-optimize multi-figure grids, and match every `Fig. X` / `Table X` / `图X` / `表X` citation to its slide/source label. Never fabricate missing figures or invent raw numbers from bitmap-only charts.
4. **Zero Unfinished Tokens**: Never leave `TODO`, `TBD`, `FIXME`, `[placeholder]`, `Click to add`, or template sample slides in the deck, speaker notes, or `result.json`.
5. **Honest Rendering & Provenance**: Export `.pptx` → `.pdf` → `.png`, verify page counts and actively used PDF fonts, and record missing assets, font substitutions, or renderer limits honestly in `uncertainty` and `change_records`.

## Skill Root & Paths
```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -d "$SKILL_DIR/scripts" ] || SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)"
mkdir -p /app/work/materials /app/output/previews
```
Keep intermediate files in `/app/work`, write final deliverables only to `/app/output`, and invoke scripts with `python3 -B`.

---

## 5-Step Workflow (64-Request / 900s Budget-Safe)

### Step 1: Inspect Case Contract, Workorder, Inputs & Environment
```bash
python3 -B "$SKILL_DIR/scripts/inspect_case.py" \
  --case /input/case.json --task /input/task.md --input-dir /input \
  --out /app/work/case_brief.json
```
Read `/app/work/case_brief.md` and `/input/task.md` (plus `slide-workorder.json` if present) to confirm `case_id`, target slide count, audience, talk duration, target language, `output_contract_keys`, template/starting-deck/paper paths, and installed tools/fonts.

### Step 2: Deeply Inspect Template, Starting Deck & Source Materials
```bash
python3 -B "$SKILL_DIR/scripts/inspect_materials.py" \
  --template "<TARGET_TEMPLATE_PPTX>" \
  [--source-deck "<STARTING_DECK_PPTX>"] \
  [--paper "<PAPER_PDF_OR_TEXT>"] \
  [--figures "<FIGURES_DIR_OR_FILE>"] \
  --out-dir /app/work/materials
```
Read `/app/work/materials/template_summary.md` and `source_deck.md` / `source_paper.md`:
- Check `layout_idx`, `role`, per-layout `bg` (`DARK` vs light), master decor shapes, and `safe_content_box`.
- If `source_index.json` flags `ocr_recommended_pages`, run `tesseract` or inspect rendered PDF pages before citing numbers.

### Step 3: Author `deck_spec.json` & Build Editable PPTX (or Hybrid In-Place Edit)
Synthesize the academic storyline (**Cover → Problem/Gap → Method → Results/Figures/Tables → Limitations & Conclusion**) into `/app/work/deck_spec.json` per `resources/output_schema.md`:
- Match target slide count, audience, language, and per-slide pacing (`duration_seconds`).
- Use claim-first titles (1–2 lines) and ≤ 4–5 concise bullets per zone; move detailed script to `notes`.
- Assign real template `layout_role` or `layout_idx` (avoid `blank`). Use **either** `left_column`/`right_column` **or** top-level `bullets`/`figures`/`table` per slide (each zone supports any combination of `heading`, `bullets`, `figures`, and `table`).
- Attach real extracted/input figure paths, exact figure IDs/captions, and `source_refs` (`paper:pXX_bYYY`, `deck:sXX`) on every slide.

Build and save an early deliverable under `/app/output/`:
```bash
python3 -B "$SKILL_DIR/scripts/build_deck.py" \
  --template "<TARGET_TEMPLATE_PPTX>" \
  --profile /app/work/materials/template_profile.json \
  --spec /app/work/deck_spec.json \
  --rules "$SKILL_DIR/resources/layout_rules.json" \
  --out /app/output/<OUTPUT_PPTX_NAME>.pptx \
  --manifest /app/work/build_manifest.json
```
- **In-Place / Hybrid Escape Hatch**: If the workorder calls for targeted edits on an existing starting deck or preserving native editable charts/diagrams that should not be rebuilt from scratch, edit the deck directly via a short logged `python-pptx` script (preserving slide masters/layouts), then run Steps 4–5 normally using `emit_result.py --pptx /app/output/<OUTPUT_PPTX_NAME>.pptx` (no `--manifest` required).

### Step 4: Render PDF + Slide PNGs & Verify Actively Used Fonts
```bash
python3 -B "$SKILL_DIR/scripts/render_deck.py" \
  --pptx /app/output/<OUTPUT_PPTX_NAME>.pptx \
  --pdf /app/output/<OUTPUT_PDF_NAME>.pdf \
  --previews-dir /app/output/previews \
  --report /app/work/render_report.json \
  --dpi 150
```
Inspect `/app/work/render_report.json` (and `/app/output/previews/slide_*.png` visually if image inspection is available):
- Confirm `render_status == "completed"` and `page_count_match == true`.
- If `font_substitutions` flags an actively used font that shifted layout, select an installed metric-compatible font via `preferred_latin_font` / `preferred_cjk_font` in `deck_spec.json` or record the substitution honestly.

### Step 5: Audit Deck First, Refine Once, Emit Verified `result.json` & Confirm Contract
**Step 5a — Advisory Deck & Visual Audit**:
```bash
python3 -B "$SKILL_DIR/scripts/audit_output.py" \
  --pptx /app/output/<OUTPUT_PPTX_NAME>.pptx \
  --template "<TARGET_TEMPLATE_PPTX>" \
  --manifest /app/work/build_manifest.json \
  --render-report /app/work/render_report.json \
  --previews-dir /app/output/previews \
  --rules "$SKILL_DIR/resources/layout_rules.json" \
  --out /app/work/audit_report.json
```
- Review `/app/work/audit_report.json` (`errors`, `warnings`, `fix_hints`). Fix actionable slide defects (`shape_out_of_bounds`, `shape_overlap`, `image_aspect_distortion`, `low_color_contrast`, `estimated_text_overflow`, `placeholder_token_leak`, `possible_missing_rendered_image`) in **at most 1–2 targeted passes** (well before step 55), re-running Steps 3–5a. Never loop over purely environmental notices.

**Step 5b — Emit Contract-Compliant `/app/output/result.json` with Real Audit Results**:
```bash
python3 -B "$SKILL_DIR/scripts/emit_result.py" \
  --case /input/case.json \
  --case-brief /app/work/case_brief.json \
  --spec /app/work/deck_spec.json \
  --manifest /app/work/build_manifest.json \
  --render-report /app/work/render_report.json \
  --audit /app/work/audit_report.json \
  --output-dir /app/output
```
- If `emit_result.py` prints `[WARN] Unmapped output_contract keys`, pass `--extra-json /app/work/extra_contract.json` or `--contract-map` so every custom contract field in `/input/case.json` is populated accurately (never left missing or empty).

**Step 5c — Final Contract Verification**:
```bash
python3 -B "$SKILL_DIR/scripts/audit_output.py" \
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

---

## Exception & Degradation Handling
- **Missing layout/placeholder**: `build_deck.py` inherits the closest layout, clamps two-column fallbacks cleanly without overlap, avoids top or bottom titles and master header/footer/logo bars, and logs `layout_role_fallback` / `placeholder_fallback`.
- **Dark-theme or mixed-background templates**: `inspect_materials.py` resolves per-layout `<p:bg>` + `p:clrMap`/`p:clrMapOvr`; `build_deck.py` adapts title, body, table, and callout colors per layout for ≥ 4.5:1 WCAG contrast.
- **4:3 ↔ 16:9 migration**: Reflow content into target placeholders and re-insert extracted figures at natural aspect ratio (`0%` stretch).
- **Missing/unreadable figure**: Never fabricate graphics; `build_deck.py` inserts an honest missing-figure notice and logs `figure_missing` into `change_records` and `uncertainty`.
- **LibreOffice unavailable**: Keep the editable `.pptx`, record `render_status` honestly (`status: "partial"`, `pdf_path: null`), and never fabricate PDF/PNG outputs.
- **Grouped shapes / placeholder pictures / native charts**: `inspect_materials.py` extracts grouped text/images, `PlaceholderPicture` images, and chart series values so outputs stay grounded in verified numbers.
