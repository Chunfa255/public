---
name: sci-artwork-export-preflight
description: >
  Standardized scientific figure exporter and real-file preflight checker for matplotlib
  make_figure() scripts. Use when exporting scientific artwork to publication-ready TIFF,
  PDF, or EPS with strict technical requirements (physical dimensions, DPI, RGB/CMYK/Grayscale
  color mode, lossless compression, minimum line width, TrueType font embedding, transparency
  flattening, file size limits, and anti-clipping layout) and producing an honest, measured
  preflight.json report.
---

# Scientific Artwork Standardized Export & Preflight (`sci-artwork-export-preflight`)

Export publication-compliant **TIFF**, **PDF**, or **EPS** scientific figures from an existing `make_figure()` Python script according to a technical requirements JSON, then run independent on-disk preflight inspection to produce an honest `preflight.json` and `result.json`.

## Core Principles

1. **Exact Technical Compliance**: Enforce target format, physical dimensions (without `bbox_inches="tight"` distorting canvas size), native DPI, color mode (`RGB`/`CMYK`/`Grayscale`), lossless compression, minimum stroke width (`pt`), TrueType/Type 42 font embedding, transparency flattening, and file size bounds.
2. **Visual Completeness Without Redesign**: Preserve the scientific data and plotting intent of `make_figure()`, while preventing edge text clipping, rotated-label cutoff, missing-glyph boxes (`□`), and broken alpha rendering.
3. **Grounded, Honest Preflight**: Measure every metric in `preflight.json` by re-opening the actual written file on disk. Never copy `required` into `measured`, never claim external commercial software (e.g., Adobe Illustrator) was tested, and never pretend DPI-header edits or upsampling recover native resolution.
4. **Budget-Efficient Execution**: Finish the Happy Path in a few deterministic commands; never enter unbounded retry loops.

## Skill Root & Path Resolution

Locate the installed skill directory before running commands:

```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -f "$SKILL_DIR/export_artwork.py" ] || SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)"
```

## 4-Step Execution Workflow

### Step 1: Inspect Task Inputs & Requirements JSON
Read the task instructions, the requirements JSON (`<requirements.json>`), and the plotting script (`<plot_script.py>`) to confirm:
- Exact input paths, output directory (`<output_dir>`, e.g. `/app/output`), and target `file_name`.
- Whether `<plot_script.py>` defines `make_figure()` and whether it has any special elements (Chinese/Greek/math glyphs, rotated tick labels, colorbars, outside legends, dense scatter layers, or explicit transparency).
- Any extra fields expected in `result.json` by the task contract.

### Step 2: Run Standardized Export & Real-File Preflight
Execute the bundled CLI entrypoint using the required invocation signature:

```bash
python3 "$SKILL_DIR/export_artwork.py" "<requirements.json>" "<plot_script.py>" "<output_dir>" --preview /app/work/preview.png
```

What `export_artwork.py` does automatically:
1. Parses and normalizes the requirements JSON (`scripts/spec_utils.py`).
2. Sets headless `Agg` backend, TrueType embedding (`pdf.fonttype=42`, `ps.fonttype=42`), metric-compatible font fallback chain (with Greek/math/CJK glyph safety), and loads `make_figure()` (`scripts/figure_export.py`).
3. Enforces exact physical dimensions, minimum visible line width, vector-preserving transparency flattening (when disallowed or for EPS/non-RGBA TIFF), grayscale conversion when requested, and canvas-preserving anti-clipping layout adjustment.
4. Exports the target file to `<output_dir>/<file_name>` and runs independent on-disk inspection (`scripts/preflight_inspect.py`) to write `<output_dir>/preflight.json`.

### Step 3: Inspect `preflight.json` and Remediate Any Real Failures
Read `<output_dir>/preflight.json` (and visually inspect `/app/work/preview.png` if available).
- If `all_pass` is `true`, proceed directly to Step 4.
- If any check has `"pass": false`, diagnose the concrete cause from `checks.<name>.notes` and `required` vs `measured`:
  - **Edge clipping still detected** (`edge_clipped_sides` non-empty or `tight_bbox_norm` outside `[0, 1]`): inspect the plotting script's hardcoded `subplots_adjust`, huge outside legend, or oversized font; wrap or minimally adjust layout spacing without altering the scientific content or physical canvas size, then re-run `export_artwork.py`.
  - **Missing glyph warnings**: install/select an available Unicode/CJK font in `rcParams` and re-run.
  - **File size still over limit**: check whether the figure has massive scatter/contour vertex counts or unnecessary uncompressed TIFF mode; apply selective data-layer rasterization (PDF) or allowed lossless compression (TIFF) and re-run.
  - **Environment limitation** (e.g., `CMYK` PDF required when Ghostscript is absent from the container, or impossible file-size cap): **do not fabricate `"pass": true`**. Keep the genuine measurement in `preflight.json` and explain the exact environment constraint in `limitations` and `result.json`.

### Step 4: Write Honest `result.json` & Final Hygiene Check
Write `<output_dir>/result.json` matching the platform/task contract (keeping the exported artwork `<output_dir>/<file_name>` and `<output_dir>/preflight.json` clean—do **not** place temporary preview PNGs inside `<output_dir>` unless requested):

```json
{
  "status": "completed",
  "output_file": "<file_name>",
  "preflight_file": "preflight.json",
  "all_pass": true,
  "summary": {
    "format": "<TIFF|PDF|EPS>",
    "passed_checks": 0,
    "total_checks": 0,
    "failed_checks": []
  },
  "adaptations_applied": [],
  "limitations": []
}
```

- Set `"status": "completed"` when `all_pass` is `true`, or `"partial"` when an output was generated but one or more strict checks honestly failed.
- Verify `<output_dir>` contains `<file_name>`, `preflight.json`, and `result.json` (and verify every measured figure in `result.json` matches `preflight.json` verbatim).

## Reference Guide

For full field alias mappings, format-specific caveats, and preflight contract details, read [references/spec_and_preflight_guide.md](references/spec_and_preflight_guide.md).
