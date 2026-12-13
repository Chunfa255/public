---
name: sci-data-viz
description: >
  Publication-grade scientific data visualization and provenance toolkit. Use when turning
  tabular or SQLite scientific datasets into verifiable, journal-ready figures (PNG >=300 DPI +
  vector PDF/SVG) with principled chart selection, explicit missing/outlier/duplicate handling,
  statistical annotations, colorblind-safe and grayscale-distinguishable encoding, standalone
  captions, reproducible plotting scripts, and automated visual/manifest self-inspection.
---

# Scientific Data Visualization (`sci-data-viz`)

Turn raw scientific tables or SQLite databases into **reproducible, data-grounded, publication-ready figures** under strict honesty and budget discipline (`64` requests / `900s`).

## Core Principles
1. **数据先行 (Data & Dictionary First)**: Always inspect `/input/case.json`, `/input/task.md`, data dictionaries, and real files (CSV/TSV/JSON/SQLite) before plotting. Never assume column semantics or units from filenames, and never silently replace missing or `<LOD` entries with `0`.
2. **选型有据 (Principled Chart Selection)**: Match chart type to data structure and scientific question (e.g., boxplot/violin + raw points instead of dynamite bar charts; scatter + 95% CI fit instead of connected unsorted lines; ordered bars/dots instead of pie charts; `Okabe-Ito` + redundant markers/linestyles instead of `jet`/`rainbow`).
3. **图文同源 (Data-to-Visual Provenance)**: Compute every plotted summary statistic, sample size `n`, error-bar interval (`95% CI`, `SD`, `SEM`, or `IQR`), and statistical test directly from the dataset and save both the standalone plotting script and `*_manifest.json`.
4. **出版自检 (Visual & Accessibility Loop)**: Export `>=300 DPI` PNG + vector PDF/SVG with TrueType embedding (`pdf.fonttype=42`, `svg.fonttype='none'`), run `inspect_figure.py` to catch edge clipping, whitespace crowding, low DPI, Type 3 fonts, or grayscale/colorblind collisions, and refine once if needed.

## Skill Root & Directories
Resolve the installed skill directory before invoking scripts:
```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -d "$SKILL_DIR/scripts" ] || SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)"
mkdir -p /app/work /app/output
```
Keep intermediate files in `/app/work`; place final figures (`.png`, `.pdf`, `.svg`), reproducible plotting scripts (`.py`), manifests (`*_manifest.json`), and `/app/output/result.json` in `/app/output`.

## 5-Step Workflow

### Step 1: Inspect Case Contract, Data & Fonts (`inspect_case.py`)
```bash
python3 "$SKILL_DIR/scripts/inspect_case.py" \
  --case /input/case.json --task /input/task.md --input-dir /input \
  --out /app/work/case_profile.json
```
Read `/input/task.md` and `/app/work/case_profile.json` to confirm:
- Exact `case_id` and every required field in `output_contract`.
- All tabular files and **SQLite tables** (`sqlite_table`, row counts, dirty/sentinel columns, duplicates, unit hints).
- Whether CJK characters are present (`cjk_required`) and which fonts are installed (`cjk_fonts_available`).

### Step 2: Plan Chart Selection, Encoding & Journal Spec (`plan_viz.py`)
```bash
python3 "$SKILL_DIR/scripts/plan_viz.py" \
  --profile /app/work/case_profile.json \
  --goal auto --journal nature_double \
  --out /app/work/viz_plan.json
```
Pass `--table`, `--x`, `--y`, `--group`, or `--journal` (`nature_single`, `nature_1_5`, `nature_double`, `acs_single`, `acs_double`, `ieee_single`, `report_wide`) to match task requirements. Review `chart_selection.primary`, `rejected_antipatterns`, `statistical_spec`, `scale_advice`, and `cleaning_and_unit_alerts`.

