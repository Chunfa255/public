---
name: academic-ppt-builder
description: >
  Evidence-grounded academic presentation generation, non-destructive editing, and template
  adaptation skill. Use when turning a research paper, material JSON, or slide workorder into
  a native editable PPTX inheriting a real master template, performing targeted edits on an
  existing starting deck with rollback snapshots and slide-level diffs, verifying OOXML layout
  geometry, exporting PDF/PNG previews via LibreOffice, and emitting slide-level claim-to-source
  provenance in result.json.
---

# Academic Presentation Generation & Editing (`academic-ppt-builder`)

Build, edit, or adapt native editable academic presentations (`presentation.pptx`) with strict master-template inheritance, exact numeric/figure provenance, non-destructive versioning, and real PDF/PNG render verification under Harbor's `64`-request / `900`-second budget.

## Core Principles
1. **Claim-First Academic Structure**: Every content slide argues one crisp takeaway claim, uses concise scannable bullets (not pasted paper paragraphs), and explicitly declares its narrative role, duration, and speaker notes.
2. **Evidence Integrity**: Never round from memory, fabricate missing figures, or invent raw numbers from bitmap-only images. Link every content slide to verified `source_id` / figure / table anchors from `/input`, and log genuine gaps in `exceptions`.
3. **True Master Inheritance & Non-Destructive Editing**: Always open the supplied `target-template.pptx` or `starting-deck.pptx`. Never overwrite master styles or rasterize slides. In `edit` mode, `keep` slides remain untouched XML, and a pre-edit snapshot is saved automatically for rollback.
4. **Advisory Audit, Early Delivery**: Save an honest working build early, run non-blocking OOXML + LibreOffice PDF/PNG verification, and selectively polish only flagged slides.

## Skill Path Resolution
Resolve the installed skill directory before invoking helper scripts:
```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -d "$SKILL_DIR/scripts" ] || SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)"
mkdir -p /app/work/snapshots /app/work/extracted_figures /app/output/previews
```
Store all intermediate files in `/app/work` and final deliverables in `/app/output`.

## Mandatory 5-Step Workflow

### Step 1: Inspect Case Contract, Workorder, Template & Starting Deck
Always read actual runtime files instead of guessing from filenames:
```bash
python3 "$SKILL_DIR/scripts/inspect_case.py" \
  --input-dir /input --work-dir /app/work --out /app/work/case_profile.json
```
Read `/app/work/case_brief.md` (and `/input/task.md` + `/input/artifacts/slide-workorder.json` if detailed instructions exist) to confirm:
- `case_id`, exact `mode` (`generate` | `edit` | `adapt`), `target_slide_count`, `audience`, `duration_minutes`, `language`, and all `output_contract` fields;
- Available `SlideLayout` indices and placeholder boxes in `target-template.pptx`;
- Existing slide structure and baseline snapshot path of `starting-deck.pptx` (if provided);
- Font substitution warnings from `fc-list`.

### Step 2: Extract Grounded Evidence, Tables & Real Figures
Extract source sections, numeric facts, tables, and real image assets with pixel dimensions:
```bash
python3 "$SKILL_DIR/scripts/extract_assets.py" \
  --input-dir /input --work-dir /app/work --out /app/work/evidence_index.json
```
Read `/app/work/evidence_brief.md` (and specific sections/tables in `/app/work/evidence_index.json` as needed):
- Distinguish **original figures** (insert real file with locked aspect ratio) vs **verified data tables** (insert native editable PowerPoint table) vs **missing or bitmap-only figures** (do NOT fabricate charts or invent numbers; record in `exceptions` and cite honestly).

