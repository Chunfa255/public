---
name: sci-figure-text-bilingual
description: >
  Scientific figure text correction, scientific symbol/formula refinement, long-title reflow,
  element deletion, and EN-ZH bilingual/Chinese figure typography using hybrid deterministic
  SVG/solid-box typesetting and image-editing models with Unicode/glyph guards and anti-swap QC.
---

# Scientific Figure Text Correction & EN-ZH Bilingual Typography (`sci-figure-text-bilingual`)

Fix typos, acronyms, units, formulas, long titles, deletions, and Chinese/English/bilingual labels in scientific figures with exact textual/Unicode fidelity, clean typography, per-ID anti-swap verification, and zero non-target drift.

## Non-Negotiable Rules
1. **Language Lock**: Follow the exact target language version (`en`, `zh`, or `bilingual`) in `/input/task.md` and `/input/capability_scope.json`. Never translate an English figure into Chinese merely because `task.md` is written in Chinese, and never generate extra unrequested language versions.
2. **Terminology & Unicode Fidelity**: Apply `/input/terms.json` verbatim. Preserve every qualifier, unit, subscript/superscript, and exact Unicode codepoint—never silently substitute lookalikes such as `μ` (`U+03BC`) vs `µ` (`U+00B5`), `−` (`U+2212`) vs `-` (`U+002D`), or `°` (`U+00B0`) vs `º` (`U+00BA`).
3. **Preserve Non-Target Graphics & Anti-Swap**: Keep layout, canvas ratio, colors, arrows, connectors, and untouched labels intact. Verify each edited label individually against its own location/ID so labels are never swapped.
4. **Honest Deliverables & Early Checkpoint**: Produce real `/app/output/` artifacts matching `/input/case.json` `output_contract`. Save a valid draft before step 45 and record honest verification methods and `uncertainty` in `/app/output/labels_check.json` and `/app/output/result.json`.

## Skill Root & Directories
```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -d "$SKILL_DIR/scripts" ] || SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)"
mkdir -p /app/work/qc /app/output
```

---

## 5-Step Workflow

### Step 1: Inspect Case Contract, Source Kind, Fonts & Resources
Run `inspect_case.py` first (supports both `.png`/raster and `.svg`, safely redacting secrets):
```bash
python3 "$SKILL_DIR/scripts/inspect_case.py" \
  --case /input/case.json --task /input/task.md --input-dir /input \
  --out /app/work/case_brief.json
```
Check `/app/work/case_brief.json`:
- `case_id` and every field/path in `output_contract` (`figure.png`, `labels_check.json`, or `figure.svg` if specified).
- `source_kind` (`svg` vs `raster`) and `recommended_strategy`.
- `unicode_risks` and `font_glyph_probe` (missing glyphs or confusable symbols).
- Image-editing resource in `resources_yaml_found` (`environment/resources.yaml`).

### Step 2: Build Deterministic Edit Plan, Unicode Guard & Prompt Draft
```bash
python3 "$SKILL_DIR/scripts/build_prompt_plan.py" \
  --brief /app/work/case_brief.json \
  --rules "$SKILL_DIR/resources/editing_rules.json" \
  --out-prompt /app/work/prompt_draft.md \
  --out-labels-tpl /app/work/labels_check_template.json
```
Read `/app/work/prompt_draft.md` for the verbatim `terms.json` mapping, wrap hints (never breaking `number + unit`, `p < 0.05`, or chemical formulas), and **Unicode Homoglyph & Font-Glyph Guard** (`U+XXXX` codepoints).

### Step 3: Execute Optimal Edit Route (Deterministic Fast-Path or Image Model + Pixel-Lock)

Choose the cleanest route supported by the case inputs and `task.md`:

- **Route A — Static SVG Deterministic Fast Path** (when `source_kind` is `svg` and `svg_fast_path_ready` is `true`):
  Create `/app/work/plan.json` mapping each `<text>` `id`, `before`, pixel `box: [x,y,w,h]`, `fill`, `font`, and target text, then run:
  ```bash
  python3 "$SKILL_DIR/scripts/deterministic_edit.py" svg \
    --case /input/case.json --plan /app/work/plan.json --out-dir /app/work/det_svg
  ```
  This verifies original positions (preventing box swaps), checks `fc-match` + `fontTools` glyph coverage, runs DP line wrapping inside `[min_size, max_size]`, verifies untouched SVG XML byte-for-byte, renders `figure.png`, and checks `outside_changed_pixels == 0` and line spacing. If Inkscape/rsvg-convert is unavailable or SVG uses unsupported transforms, fall back cleanly to Route C.