### Step 3: Write & Run Reproducible Plotting Script (using `viz_kit.py`)
Write a clean, self-contained script `/app/output/plot_figures.py` that imports `viz_kit` (or embeds equivalent calls so anyone can rerun it directly):
```python
import sys
from pathlib import Path
sys.path.insert(0, "/skills/weekly-skill/scripts")
import matplotlib.pyplot as plt
import viz_kit

style = viz_kit.configure_publication_style(preset="nature_double", cjk=False)  # set cjk=True if case_profile.cjk_required is True (and use mathtext like CO$_2$, g$^{-1}$ for sub/superscripts)
df_raw, src_meta = viz_kit.load_dataset("/input/data.sqlite", sqlite_table="measurements")
df_clean, clean_report = viz_kit.clean_dataframe(df_raw, drop_exact_duplicates=False)

fig, axes = plt.subplots(1, 2, figsize=(style["width_in"], 3.4), constrained_layout=True)
g_stats = viz_kit.plot_grouped_distribution(axes[0], df_clean, group_col="group", value_col="response",
                                            ylabel="Response (MPa)", title="Group comparison")
r_stats = viz_kit.plot_scatter_regression(axes[1], df_clean, x_col="predictor", y_col="response",
                                          group_col="group", xlabel="Predictor (kg/m³)",
                                          ylabel="Response (MPa)", title="Predictor relationship")
viz_kit.add_panel_labels(axes)

manifest = {
    "figure_id": "fig1",
    "title": "Group comparison and predictor relationship",
    "script_path": "/app/output/plot_figures.py",
    "source_files": [src_meta["source_path"]],
    "sql_queries": [src_meta["sql_query"]] if "sql_query" in src_meta else [],
    "chart_type": "multi_panel_box_strip_and_scatter_fit",
    "journal_preset": "nature_double",
    "palette": viz_kit.get_palette("okabe_ito", 3),
    "redundant_encoding": "markers + direct_n_labels",
    "axes": [
        {"panel": "a", "x_label": "Group", "x_unit": "categorical", "x_scale": "linear",
         "y_label": "Response", "y_unit": "MPa", "y_scale": "linear"},
        {"panel": "b", "x_label": "Predictor", "x_unit": "kg/m³", "x_scale": "linear",
         "y_label": "Response", "y_unit": "MPa", "y_scale": "linear"}
    ],
    "error_bar_definition": "Mean ± 95% CI (box shows median and IQR; whiskers 1.5x IQR)",
    "sample_sizes": {"total_raw": len(df_raw), "total_plotted": g_stats["total_plotted"],
                     "excluded": len(df_raw) - g_stats["total_plotted"],
                     "by_group": {k: v["n"] for k, v in g_stats["by_group"].items()}},
    "plotted_statistics": {"grouped": g_stats, "regression": r_stats},
    "cleaning_rules": [clean_report],
}
manifest["caption"] = viz_kit.generate_caption_draft(manifest)
viz_kit.save_publication_figure(fig, "/app/output/fig1", manifest=manifest, dpi=300, formats=("png", "pdf", "svg"))
```
Run `python3 /app/output/plot_figures.py` and verify exit code 0.

### Step 4: Advisory Visual & Accessibility Inspection (`inspect_figure.py`)
```bash
python3 "$SKILL_DIR/scripts/inspect_figure.py" \
  --image /app/output/fig1.png \
  --vector /app/output/fig1.pdf --vector /app/output/fig1.svg \
  --manifest /app/output/fig1_manifest.json \
  --preset nature_double \
  --out /app/work/fig1_inspection.json
```
Check reported metrics (`size`, `dpi`, `whitespace_ratio`, `edge_ink`, `cvd_min_dist`, vector font type). If any `error` or meaningful `warning` (e.g., `possible_edge_clipping`, `forbidden_rainbow_colormap`, `pdf_type3_font_detected`) appears, apply a single targeted fix in `plot_figures.py` and re-run.

### Step 5: Write `/app/output/result.json` Early & Audit (`audit_output.py`)
Write `/app/output/result.json` covering:
- Exact `case_id` and **all** fields required by `/input/case.json`'s `output_contract`.
- Provenance envelope: `status`, `sources` (exact files, SQL queries, raw vs. plotted row counts), `change_records` (missing sentinels, duplicates, visual fixes), `uncertainty` (unspecified units, small-sample/non-normal caveats, missing CJK fonts, outliers retained vs. excluded), and `figures` (paths to `.png`, `.pdf`/`.svg`, `.py`, `*_manifest.json`, and standalone `caption`).

Run the non-blocking deliverable audit:
```bash
python3 "$SKILL_DIR/scripts/audit_output.py" \
  --result /app/output/result.json \
  --case /input/case.json \
  --output-dir /app/output \
  --out /app/work/audit_report.json
```
Fix any reported `errors` (e.g., missing contract keys or broken artifact paths) before finishing.

## Edge Cases & Honesty Rules
- **Missing values & `<LOD`**: Distinguish true `0`, `<LOD`/`ND`, text missing tokens, and numeric sentinels (`-999`). Convert sentinels to `NaN` explicitly and record exact excluded counts; never impute missing values as `0`.
- **Outliers & duplicates**: Flag IQR outliers and exact/near duplicates in `change_records` and `uncertainty`; do not silently drop valid extreme measurements without domain or rule justification.
- **Units unspecified in source**: Never invent physical units. Label as `"unitless / unspecified in source"` and record in `uncertainty`.
- **Category overflow (`>6` groups)** or **extreme dynamic range (`max/min >= 100`, all positive)**: Use small-multiple facets / top-k grouping and consider log scaling with explicit tick labels rather than cramped hues or clipped axes.
- **Missing CJK font in container**: If `cjk_fonts_available` is empty while Chinese text exists, note it in `uncertainty` (`reason: "cjk_font_unavailable"`) and provide clear English/ASCII axis labels (with Chinese mapping in caption/JSON) so figures never render tofu boxes (`□□□`).
