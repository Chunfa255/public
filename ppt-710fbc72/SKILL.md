---
name: academic-ppt-template-adapter
description: >
  Academic presentation template and layout adaptation workflow. Adapt research papers or existing
  academic decks into a target PPTX/POTX master/layout template with true master/theme/logo
  inheritance, WCAG contrast, CJK/Latin font consistency, aspect-ratio-locked figures, separated
  speaker notes, rendered PDF/PNG verification, and slide-level evidence provenance.
---

# Academic PPT Template & Layout Adapter (`academic-ppt-template-adapter`)

Adapt research papers, material bundles, and existing decks into a target editable `.pptx` template with true master/theme inheritance, claim-first visual hierarchy, zero figure distortion, separated speaker notes, PDF/PNG verification, and slide-level provenance under Harbor's `64`-request / `900s` budget.

## Non-Negotiable Rules
1. **True Template Inheritance**: Always open the supplied `.pptx`/`.potx` (`Presentation(template_path)`), preserving `slideMasters`, `slideLayouts`, theme colors/fonts, and master logos/bars. Populate native placeholders first; log fallbacks in `change_records`.
2. **Claim-First Synthesis & Separated Notes**: Put **one clear takeaway claim per slide** with ≤ 4–5 scannable phrase bullets per zone (never paste raw paragraphs). Put spoken transitions, verbal emphasis, experimental boundary conditions/limitations, and Q&A backups into `notes`—never copy-paste slide bullets into notes.
3. **Readability, Contrast & Zero-Distortion Visuals**: Keep `resources/layout_rules.json` floors (body ≥ 12pt, sub-bullets/callouts ≥ 11pt, tables ≥ 10pt, captions ≥ 9.5pt, footers ≥ 9pt) and ≥ 4.5:1 WCAG contrast on light, dark, and mixed layouts. Fit figures at `0%` stretch, match every `Fig. X` / `Table X` / `图X` / `表X` label verbatim, distinguish schematics from data plots, and never fabricate missing assets or numbers.
4. **Target-Case Lock & Zero Unfinished Tokens**: Follow exact `case_id`, slide count, audience, talk duration, target language (never translate English to Chinese merely because `task.md` is Chinese, or vice versa), and requested output filenames. Leave zero `TODO`, `TBD`, `FIXME`, `[placeholder]`, `Click to add`, or template sample slides.
5. **Honest Rendering & Provenance**: Export `.pptx` → `.pdf` → `.png`, verify page counts and actively used PDF fonts, and log missing assets, font substitutions, or renderer limits honestly in `uncertainty` and `change_records`.

## Skill Root & Paths
```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -d "$SKILL_DIR/scripts" ] || SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)"
mkdir -p /app/work/materials /app/output/previews
```
Keep intermediates in `/app/work`, write final deliverables only to `/app/output`, and invoke scripts with `python3 -B`.

---

## 5-Step Workflow (5 Lean Stages — 64-Request / 900s Budget-Safe)

### Step 1: Inspect Case Contract, Workorder, Inputs & Environment
```bash
python3 -B "$SKILL_DIR/scripts/inspect_case.py" \
  --case /input/case.json --task /input/task.md --input-dir /input \
  --out /app/work/case_brief.json
```
Read `/app/work/case_brief.md` and `/input/task.md` (plus `slide-workorder.json` if present) to confirm `case_id`, slide count, audience, talk duration, target language, `output_contract_keys`, input paths, required output filenames, and installed tools/fonts.

### Step 2: Inspect Template, Starting Deck & Source Materials
```bash
python3 -B "$SKILL_DIR/scripts/inspect_materials.py" \
  --template "<TARGET_TEMPLATE_PPTX>" \
  [--source-deck "<STARTING_DECK_PPTX>"] \
  [--paper "<PAPER_PDF_OR_TEXT>"] \
  [--figures "<FIGURES_DIR_OR_FILE>"] \
  --out-dir /app/work/materials
```
Read `/app/work/materials/template_summary.md` and `source_deck.md` / `source_paper.md` for `layout_idx`, `role`, per-layout `bg` (`DARK` vs light), master decor zones, and `safe_content_box`. If `source_index.json` flags `ocr_recommended_pages`, run `tesseract` or inspect rendered pages before citing numbers.

