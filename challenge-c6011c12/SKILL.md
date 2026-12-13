---
name: sci-series-style-unifier
description: >
  Reusable skill for unifying visual style, typography, color palettes, vector assets/icons, and
  canonical scientific terminology across a series of related scientific figures (editable SVG +
  PNG preview), while preserving original scientific content, layout orientation, and node counts,
  and enabling new or replaced figures to reuse confirmed style and asset rules.
---

# Scientific Figure Series Unifier (`sci-series-style-unifier`)

Unify object rendering, reusable icons/assets, color palettes, stroke geometry, typography, and terminology across a series of scientific figures—and keep the resulting style and asset rules immediately reusable when adding or replacing figures.

## Skill Root & Runtime Paths
Resolve the skill directory before running scripts:
```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -d "$SKILL_DIR/scripts" ] || SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)"
```
Use `/app/work` for intermediate files and `/app/output` for all final deliverables (including `/app/output/result.json`).

## Core 5-Step Workflow

### Step 1: Inspect Case Contract, Inputs & Environment
Always read `/input/case.json` and `/input/task.md` via `inspect_case.py` first—never guess file paths, required `output_contract` fields, or available renderers/image-gen tools:
```bash
mkdir -p /app/work /app/output/figures /app/output/previews
python3 "$SKILL_DIR/scripts/inspect_case.py" \
  --case /input/case.json \
  --task /input/task.md \
  --input-dir /input \
  --out /app/work/case_brief.json
```
Check `/app/work/case_brief.json` and `/input/task.md` to confirm:
- `case_id` and every required field/path in `output_contract` (see `resources/output_contract_guide.md`);
- All series figures (`series_svgs`), external icon assets (`asset_svgs`), `style.json`, `assets_map.json`, `terms.csv`, or raster inputs;
- Whether `environment/resources.yaml` exposes an external image-generation tool (if a case requires raster image generation instead of editable SVG, follow Section 4 of `resources/style_and_asset_rules.md`).

### Step 2: Unify Existing Series & Export Reusable Configs
Run the deterministic unification engine to apply `style.json`, bind external SVG assets via `<defs><symbol>` + `<use>`, normalize `terms.csv`, and preserve exact node counts, layout orientation, and scientific labels:
```bash
python3 "$SKILL_DIR/scripts/unify_series.py" unify \
  --from-brief /app/work/case_brief.json \
  --out-dir /app/output/figures \
  --style-out /app/output/style_config.json \
  --asset-map-out /app/output/asset_mapping.json \
  --report-out /app/work/unify_report.json
```
- If `output_contract` specifies custom output filenames or paths, pass `--output-map <map.json>` or place files at the exact contracted paths.
- Inspect `/app/work/unify_report.json` to verify every series SVG was processed, every expected asset bound cleanly, and `terms.csv` canonicalizations applied accurately.

### Step 3: Add or Replace a Figure (If Requested by the Case)
When `/input/task.md` or `/input/case.json` requires creating a new figure or replacing an existing figure in the series:
1. Write a clean JSON spec `/app/work/new_figure_spec.json` (`title`, `orientation`, `nodes: [{id, label, sublabel, role, asset}]`, `edges: [{from, to, label}]`).
2. Generate the figure strictly reusing the confirmed style and asset configs from Step 2:
```bash
python3 "$SKILL_DIR/scripts/unify_series.py" add-figure \
  --spec /app/work/new_figure_spec.json \
  --style /app/output/style_config.json \
  --assets-map /app/output/asset_mapping.json \
  --out /app/output/figures/<new_figure>.svg
```
3. If an existing figure needs manual scientific refinement after automated unification (e.g., adjusting a custom legend or arrow route), edit the generated SVG directly while keeping its `<defs>`, `font-family`, palette hex codes, `stroke-width`, and `<use>` asset bindings intact.

### Step 4: Render PNG Previews
Render every unified SVG to PNG preview (automatically selects `cairosvg` → `rsvg-convert` → `resvg` → `inkscape` → `magick` → pure-Python `Pillow` supersampled fallback):
```bash
python3 "$SKILL_DIR/scripts/render_preview.py" \
  /app/output/figures \
  --out-dir /app/output/previews \
  --scale 2.0
```
If `output_contract` requires PNGs in a specific directory or filename, write or copy them there as well.

### Step 5: Write `/app/output/result.json` & Run Advisory Audit
1. Construct `/app/output/result.json` matching `case_id` and **every** mandatory key/path in `output_contract` (save an early valid draft before final polish so budget limits never lose progress).
2. Run the non-blocking advisory auditor to verify contract completeness, cross-figure style/font/stroke consistency, node-count and orientation parity, terminology normalization, SVG text bounds, and PNG integrity:
```bash
python3 "$SKILL_DIR/scripts/audit_series.py" \
  --input-svgs <original_series_svgs...> \
  --output-svgs /app/output/figures/*.svg \
  --style-config /app/output/style_config.json \
  --asset-mapping /app/output/asset_mapping.json \
  --previews /app/output/previews/*.png \
  --result /app/output/result.json \
  --case /input/case.json \
  --out /app/work/audit_report.json
```
3. Pass `--terms <terms.csv>` whenever the case includes a terminology file. Fix any reported `errors` or real visual/text clipping `warnings`, re-render affected PNGs, and re-run `audit_series.py` until `"passed": true`.

## Non-Negotiable Quality & Honesty Rules
- **Deliver real generated files**: Always deliver actual unified SVGs, PNG previews (where required), reusable config files, and `/app/output/result.json`—never suggestions only.
- **Preserve scientific integrity**: Never change node counts, swap layout orientation, drop scientific numbers/units, or hallucinate new scientific stages.
- **Report honestly**: Record actual tools/backends used and any genuine environment limitations in `result.json`; never fabricate checks or invent missing inputs.