### Step 3: Author `/app/work/deck_spec.json` & Build/Edit Native PPTX
Write a compact `/app/work/deck_spec.json` following `$SKILL_DIR/resources/deck_spec_schema.json`:
- **Generate mode** (`action: "create"`): Select appropriate `layout_index` from `case_brief.md`, keep 3–5 concise bullets per text zone, attach verified `figure` / `table`, write `claim`, `narrative_role`, `duration_seconds`, `speaker_notes`, and `evidence_refs`.
- **Edit mode** (`action: "keep" | "edit" | "add" | "delete"`): Set `source_slide_index` (1-based). Mark untouched slides `keep` so their XML and master stay 100% intact. Use `edit` (with `title`, `bullets`, `slot_edits`, `figure`, `table`, or `speaker_notes`) only on slides required by the workorder, and record `edit_reason`.
- **Adapt mode** (`mode: "adapt"`): Migrate `starting-deck.pptx` onto `target-template.pptx`, preserving `source_slide_index` for traceable before/after diffs.

Execute the builder:
```bash
python3 "$SKILL_DIR/scripts/build_or_edit_deck.py" \
  --spec /app/work/deck_spec.json \
  --profile /app/work/case_profile.json \
  --out-pptx /app/output/presentation.pptx \
  --work-dir /app/work
```
Rollback if an edit degrades the deck:
```bash
python3 "$SKILL_DIR/scripts/build_or_edit_deck.py" \
  --rollback /app/work/snapshots/starting_baseline.pptx \
  --out-pptx /app/output/presentation.pptx
```

### Step 4: Advisory OOXML Audit & Real PDF/PNG Rendering
Run non-blocking geometry/content/font/evidence audit and export real PDF + slide PNG previews:
```bash
python3 "$SKILL_DIR/scripts/render_and_audit.py" \
  --pptx /app/output/presentation.pptx \
  --pdf-out /app/output/presentation.pdf \
  --previews-dir /app/output/previews \
  --profile /app/work/case_profile.json \
  --spec /app/work/deck_spec.json \
  --diff-log /app/work/diff_log.json \
  --out /app/work/audit_report.json
```
Read `/app/work/audit_summary.md` (and visually inspect `/app/output/previews/slide-*.png` if vision tools are available):
- Fix any actionable warnings (`slide_count_mismatch`, `estimated_text_overflow`, `out_of_bounds`, `shape_overlap`, `empty_placeholder`, `unresolved_placeholder_token`, `image_aspect_distortion`, `missing_evidence_ref`) by tightening `/app/work/deck_spec.json` and re-running Steps 3–4 once or twice.
- Do **not** get trapped in loops over purely environmental notices (such as sandbox font substitution warnings).

### Step 5: Emit Contract-Compliant `/app/output/result.json` & Companion Logs
Assemble final `/app/output/result.json` plus `evidence_map.md`, `change_log.md`, and `speaker_notes.md`:
```bash
python3 "$SKILL_DIR/scripts/emit_result.py" \
  --profile /app/work/case_profile.json \
  --spec /app/work/deck_spec.json \
  --evidence /app/work/evidence_index.json \
  --diff-log /app/work/diff_log.json \
  --audit /app/work/audit_report.json \
  --output-dir /app/output
```
Verify `/app/output/result.json` contains exact `case_id`, all 7 mandatory root fields (`case_id`, `status`, `editable_source`, `export_artifact`, `content_map`, `compliance_checks`, `exceptions`), plus any extra root fields declared in `/input/case.json`, and that all referenced files exist on disk.

## Exception Handling & Honesty Rules
- **Missing or unreadable figure**: Never insert a dummy box or fabricated plot. Omit the missing image, explain what the paper reports in text if grounded, and record `category: "missing_figure"` in `exceptions`.
- **Bitmap-only figure without raw table**: Keep the original figure with locked aspect ratio; never guess underlying coordinate numbers to redraw it.
- **Insufficient template placeholders**: `build_or_edit_deck.py` falls back cleanly to safe-margin native textboxes and records `category: "slot_fallback"` without altering the slide master.
- **Missing fonts / LibreOffice unavailable**: Record exact font substitution warnings or renderer absence in `exceptions` and set `status: "partial"` if real PDF/PNG export could not be generated. Never fabricate a PDF or falsely report `status: "completed"`.
