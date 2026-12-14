---
name: sci-artwork-export-preflight
description: >
  Standardized scientific figure exporter and independent on-disk preflight checker for matplotlib
  make_figure() scripts (TIFF, PDF, EPS). Use when reading /input/case.json and technical requirements
  JSON, invoking export_artwork.py <requirements.json> <plot_script.py> <output_dir>, enforcing exact
  physical dimensions, native DPI, RGB/CMYK/Grayscale color space, lossless compression, minimum stroke
  width, TrueType font embedding (zero Type 3), vector-preserving transparency flattening, anti-clipping
  layout, and producing honest preflight.json and contract-compliant result.json.
---

# Scientific Artwork Standardized Export & Preflight (`sci-artwork-export-preflight`)

Export publication-compliant **TIFF**, **PDF**, or **EPS** scientific artwork from a `make_figure()` Matplotlib script per technical requirements JSON, verify the actual written file on disk into `preflight.json`, and emit a contract-complete `/app/output/result.json` under Harbor's `64`-request / `900s` budget.

## Non-Negotiable Rules

1. **Case Contract First**: Always read `/input/case.json` and `/input/task.md` first via `inspect_case.py`. Preserve the exact `case_id`, exact target `file_name`, and **every field** listed in `output_contract` inside `/app/output/result.json`.
2. **Exact Technical Compliance Without Scientific Redesign**: Keep the scientific data, curves, and meaning of `make_figure()` intact. Enforce physical width/height without `bbox_inches="tight"` distorting canvas size, native DPI rendering, requested color space (`RGB`/`CMYK`/`Grayscale`), lossless compression, minimum visible linewidth (`pt`), TrueType/Type 42 font embedding, transparency flattening, and anti-clipping layout.
3. **Independent, Honest Preflight**: Measure every metric in `preflight.json` by re-opening the real exported file on disk (`required`, `measured`, `pass`, `method`, `notes`, and root `all_pass`). Never copy `required` into `measured`, never claim Adobe Illustrator/Photoshop/Acrobat compatibility was tested, and never fake native resolution via DPI header edits or upsampling.
4. **Early Valid Draft & Bounded Iteration**: Save a working export + `preflight.json` + `result.json` early (before step 35) and apply at most 1–2 targeted remediation passes if a check fails.

## Skill Root & Directories

Resolve the installed skill directory before running commands:

```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -f "$SKILL_DIR/export_artwork.py" ] || SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)"
mkdir -p /app/work /app/output
```

Keep temporary previews and diagnostics inside `/app/work`; place only final deliverables (`<file_name>`, `preflight.json`, `result.json`, and `export_artwork.py` if requested by `output_contract`) inside `/app/output`.

---

## 5-Step Execution Workflow

### Step 1: Inspect Case Contract, Inputs & Runtime Tools
Run the deterministic case inspector first—never assume file paths, `case_id`, or `output_contract` keys:

```bash
python3 "$SKILL_DIR/scripts/inspect_case.py" \
  --case /input/case.json --task /input/task.md --input-dir /input \
  --out /app/work/case_brief.json
```

Read `/app/work/case_brief.json` and `/input/task.md` to confirm:
- Exact `case_id` and every required field in `output_contract`.
- Exact `<requirements.json>` path and `<plot_script.py>` path (`recommended_requirements_json`, `recommended_plot_script`).
- Whether CJK glyphs, colorbars, alpha transparency, or `plt.show()` appear in `<plot_script.py>`.
- Available runtime backends (`pymupdf`, `pdffonts`, `pdfinfo`, `pdftoppm`, `ghostscript`).

### Step 2: Run Standardized Export, Real-File Preflight & Initial `result.json`
Invoke the required CLI signature (`export_artwork.py <要求.json> <作图脚本.py> <输出目录>`):

```bash
python3 "$SKILL_DIR/export_artwork.py" \
  "<requirements.json>" "<plot_script.py>" /app/output \
  --preview /app/work/preview.png \
  --case /input/case.json \
  --write-result
```

