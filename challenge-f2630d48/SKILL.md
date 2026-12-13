---
name: sci-figure-text-bilingual
description: >
  Scientific figure text correction, scientific symbol/formula refinement, long-title reflow,
  element deletion, and EN-ZH bilingual/Chinese figure typography using image-editing models.
  Use when editing text labels inside scientific figures while preserving non-target graphics,
  arrows, color schemes, and strict language/terminology/font rules.
---

# Scientific Figure Text Correction & EN-ZH Bilingual Typography (`sci-figure-text-bilingual`)

Guide image-editing / image-generation models to fix typos, acronyms, units, formulas, long titles, deletions, and Chinese/English/bilingual labels in scientific figures with exact textual fidelity, clean typography, and minimal non-target drift.

## Non-Negotiable Rules
1. **Language Lock**: Follow the exact target language version (`en`, `zh`, or `bilingual`) defined in `/input/task.md` and `/input/capability_scope.json`. Never translate an English figure into Chinese merely because `task.md` is written in Chinese, and never generate extra unrequested language versions.
2. **Terminology & Scientific Fidelity**: When `/input/terms.json` is provided, apply every confirmed mapping verbatim. Never invent unauthorized terminology translations and never drop scientific qualifiers, units, symbols, or conditions to shorten a label.
3. **Preserve Non-Target Graphics**: Keep original layout geometry, canvas aspect ratio, color palette, icons, arrows, connectors, borders, and untouched labels unchanged.
4. **Actual Artifacts & Honesty**: Always invoke the image-generation/editing resource declared in `environment/resources.yaml` to produce `/app/output/figure.png`, inspect the rendered output, and record honest verification methods and any remaining limitations in `/app/output/labels_check.json` and `/app/output/result.json`. Never fabricate checks or leak credentials/API keys.

## Skill Root & Directories
Resolve the skill directory before running helper scripts:
```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -d "$SKILL_DIR/scripts" ] || SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)"
mkdir -p /app/work/qc /app/output
```
Keep intermediate files in `/app/work` and write final deliverables only to `/app/output`.

---

## 5-Step Workflow

### Step 1: Inspect Case Contract, Inputs & Runtime Resources
Run the deterministic inspector first—never assume schema, language, or available image-gen tools:
```bash
python3 "$SKILL_DIR/scripts/inspect_case.py" \
  --case /input/case.json --task /input/task.md --input-dir /input \
  --out /app/work/case_brief.json
```
Read `/app/work/case_brief.json` and `/input/task.md` carefully to confirm:
- `case_id` and every required field in `output_contract` (typically `figure.png` and `labels_check.json`).
- Image-generation / image-editing model tool, CLI, API, or SDK specified in `resources_yaml_found` (`environment/resources.yaml`).
- Exact target language (`en` / `zh` / `bilingual`) from `task.md` and `capability_scope.json`.
- Typography constraints from `font_rules.json` and every glossary mapping in `terms.json` (if present).
- Original figure geometry (`width x height`, `aspect_ratio`). If a vision/image inspection tool is available, inspect `/input/original.png` directly to note exact label locations, boxes, colors, and surrounding connectors.

### Step 2: Build Deterministic Edit Plan & Structured Prompt Draft
Generate the edit prompt draft and pre-seeded label audit template:
```bash
python3 "$SKILL_DIR/scripts/build_prompt_plan.py" \
  --brief /app/work/case_brief.json \
  --rules "$SKILL_DIR/resources/editing_rules.json" \
  --out-prompt /app/work/prompt_draft.md \
  --out-labels-tpl /app/work/labels_check_template.json
```
Read `/app/work/prompt_draft.md` and assemble the final image-editing prompt tailored to the case scenario:
- **Surgical typo / acronym fix** (e.g., `MAPs` -> `MMPs`): Specify exact location + character-by-character spelling (`M-M-P-s`, exact case), lock the original language, and explicitly forbid altering any other label, arrow, color, or icon.
- **Confirmed glossary translation / EN-ZH bilingual layout** (with `terms.json`): Paste the complete numbered 1-to-1 replacement list verbatim (never omit small labels/legends/axes). Follow `font_rules.json` for CJK + Latin font pairing and size hierarchy, and use the balanced wrap hints so text fits inside boxes with comfortable margins and zero arrow overlap.
- **Formula / scientific symbol / unit correction**: Specify each change with both exact Unicode and structural form (e.g., subscript, superscript, Greek letter name, operator, unit spacing) plus exact region.
- **Long title reflow & element deletion**: Keep 100% of scientific qualifiers verbatim; provide an explicit balanced 2-line semantic break (never split a formula, compound term, or number+unit). For text/threshold deletion, instruct seamless local background restoration with zero ghost characters and intact adjacent borders/arrows.

