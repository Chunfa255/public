---
name: paper-to-academic-ppt
description: >
  Convert scientific papers or research materials into claim-driven, evidence-traceable,
  template-faithful editable academic presentations (.pptx) with separate speaker notes,
  real PDF/PNG rendered previews, and slide-level provenance mapping back to paper figures,
  tables, equations, and sections. Use whenever creating, editing, or adapting an academic
  slide deck from a paper PDF, manuscript, or starting deck under fixed audience, duration,
  slide-count, and PowerPoint template constraints.
---

# Paper to Academic PPT (`paper-to-academic-ppt`)

Transform continuous research papers into discrete, claim-driven, verifiable, and template-compliant academic presentations under strict scientific fidelity and Harbor budget discipline (64 calls / 900s).

## Core Principles
1. **Narrative Rewriting, Not Paragraph Slicing**: Organize slides around one clear claim per slide (`Problem → Method → Key Evidence → Limitations/Takeaway`), calibrated to the requested audience, talk duration, and exact slide budget.
2. **Strict Evidence & Visual-Kind Fidelity**: Every number, unit, method name, figure ID, and table value must match the actual source paper. Explicitly distinguish **schematics/diagrams** from **experimental data plots**, and never attribute prior-work baselines to the paper's own method.
3. **Native Template Inheritance**: Always open and inherit the actual supplied `.pptx` template (or `starting-deck.pptx` in edit/adapt mode). Preserve Slide Master, Layouts, theme colors, fonts, and footer placeholders instead of rebuilding from a blank file.
4. **Separated Speaker Notes**: Put transitions, spoken emphasis, boundary conditions/limitations, and Q&A evidence backups into PowerPoint Speaker Notes—never copy-paste slide bullets into notes.
5. **Render-Inspect-Fix Loop**: Export real PDF and per-slide PNG previews, inspect layout/overflow/font substitution warnings, and fix flagged slides before finalizing.

## Skill Root & Directories
Locate the installed skill directory before running commands:
```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -d "$SKILL_DIR/scripts" ] || SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)"
mkdir -p /app/work/paper /app/output/previews
```
Keep intermediate files under `/app/work` and final deliverables (`.pptx`, `.pdf`, previews, `result.json`) under `/app/output`.

## Mandatory 5-Step Workflow

### Step 1: Inspect Case Contract, Constraints, Template & Fonts
Always inspect `/input/case.json`, `/input/task.md`, workorders, `.pptx` templates/starting decks, and installed system fonts first:
```bash
python3 "$SKILL_DIR/scripts/inspect_case.py" \
  --case /input/case.json --task /input/task.md --input-dir /input \
  --out /app/work/case_brief.json
```
Read `/input/task.md` and `/app/work/case_brief.json` to confirm:
- Exact `case_id` and every required root field in `output_contract`;
- Requested `mode` (`create` from template vs. `edit`/`adapt` from starting deck), audience, talk duration, and exact/bounded slide count;
- Available template layout indices/placeholders and any `missing_template_fonts` (use `suggested_font_fallbacks` only if template fonts are missing on the host).

### Step 2: Extract Paper Structure, Figures, Tables & Anchors
Run deterministic extraction on the actual paper PDF (or Markdown/JSON source if no PDF is supplied):
```bash
python3 "$SKILL_DIR/scripts/extract_paper.py" "<PAPER_PATH>" \
  --out-dir /app/work/paper --dpi 200
```
Read `/app/work/paper/paper_digest.md` (token-efficient reading-order digest tagged with `[pXX_bYYY]` block anchors, Figure Registry with `visual_kind`, Table Registry, and quantitative statements).
- If `status` is `failed` (encrypted/corrupt/missing PDF), do **not** fabricate slides; emit an honest `/app/output/result.json` explaining the exact failure in `uncertainty`.
- If `ocr_recommended_pages` is non-empty, inspect `/app/work/paper/paper_index.json` (`ocr_text_by_page`) and avoid guessing any illegible numbers.