What `export_artwork.py` performs deterministically:
1. Recursively normalizes flat or nested technical requirement JSON (`scripts/spec_utils.py`), preserving aspect ratio when only one physical axis is given.
2. Pre-detects CJK needs, configures headless `Agg`, Type 42 fonts (`pdf.fonttype=42`, `ps.fonttype=42`), metric-compatible font fallbacks, and safely loads `make_figure()` with `plt.show()` suppressed (`scripts/figure_export.py`).
3. Enforces minimum visible stroke width, colorbar-safe vector transparency flattening, grayscale/CMYK conversion (including Ghostscript `pdfwrite` when installed), and canvas-preserving anti-clipping layout.
4. Writes `/app/output/<file_name>`, re-opens the written file on disk (`pymupdf` or Poppler `pdfinfo`/`pdffonts`/`pdftotext`/`pdftoppm` fallback for PDF, Pillow tags for TIFF, DSC+Ghostscript for EPS) to emit `/app/output/preflight.json`, and writes an initial contract-aligned `/app/output/result.json`.

> If `/input/case.json`'s `output_contract` or `/input/task.md` explicitly expects `export_artwork.py` as an output artifact inside `/app/output/`, copy `"$SKILL_DIR/export_artwork.py"` to `/app/output/export_artwork.py` (it automatically resolves `/skills/weekly-skill/scripts` so it runs standalone from any directory).

### Step 3: Inspect `preflight.json` & `/app/work/preview.png` (Max 2 Targeted Retries)
Read `/app/output/preflight.json` (and visually inspect `/app/work/preview.png` if a vision/image reader is available):
- If `all_pass` is `true` and preview shows zero clipping, zero text overlap, and crisp symbols, jump to Step 4.
- If any check has `"pass": false`, diagnose from `checks.<name>.required`, `measured`, and `notes`:
  - **Edge clipping / subplot overlap** (`edge_clipped_sides` non-empty or `tight_bbox_norm` outside `[0, 1]`): inspect `<plot_script.py>` for hardcoded `subplots_adjust`, huge outside legends, or oversized fonts; create a minimally adjusted wrapper copy in `/app/work/plot_wrapped.py` preserving 100% of data and labels, then re-run `export_artwork.py`.
  - **Missing glyph warnings**: pick an installed Unicode/CJK font discovered via `fc-list` and re-run.
  - **File size over limit**: verify lossless TIFF compression (`deflate`/`lzw`) or selective dense-layer rasterization in PDF without degrading text/axes.
  - **True environment or spec impossibility** (e.g., `CMYK` PDF required when Ghostscript is absent, or physically impossible file-size cap): **never fake `"pass": true`**. Keep the real measurement in `preflight.json`, set `status: "partial"` in `result.json`, and explain the exact constraint in `limitations` / `uncertainty`.

### Step 4: Verify & Audit Final `/app/output/result.json`
Ensure `/app/output/result.json` satisfies `/input/case.json`'s `case_id` and every `output_contract` key, then run the non-blocking deliverable auditor:

```bash
python3 "$SKILL_DIR/scripts/audit_output.py" \
  --output-dir /app/output \
  --case /input/case.json \
  --out /app/work/audit_report.json
```

If `audit_report.json` flags any error (missing `case_id`, missing `output_contract` field, unreplaced placeholder token, `all_pass` mismatch with `preflight.json`, or missing file), run with `--build-result` or fix `/app/output/result.json` and re-run `audit_output.py` until `"passed": true`.

### Step 5: Final Hygiene Check
Confirm `/app/output` contains:
- `<file_name>` (non-empty, readable target TIFF/PDF/EPS)
- `preflight.json` (real on-disk measurements, `required`/`measured`/`pass` per check + `all_pass`)
- `result.json` (exact `case_id`, all `output_contract` fields, consistent `status` and `all_pass`)
- Zero stray `preview*.png` files inside `/app/output` (keep previews in `/app/work`).

## Reference Guide
See [references/spec_and_preflight_guide.md](references/spec_and_preflight_guide.md) for supported JSON field aliases, format rules, and `preflight.json` schema details.