### Step 3: Author `deck_spec.json` & Build Editable PPTX (or Hybrid In-Place Edit)
Synthesize the academic arc (**Cover → Motivation/Problem → Method → Key Evidence/Figures/Tables → Limitations & Conclusion**) into `/app/work/deck_spec.json` per `resources/output_schema.md`:
- **Visual Variety**: Assign real template layouts (`cover`, `section`, `title_content`, `two_column`, `picture_caption`; avoid `blank`). Pair figures/tables with analytical takeaways (`left_column`/`right_column` or top-level content—do not mix both on one slide) and use `callout` strips judiciously for headline findings.
- **Clarity & Pacing**: Claim-first titles (1–2 lines), scannable bullets with bold lead-ins, `duration_seconds` matching talk time, exact target language.
- **Evidence & Notes**: Real figure paths, exact figure/table IDs and captions, verbatim `source_refs` (`paper:pXX_bYYY`, `deck:sXX`), and separated spoken `notes`.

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
- **In-Place / Hybrid Escape Hatch**: For targeted edits on an existing deck or preserving native editable charts/diagrams, edit directly via a short logged `python-pptx` script (preserving slide masters/layouts), then run Steps 4–5 with `emit_result.py --pptx /app/output/<OUTPUT_PPTX_NAME>.pptx` (no `--manifest` needed).

### Step 4: Render PDF/PNG Previews & Run Advisory Audit (One Turn)
```bash
python3 -B "$SKILL_DIR/scripts/render_deck.py" \
  --pptx /app/output/<OUTPUT_PPTX_NAME>.pptx \
  --pdf /app/output/<OUTPUT_PDF_NAME>.pdf \
  --previews-dir /app/output/previews \
  --report /app/work/render_report.json \
  --dpi 150

python3 -B "$SKILL_DIR/scripts/audit_output.py" \
  --pptx /app/output/<OUTPUT_PPTX_NAME>.pptx \
  --template "<TARGET_TEMPLATE_PPTX>" \
  --manifest /app/work/build_manifest.json \
  --render-report /app/work/render_report.json \
  --previews-dir /app/output/previews \
  --rules "$SKILL_DIR/resources/layout_rules.json" \
  --out /app/work/audit_report.json
```
Inspect `/app/work/render_report.json`, `/app/work/audit_report.json`, and `/app/output/previews/slide_*.png` (when vision is available):
- Confirm `render_status == "completed"` and `page_count_match == true`.
- Fix actionable slide defects (`shape_out_of_bounds`, `shape_overlap`, `image_aspect_distortion`, `low_color_contrast`, `estimated_text_overflow`, `placeholder_token_leak`, `possible_missing_rendered_image`) in **at most 1 refinement pass** (re-running Steps 3–4 before step 50). Never loop on environmental font notices—use `preferred_latin_font`/`preferred_cjk_font` or record the substitution honestly.

### Step 5: Emit & Self-Verify Contract-Compliant `/app/output/result.json`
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
`emit_result.py` writes `/app/output/result.json`, `evidence_map.md`, and `change_log.md` using real `--audit` results (`master_inheritance_verified`) and immediately self-verifies `case_id`, all `output_contract` fields, deliverable existence, and zero placeholder tokens (`contract_ok=True`). Only if `[WARN] Unmapped output_contract keys` appears, re-run Step 5 once with `--extra-json` or `--contract-map`.

---

## Exception Handling
- **Missing layout/placeholder**: Inherits closest layout, avoids top/bottom titles and master header/footer/logo bars, clamps fallbacks without overlap, and logs `layout_role_fallback` / `placeholder_fallback`.
- **Dark or mixed-background templates**: Resolves per-layout `<p:bg>` + `p:clrMap`/`p:clrMapOvr` for ≥ 4.5:1 WCAG contrast.
- **4:3 ↔ 16:9 migration**: Reflows content into target placeholders and re-inserts figures at `0%` stretch.
- **Missing figure / LibreOffice unavailable**: Never fabricate graphics or PDF/PNG files; log `figure_missing` or `status: "partial"` (`pdf_path: null`) honestly in `uncertainty`.
- **Grouped shapes / placeholder pictures / native charts**: `inspect_materials.py` extracts grouped text/images, `PlaceholderPicture` images, and chart series values.
