# Minimal Usage Example (Illustrative Synthetic Example Only)

> **Note**: This document demonstrates the interface, CLI invocations, and expected structured output format using a **synthetic illustrative dataset**. It is **not** a formal evaluation case or precomputed competition answer.

## 1. Illustrative Input Structure

Suppose `/input/` contains:
- `/input/case.json`:
```json
{
  "case_id": "example_synthetic_001",
  "output_contract": {
    "required_fields": [
      "case_id",
      "status",
      "data_quality_summary",
      "descriptive_statistics",
      "inferential_statistics",
      "effect_sizes_and_cis",
      "interpretation",
      "reproducibility",
      "sources",
      "uncertainty",
      "change_records"
    ]
  }
}
```
- `/input/measurements.sqlite` containing table `assay_results(record_id, group_name, yield_mg_l)` with:
  - Missing sentinel strings (`"NA"`, `"-999"`),
  - Duplicate `record_id` rows,
  - Extreme outlier observation,
  - A companion `data_dictionary` table documenting `yield_mg_l` in `mg/L`.

## 2. Step-by-Step Invocation

```bash
SKILL_DIR="/skills/weekly-skill"
mkdir -p /app/work/cleaned /app/output/figures

# Step 1: Inspect case contract, SQLite schema, typeof() distributions, and environment
python3 "$SKILL_DIR/scripts/inspect_case.py" \
  --case /input/case.json --task /input/task.md --input-dir /input \
  --out /app/work/case_brief.json

# Step 2: Profile & non-destructively clean SQLite table (raw snapshot + sensitivity views)
python3 "$SKILL_DIR/scripts/profile_and_clean.py" \
  --input /input/measurements.sqlite --table assay_results \
  --id-cols record_id --group-cols group_name --dedup auto \
  --out-dir /app/work/cleaned --prefix assay

# Step 3: Run deterministic statistical engine with declarative spec & outlier sensitivity
cat << 'EOF' > /app/work/analysis_spec.json
{
  "units": {"yield_mg_l": "mg/L"},
  "analyses": [
    {"name": "desc_yield", "type": "describe", "columns": ["yield_mg_l"], "group": "group_name"},
    {"name": "compare_yield", "type": "compare_groups", "target": "yield_mg_l", "group": "group_name"}
  ]
}
EOF

python3 "$SKILL_DIR/scripts/run_stats.py" \
  --data /app/work/cleaned/assay_clean.csv \
  --spec /app/work/analysis_spec.json \
  --sensitivity-data no_outliers=/app/work/cleaned/assay_no_outliers.csv \
  --seed 42 \
  --out-json /app/work/stats_results.json \
  --out-md /app/work/stats_summary.md

# Step 4: Generate 300 DPI diagnostic & group comparison figures with layout check
python3 "$SKILL_DIR/scripts/make_figures.py" \
  --data /app/work/cleaned/assay_clean.csv \
  --stats /app/work/stats_results.json \
  --out-dir /app/output/figures \
  --audit-out /app/work/figure_audit.json --seed 42

# Step 5: Audit /app/output/result.json (advisory, non-blocking)
python3 "$SKILL_DIR/scripts/audit_output.py" \
  --result /app/output/result.json \
  --case /input/case.json \
  --stats /app/work/stats_results.json \
  --out /app/work/audit_report.json
```

## 3. Illustrative Structured Output (`/app/output/result.json`, Example Only)

```json
{
  "case_id": "example_synthetic_001",
  "status": "completed",
  "data_quality_summary": {
    "raw_rows": 64,
    "clean_rows": 60,
    "missing_values": {"yield_mg_l": {"count": 2, "sentinels": {"NA": 1, "-999": 1}}},
    "duplicates": {"id_duplicate_count": 4, "action": "auto_dropped_id_duplicates_on_['record_id']"},
    "outliers_flagged": {"yield_mg_l": {"iqr_1_5_count": 1, "policy": "retained_in_primary_checked_in_sensitivity"}}
  },
  "descriptive_statistics": {
    "control": {"n_valid": 29, "mean": 10.12, "sd": 1.45, "median": 10.05, "iqr": 1.92, "unit": "mg/L"},
    "treated": {"n_valid": 29, "mean": 12.84, "sd": 2.31, "median": 12.60, "iqr": 2.45, "unit": "mg/L"}
  },
  "inferential_statistics": {
    "assumptions": {
      "shapiro_p": {"control": 0.61, "treated": 0.012},
      "brown_forsythe_p": 0.038
    },
    "recommended_primary_method": "mann_whitney_u",
    "primary_result": {"statistic_U": 674.0, "p_value": 0.00018},
    "robustness_welch_t": {"statistic_t": 5.36, "df": 47.2, "p_value": 0.0000025},
    "sensitivity_no_outliers": {"significance_consistent_at_0_05": true, "variant_p": 0.00031}
  },
  "effect_sizes_and_cis": {
    "mean_diff_mg_l": {"value": 2.72, "ci95": [1.70, 3.74], "direction": "treated - control"},
    "hedges_g": {"value": 1.39, "ci95": [0.81, 1.96]},
    "cliffs_delta": {"value": 0.60, "ci95_bootstrap": [0.34, 0.81]},
    "ci_meaning": "95% confidence interval for the population parameter estimate (not individual observation range)"
  },
  "interpretation": "Treated samples exhibited a statistically significant higher yield than controls (Mann-Whitney U=674, p=0.00018; Cliff's delta=0.60, 95% CI [0.34, 0.81]; mean difference +2.72 mg/L, 95% CI [1.70, 3.74]). Conclusion remained consistent under Welch's t-test and after excluding the flagged outlier. Practical significance still depends on the target process yield threshold.",
  "reproducibility": {
    "seed": 42,
    "figures": ["/app/output/figures/group_comparison_yield_mg_l_by_group_name.png"],
    "rules_file": "/app/work/cleaned/assay_cleaning_rules.json"
  },
  "sources": [{"artifact": "/input/measurements.sqlite", "table": "assay_results"}],
  "uncertainty": [
    {"target": "yield_mg_l", "reason": "outlier_present", "details": "1 high outlier retained in primary; sensitivity analysis confirms direction and significance unchanged."}
  ],
  "change_records": [
    {"step": "profile_and_clean", "action": "Standardized 2 missing sentinels and removed 4 duplicate record_id rows."}
  ]
}
```