### Step 3: Design Narrative & Build/Edit Editable PPTX
Consult `$SKILL_DIR/resources/deck_plan_schema.json` and `$SKILL_DIR/resources/narrative_and_qa_rules.json`, then write `/app/work/deck_plan.json`:
- Enforce **one main claim per slide**, **3–5 concise phrase bullets** (no raw paragraph dumps), and **exact source anchors** (`block_id`, `page`, `Fig. N` / `Table N`).
- Reference real extracted figure crops via `figure.figure_id` (preserving aspect ratio and explicit `[Schematic]` vs `[Experimental Data]` labeling) and real native tables via `table: {headers, rows, caption}`.
- Write distinct structured `speaker_notes` (`transition`, `emphasis`, `conditions_or_limitations`, `qa_backup`, `timing`).
- For `edit` / `adapt` tasks with a `starting-deck.pptx`, use `mode: "edit"` with `update_slides` / `delete_slides` / `append_slides` to preserve untouched slides and generate a slide-level diff.

Build the editable `.pptx`:
```bash
python3 "$SKILL_DIR/scripts/build_deck.py" \
  --plan /app/work/deck_plan.json \
  --template "<TEMPLATE_PPTX>" \
  --paper-index /app/work/paper/paper_index.json \
  --out /app/output/presentation.pptx \
  --report /app/work/build_report.json
```
*(In edit/adapt mode, pass `--starting-deck "<STARTING_DECK_PPTX>"`. If `inspect_case.py` reported missing template fonts, pass `--font-map '<JSON>'` and log the substitution transparently.)*

### Step 4: Render PDF/PNG Previews & Visual-Geometry Self-Check
Export the real PDF and per-slide PNG previews, and check for text overflow, shape overlaps, microscopic fonts, aspect distortion, edge clipping, or font substitution:
```bash
python3 "$SKILL_DIR/scripts/render_and_inspect.py" \
  --pptx /app/output/presentation.pptx \
  --out-pdf /app/output/presentation.pdf \
  --preview-dir /app/output/previews \
  --contact-sheet /app/work/previews_contact_sheet.png \
  --out-report /app/work/render_report.json
```
- If `flagged_slides` is non-empty, revise `/app/work/deck_plan.json` (shorten dense bullets, choose a better template layout, or move secondary details to `speaker_notes`) and re-run Steps 3–4 once to achieve a clean render.
- Keep output paths aligned with any exact filenames requested by `/input/task.md` or `slide-workorder.json`.

### Step 5: Emit Structured `result.json` & Advisory Compliance Audit
Save `/app/output/result.json` early (and update after final polish) containing:
- Exact `case_id` and **every** root key declared in `/input/case.json`'s `output_contract`;
- Complete provenance envelope:
  - `status`: `"completed"` | `"partial"` | `"unanswerable"` | `"failed"`
  - `sources`: slide-by-slide mapping to verified `page`, `block_id`, `section`, `Fig. N` / `Table N`, and short verbatim quotes;
  - `uncertainty`: honest list of any unextracted figures, OCR/scanned pages, font fallbacks, placeholder adaptations, or unreported paper details (`[]` only if none);
  - `change_records`: template inheritance, font mapping, edit diffs, and render verification actions taken.

Run the advisory compliance audit:
```bash
python3 "$SKILL_DIR/scripts/audit_output.py" \
  --result /app/output/result.json \
  --case /input/case.json \
  --pptx /app/output/presentation.pptx \
  --paper-index /app/work/paper/paper_index.json \
  --render-report /app/work/render_report.json \
  --out /app/work/audit_report.json
```
Resolve any reported `errors` (e.g., missing `output_contract` key, nonexistent figure/table citation) and review `warnings` (e.g., speaker-notes repetition, missing notes, layout warnings) before finishing.

## Edge Cases & Honesty Rules
- **Unextractable Figure / Formula-as-Image**: Never fabricate plots or invent numbers. Keep an explicit provenance notice citing the paper's `Fig. N` / `Eq. (k)` and log the gap in `uncertainty`.
- **Missing or Conflicting Numbers in Paper**: Report exact source numbers/units; if abstract and table disagree, note both values with their `block_id`s in speaker notes and `uncertainty`.
- **Template Placeholder Limits**: Stay strictly inside the template's master margins and color scheme; log any split-box adaptation in `change_records`.
- **Office Renderer Unavailable**: Never fake a PDF export. Report `pdf_exported: false` and the exact tool error honestly in `uncertainty`.
