---
name: sci-multistep-data-analysis
description: >
  End-to-end multistep scientific data analysis workflow for tabular files (CSV/TSV/Excel/JSON)
  and SQLite databases. Orchestrates schema & dictionary profiling, auditable reversible data
  cleaning (missing/LOD distinction, deduplication, outlier flagging, unit conversion),
  assumption-checked descriptive/inferential statistics (effect sizes, 95% CIs, Holm/BH-FDR
  multiple comparisons, OLS diagnostics), publication-grade Matplotlib visualization with
  automated PNG layout checks, and numeric back-fill report reconciliation.
---

# Multistep Scientific Data Analysis (`sci-multistep-data-analysis`)

Execute an auditable, reproducible, end-to-end scientific data analysis pipeline from raw tables or SQLite databases to verified figures, structured `result.json`, and back-filled reports within strict Harbor execution budgets (64 requests / 900s).

## Core Principles
1. **Read Actual Inputs First**: Always inspect `/input/case.json`, `/input/task.md`, data dictionaries, and raw files before assuming column names, units, or domain semantics.
2. **Never Silently Distort Raw Data**: Never overwrite raw files; distinguish `missing` / `sentinel (-999, NA)` / `below-LOD (<0.01, ND)` / `true 0`; flag outliers with explicit rules instead of blind deletion.
3. **Check Assumptions Before Testing**: Verify normality (Shapiro-Wilk / D'Agostino-Pearson), variance homogeneity (Brown-Forsythe Levene), and sample size / zero-variance guards before choosing parametric vs non-parametric tests. Always pair p-values with matched effect sizes, 95% CIs, and physical units.
4. **Data-Bound Visuals & Numeric Back-Fill**: Generate PNG figures directly from cleaned data and analysis JSON; inspect visual audit warnings (overlaps/clipping); ensure every number in the final report traces back to computed `facts`.
5. **Honest Boundaries & Non-Blocking Audit**: Record limitations, failed queries, missing data, and exact cleaning/SQL provenance honestly. Never use placeholder strings (`TODO`, `TBD`) or fabricate missing numbers.

## Skill Root & Directory Setup
Locate the installed skill directory and prepare working/output directories:
```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -d "$SKILL_DIR/scripts" ] || SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)"
mkdir -p /app/work /app/output/figures
```
Keep intermediate artifacts in `/app/work` and place final deliverables (`result.json`, `report.md`, cleaned tables, figures, reproducible scripts/logs) under `/app/output`.

## Mandatory 5-Step Workflow

### Step 1: Inspect Case Contract, Files & SQLite Schemas
Profile `/input/case.json`, `/input/task.md`, all tabular files, SQLite databases (read-only), and installed Python package versions:
```bash
python3 "$SKILL_DIR/scripts/inspect_case.py" \
  --case /input/case.json --task /input/task.md --input-dir /input \
  --out /app/work/case_brief.json
```
Read `/app/work/case_brief.json` and `/input/task.md` carefully to note:
- Exact `case_id` and every required field in `output_contract`.
- File encodings, delimiters, sentinel missing values, duplicate counts, and SQLite tables/DDL.
- Any data dictionary or unit specifications provided in `/input`.

### Step 2: Auditable Cleaning & Field Alignment
Write a compact declarative rules file (`/app/work/cleaning_rules.json`) matching the task requirements (column renames, unit conversions, `dedup_keys`, `missing_strategy`, `outlier_rules`) — or run with conservative flag-only defaults if no destructive rule is requested:
```bash
python3 "$SKILL_DIR/scripts/clean_and_audit.py" \
  --input "<RAW_CSV_OR_SQLITE>" \
  --rules /app/work/cleaning_rules.json \
  --out-data /app/work/cleaned_data.csv \
  --out-audit /app/work/cleaning_audit.json
```
For SQLite sources, pass `--table "<TABLE>"` or `--sql "SELECT ..."` (read-only `SELECT`/`WITH` queries only).
Review `/app/work/cleaning_audit.json` to confirm exact before/after row counts, SHA-256 hashes, censored/LOD counts, duplicate actions, and outlier flags. Copy `/app/work/cleaned_data.csv` and `/app/work/cleaning_audit.json` to `/app/output/` when deliverable.

### Step 3: Assumption-Checked Statistical Analysis & SQL Provenance
Run descriptive statistics, group comparisons, correlations, OLS regression diagnostics, or read-only SQLite queries via a single declarative spec (`/app/work/analysis_spec.json`) to save agent turns:
```bash
python3 "$SKILL_DIR/scripts/run_analysis.py" \
  --data /app/work/cleaned_data.csv \
  --spec /app/work/analysis_spec.json \
  --out /app/work/analysis_results.json
```
Example `analysis_spec.json`:
```json
{
  "units": {"strength": "MPa", "cement": "kg/m^3"},
  "tasks": [
    {"name": "desc_all", "mode": "describe", "columns": ["strength", "cement"]},
    {"name": "by_group", "mode": "group", "target": "strength", "group": "age_group"},
    {"name": "corr_mat", "mode": "correlate", "columns": ["strength", "cement", "water"]},
    {"name": "ols_fit", "mode": "regress", "target": "strength", "features": ["cement", "water"]}
  ]
}
```
See `$SKILL_DIR/resources/statistical_routing_matrix.json` for the exact assumption-routing and effect-size rules. If the task requires direct SQLite aggregation/joins, run `--data "<DB_PATH>" --sql "SELECT ..." --export-query-csv /app/work/query_result.csv --mode sql_only` so the exact SQL text, timing, and output hash are logged.

### Step 4: Data-Bound Visualization & Automated Visual Self-Check
Generate 300-DPI PNG charts bound directly to cleaned data with explicit axis units, sample sizes (`n=...`), and error-bar semantics, and run automated overlap/clipping/blank-canvas checks:
```bash
python3 "$SKILL_DIR/scripts/plot_and_check.py" \
  --data /app/work/cleaned_data.csv \
  --spec /app/work/plot_spec.json \
  --out-dir /app/output/figures \
  --out-audit /app/work/plot_audit.json
```
Example `plot_spec.json`:
```json
{
  "plots": [
    {"kind": "group", "x": "species", "y": "petal_length", "xlabel": "Species", "ylabel": "Petal length (cm)", "filename": "fig1_group_comparison.png"},
    {"kind": "scatter", "x": "cement", "y": "strength", "xlabel": "Cement (kg/m^3)", "ylabel": "Compressive strength (MPa)", "filename": "fig2_scatter_ols.png"},
    {"kind": "corr", "columns": ["cement", "water", "strength"], "method": "spearman", "filename": "fig3_correlation_heatmap.png"}
  ]
}
```
Check `/app/work/plot_audit.json`: if any figure reports `needs_visual_review` (text overlap, out-of-bounds text, or border clipping), adjust figure titles/labels or figure size and re-run once before finalizing.

### Step 5: Report Back-Fill, `result.json` Assembly & Advisory Audit
1. Write `/app/output/report.md` directly citing computed numbers from `/app/work/cleaning_audit.json` and `/app/work/analysis_results.json` (`facts`), including:
   - Data provenance (input files, SHA-256, SQL queries, Python/package versions, seed `42`).
   - Cleaning summary table (rows before/after, missing vs `<LOD` vs true zero, duplicates, outlier flags).
   - Statistical conclusions separating **statistical significance** (test statistic, df, raw & adjusted p-value) from **practical magnitude** (effect size + 95% CI in physical units) and assumption check outcomes.
   - Explicit limitations, anomalies, and items requiring human/domain confirmation.
2. Assemble `/app/output/result.json` containing `case_id`, **every field required by `output_contract`**, plus `status`, `sources`, `uncertainty`, and `change_records`. Save an early honest version before polishing if budget gets tight.
3. Run the non-blocking advisory auditor:
```bash
python3 "$SKILL_DIR/scripts/audit_output.py" \
  --case-brief /app/work/case_brief.json \
  --output-dir /app/output \
  --work-dir /app/work \
  --out /app/work/output_audit.json
```
Fix any `HIGH` advisories (missing contract fields, `case_id` mismatch, placeholder tokens, zero-byte files, numeric back-fill discrepancies) and finish cleanly.

## Exception & Boundary Handling
- **Empty table / missing column / zero-variance group / `n < 3`**: Scripts return structured `status` + `limitations` instead of crashing; record the exact condition in `result.json["uncertainty"]` and skip invalid inferential tests rather than forcing a meaningless p-value.
- **SQLite query error or missing table**: Verify actual table/column names from `case_brief.json` (`tables[].ddl`) and retry with read-only SQL; if a requested field genuinely does not exist in the database, document the schema gap honestly.
- **Encoding / ragged rows**: `inspect_case.py` and `clean_and_audit.py` automatically try `utf-8-sig`, `utf-8`, `gb18030`, `cp1252`, `latin1` and log `ragged_rows` / `type_cast_issues` for explicit reporting.
- **Scope boundary**: This Skill does not design prospective wet-lab experiments, estimate a priori sample size, or fabricate unavailable domain metadata.