- **Route B — Verified Solid-Box PNG Deterministic Typesetting** (for flowchart/diagram labels inside confirmed uniform solid-color boxes, when `task.md` permits deterministic editing):
  1. Probe candidate boxes and hex colors:
     ```bash
     python3 "$SKILL_DIR/scripts/deterministic_edit.py" probe-boxes \
       --image /input/original.png --out /app/work/probed_boxes.json
     ```
  2. Visually confirm each target box `[x, y, w, h]` contains **only** the old label on a uniform `#RRGGBB` fill with zero crossing arrows/lines (`"confirmed_text_only": true`), write `/app/work/plan.json`, and run:
     ```bash
     python3 "$SKILL_DIR/scripts/deterministic_edit.py" png-boxes \
       --plan /app/work/plan.json --out-dir /app/work/det_png
     ```
     This guarantees 0% spelling/CJK stroke errors and 0 outside pixel drift. If any box fails `unsafe_background` or `missing_glyph`, switch that case/region to Route C.

- **Route C — Image-Editing Model (Primary Path for Complex/Textured PNGs & Deletions)**:
  Invoke the image-editing tool declared in `environment/resources.yaml`, passing `/input/original.png` and the structured prompt from Step 2 (include exact codepoints for confusable symbols, character-by-character spelling for acronyms, balanced wrap plan, and strict non-target preservation). Save to `/app/work/round1_figure.png`.
  - **Hybrid Refinement Options**:
    - *Outside-Pixel Lock*: If the edited figure has exact target edits inside known boxes/ROIs (`--plan` or `--rois`) and aligns geometrically with `original.png`, eliminate collateral background drift via:
      ```bash
      python3 "$SKILL_DIR/scripts/deterministic_edit.py" lock-outside \
        --original /input/original.png --candidate /app/work/round1_figure.png \
        --rois "x0,y0,x1,y1;..." --out /app/work/round1_locked.png
      ```
    - *Background-Repair + Deterministic Overlay*: For stubborn CJK/formula spelling on non-solid backgrounds, instruct the image model to **only remove the old text and restore background** (`/app/work/blank.png`), then overlay exact typography via `deterministic_edit.py png-boxes --blank-image /app/work/blank.png --lock-outside`.

### Step 4: Visual QC, Per-Box Anti-Swap Check & Targeted Retry (Max 2 Retries)
Run non-blocking visual QC (pass `--plan /app/work/plan.json` whenever box coordinates exist to enable per-ID anti-swap, border-clipping, and contrast checks):
```bash
python3 "$SKILL_DIR/scripts/visual_qc.py" \
  --original /input/original.png --candidate /app/work/round1_figure.png \
  --out-dir /app/work/qc --mode auto
```
Inspect `/app/work/qc/qc_report.json`, `/app/work/qc/qc_compare.png`, and `/app/work/qc/qc_crops.png`:
1. Exact spelling, numbers, units, and Unicode codepoints (`μ` vs `µ`, `−` vs `-`).
2. Strict language lock (zero unintended EN/ZH leakage).
3. Clean line breaks, font hierarchy, zero overflow/collision, readable contrast.
4. Zero swapped boxes and intact non-target arrows/colors/labels.

If defective, regenerate from `/input/original.png` (at most 2 targeted retries) or apply `lock-outside` / hybrid overlay. Copy verified best image to `/app/output/figure.png` (and `figure.svg` if SVG contract requires it) early to guard against step limits.

### Step 5: Write `labels_check.json`, `result.json` & Run Advisory Audit
1. Populate `/app/output/labels_check.json` (follow any explicit schema in `task.md`, otherwise fill `/app/work/labels_check_template.json` honestly for every target/preserved item).
2. Write `/app/output/result.json` with exact `case_id`, all `output_contract` paths/fields, `status`, `model_used`, `iterations`, and honest `uncertainty`.
3. Run advisory audit until `"passed": true`:
```bash
python3 "$SKILL_DIR/scripts/audit_output.py" \
  --result /app/output/result.json --case /input/case.json \
  --out /app/work/audit_report.json
```

## Edge Cases & Honesty
- Missing `original.png`/`original.svg` or failing image-gen tool: never synthesize fake replacements; write honest `result.json` (`"status": "failed"` or `"partial"`) with exact diagnostics in `uncertainty`.
- No OCR backend: inspect `qc_compare.png` and `qc_crops.png` visually (or record `"verification_method": "pixel_diff_and_geometry_qc"` honestly).
