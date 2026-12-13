# Minimal End-to-End Example (Illustrative Only)

> **Note**: All inputs and outputs below are **illustrative minimal examples** demonstrating the `sci-data-viz` interface and workflow. They are **not** formal hidden-case answers.

## 1. Illustrative Input

Suppose `/input/` contains `case.json`, `task.md`, and a small SQLite table `catalyst_runs` (or equivalent CSV):

```json
{
  "case_id": "example-catalyst-01",
  "output_contract": {
    "required_fields": ["case_id", "status", "figures", "caption", "sources", "change_records", "uncertainty"]
  }
}
```

Sample rows in `catalyst_runs`:

| run_id | catalyst_group | temperature_degC | conversion_pct |
| :--- | :--- | :---: | :---: |
| R01 | Control | 300 | 42.1 |
| R02 | Control | 300 | 44.5 |
| R03 | Control | 300 | -999 |
| R04 | Ni-NC | 300 | 76.4 |
| R05 | Ni-NC | 300 | 79.2 |
| R06 | Ni-NC | 300 | `<LOD` |

## 2. Commands Executed

```bash
SKILL_DIR="/skills/weekly-skill"

# Step 1: Inspect case, SQLite/CSV schema, sentinels, and fonts
python3 "$SKILL_DIR/scripts/inspect_case.py" \
  --case /input/case.json --task /input/task.md --input-dir /input \
  --out /app/work/case_profile.json

# Step 2: Generate chart selection & journal export plan
python3 "$SKILL_DIR/scripts/plan_viz.py" \
  --profile /app/work/case_profile.json \
  --table catalyst_runs --goal grouped_comparison \
  --group catalyst_group --y conversion_pct --journal nature_single \
  --out /app/work/viz_plan.json

# Step 3: Run reproducible plotting script (imports viz_kit)
python3 /app/output/plot_figures.py

# Step 4: Advisory visual, accessibility, font & manifest inspection
python3 "$SKILL_DIR/scripts/inspect_figure.py" \
  --image /app/output/fig1.png \
  --vector /app/output/fig1.pdf --vector /app/output/fig1.svg \
  --manifest /app/output/fig1_manifest.json \
  --preset nature_single \
  --out /app/work/fig1_inspection.json

# Step 5: Advisory deliverable audit
python3 "$SKILL_DIR/scripts/audit_output.py" \
  --result /app/output/result.json --case /input/case.json \
  --output-dir /app/output --out /app/work/audit_report.json
```

## 3. Illustrative Outputs (Example Only)

### `inspect_case.py` stdout (example)
```text
[inspect_case] case_id=example-catalyst-01 datasets=1 docs=0 cjk_required=False
[inspect_case] output_contract_keys=['case_id', 'status', 'figures', 'caption', 'sources', 'change_records', 'uncertainty']
[inspect_case] cjk_fonts=[] sans_fonts=['DejaVu Sans', 'Liberation Sans']
  - data.sqlite::catalyst_runs (sqlite): rows=6 cols=4 dups=0 num=2 cat=1 dt=0 dirty_cols=['conversion_pct']
[inspect_case] profile written -> /app/work/case_profile.json
```

### `inspect_figure.py` stdout (example)
```text
[inspect_figure] fig1.png: status=pass errors=0 warnings=0
[inspect_figure] size=1028x812px dpi=300.0 whitespace=0.84 edge_ink={'top': 0.0, 'bottom': 0.0, 'left': 0.0, 'right': 0.0}
[inspect_figure] cvd_min_dist: deut=0.417 prot=0.453 gray_dY=0.221
```

### `/app/output/result.json` (example excerpt)
```json
{
  "case_id": "example-catalyst-01",
  "status": "completed",
  "figures": [
    {
      "figure_id": "fig1",
      "chart_type": "box_plus_strip",
      "png_path": "/app/output/fig1.png",
      "vector_paths": ["/app/output/fig1.pdf", "/app/output/fig1.svg"],
      "script_path": "/app/output/plot_figures.py",
      "manifest_path": "/app/output/fig1_manifest.json"
    }
  ],
  "caption": "Catalyst conversion comparison at 300 degC. Boxes show median and IQR, diamonds show mean +/- 95% CI, overlaid with individual runs (Control n=2, Ni-NC n=2; 1 numeric sentinel -999 and 1 <LOD excluded without zero-imputation).",
  "sources": [
    {
      "source_path": "/input/data.sqlite",
      "table_or_sheet": "catalyst_runs",
      "query_or_filter": "SELECT * FROM \"catalyst_runs\"",
      "rows_raw": 6,
      "rows_plotted": 4
    }
  ],
  "change_records": [
    {
      "action": "sentinel_to_nan",
      "target": "conversion_pct",
      "details": "Converted 1 numeric sentinel (-999) and 1 <LOD token to NaN without zero-imputation."
    }
  ],
  "uncertainty": [
    {
      "target": "statistical_power",
      "reason": "small_sample",
      "details": "Only n=2 valid replicates per group after sentinel exclusion; inferential p-value is underpowered.",
      "human_handoff": "Confirm whether additional experimental replicates exist."
    }
  ]
}
```