### Step 3: Call Image-Editing Model (Primary Path)
Invoke the image-generation / image-editing tool declared in `environment/resources.yaml`, passing `/input/original.png` as the reference image and the structured prompt from Step 2.
- Request output matching the original aspect ratio and high resolution (`width x height` from `case_brief.json`).
- Save the generated image to `/app/work/round1_figure.png`.
- If the tool returns an error or unsupported option, check `environment/resources.yaml` syntax once and adapt cleanly; do not loop blindly.

### Step 4: Visual QC, Diff Inspection & Targeted Refinement (Max 2 Retries)
Run the advisory visual QC script comparing original vs candidate:
```bash
python3 "$SKILL_DIR/scripts/visual_qc.py" \
  --original /input/original.png \
  --candidate /app/work/round1_figure.png \
  --out-dir /app/work/qc \
  --mode auto
```
Choose `--mode` matching the task (`surgical`, `translation`, `bilingual`, `formula`, `title_delete`) and optionally pass `--must-contain` / `--must-not-contain` strings when checking key labels or deleted text.

Inspect `/app/work/qc/qc_report.json`, `/app/work/qc/qc_compare.png` (side-by-side Original | Candidate | Amplified Diff Heatmap), and `/app/work/qc/qc_crops.png` (zoomed crops of changed regions) against all four grading dimensions:
1. **Text, numbers & symbols**: Exact spelling, case, units, subscripts/superscripts, Greek symbols, and clean deletion.
2. **Language compliance**: Strictly matches required language; zero unintended Chinese/English leakage.
3. **Legibility & layout**: Clean wrapping, balanced font sizing per `font_rules.json`, no overlapping, clipping, or occluded arrows.
4. **Non-target preservation**: Diff heatmap confirms non-target regions, arrows, colors, and untouched labels remain intact.

**Refinement & Budget Discipline**:
- If any defect is detected, run **1 targeted retry** (at most 2 retries / 3 total image-gen calls). Always regenerate from `/input/original.png` (rather than chaining degraded generations) with an explicit correction clause targeting the exact defect observed in `qc_crops.png`.
- Select the verified best candidate and copy it to `/app/output/figure.png`. Save a valid draft to `/app/output/` as soon as Round 1 passes basic checks (or before step 45) so budget limits never leave empty outputs.

### Step 5: Write `labels_check.json`, `result.json` & Run Advisory Audit
1. **Write `/app/output/labels_check.json`**:
   - If `/input/task.md` specifies explicit field names for `labels_check.json`, follow them strictly.
   - Otherwise populate `/app/work/labels_check_template.json` for **every** target edit, deletion, and key preserved region, replacing every placeholder with honestly observed values (`observed_text`, `language_match`, `spelling_and_symbols_match`, `layout_legible`, `non_target_untouched`, `status`, `verification_method`, `notes`).
2. **Write `/app/output/result.json`**:
   - Must contain exact `case_id` from `/input/case.json` and **all** `output_contract` fields using their expected relative paths (e.g., `"figure": "figure.png"`, `"labels_check": "labels_check.json"`).
   - Include honest metadata: `status` (`"completed"` | `"partial"` | `"failed"`), `target_language`, `model_used`, `iterations`, `visual_qc_summary`, and `uncertainty` (`[]` if fully verified).
3. **Run advisory audit**:
```bash
python3 "$SKILL_DIR/scripts/audit_output.py" \
  --result /app/output/result.json \
  --case /input/case.json \
  --out /app/work/audit_report.json
```
Resolve any reported errors (missing contract files, `case_id` mismatch, corrupted PNG, unreplaced placeholders, or omitted `terms.json` entries) until `"passed": true`.

---

## Edge Cases & Failure Honesty
- **Missing or unreadable `original.png`**: Do not invent a synthetic replacement figure. Emit an honest `/app/output/result.json` with `"status": "failed"` and exact missing-file diagnostics in `uncertainty`.
- **Image-gen resource unavailable or failing**: Record the exact command/API failure in `result.json` (`uncertainty`) without fabricating a "verified" pass or copying `original.png` unchanged while claiming edits succeeded.
- **No OCR backend installed**: Rely on visual inspection of `qc_compare.png` and `qc_crops.png` (or record `"verification_method": "pixel_diff_and_geometry_qc"` honestly if no vision reader is available).
