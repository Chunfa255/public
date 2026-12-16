# Minimal Illustrative Example (`sci-multistep-data-analysis`)

> **Disclaimer**: All data, commands, and outputs below are **synthetic illustrative examples** intended solely to demonstrate interfaces and workflow structure. They are NOT official benchmark cases or prepared answers.

---

## 1. Illustrative Input Table (Embedded CSV)

Suppose `/input/catalyst_trials.csv` contains 11 raw rows (10 unique samples + 1 near-duplicate ID `"s-02 "` vs `"S-02"`) with a sentinel missing value (`-999`), a censored below-LOD value (`<0.05`), a true zero (`0`), and a high-value outlier:

```csv
sample_id,group,yield_mg_L,temp_C
S-01,Control,12.4,25
S-02,Control,11.8,25
s-02 ,Control,11.8,25
S-03,Control,-999,25
S-04,Control,0,25
S-05,Control,13.1,25
S-06,CatalystA,24.6,25
S-07,CatalystA,<0.05,25
S-08,CatalystA,26.1,25
S-09,CatalystA,25.4,25
S-10,CatalystA,88.0,25
```

---

## 2. Declarative Cleaning & Analysis Configs

`/app/work/cleaning_rules.json`:
```json
{
  "dedup_keys": ["sample_id"],
  "dedup_normalize_text": true,
  "dedup_keep": "first",
  "missing_strategy": "flag_only",
  "unit_conversions": [
    {"column": "yield_mg_L", "from_unit": "mg/L", "to_unit": "ug/mL", "factor": 1.0, "new_column": "yield_ug_mL"}
  ],
  "outlier_rules": {"method": "iqr", "k": 1.5, "action": "flag"}
}
```

`/app/work/analysis_spec.json`:
```json
{
  "units": {"yield_mg_L": "mg/L"},
  "tasks": [
    {"name": "desc_yield", "mode": "describe", "columns": ["yield_mg_L"]},
    {"name": "group_yield", "mode": "group", "target": "yield_mg_L", "group": "group"}
  ]
}
```

---

## 3. CLI Invocation

```bash
python3 "$SKILL_DIR/scripts/inspect_case.py" --case /input/case.json --task /input/task.md --input-dir /input --out /app/work/case_brief.json
python3 "$SKILL_DIR/scripts/clean_and_audit.py" --input /input/catalyst_trials.csv --rules /app/work/cleaning_rules.json --out-data /app/work/cleaned_data.csv --out-audit /app/work/cleaning_audit.json
python3 "$SKILL_DIR/scripts/run_analysis.py" --data /app/work/cleaned_data.csv --spec /app/work/analysis_spec.json --out /app/work/analysis_results.json
python3 "$SKILL_DIR/scripts/plot_and_check.py" --data /app/work/cleaned_data.csv --kind group --x group --y yield_mg_L --ylabel "Yield (mg/L)" --out /app/output/figures/fig1_yield.png --out-audit /app/work/plot_audit.json
python3 "$SKILL_DIR/scripts/audit_output.py" --case-brief /app/work/case_brief.json --output-dir /app/output --work-dir /app/work --out /app/work/output_audit.json
```

---

## 4. Illustrative Outputs (Annotated)

### Cleaning Audit Excerpt (`/app/work/cleaning_audit.json`)
```json
{
  "status": "ok",
  "raw_shape": [11, 4],
  "cleaned_shape": [10, 8],
  "rows_removed_total": 1,
  "missing_summary": {
    "yield_mg_L": {
      "sentinel_converted_to_na": {"-999": 1},
      "n_censored_below_lod": 1,
      "censored_tokens": {"<0.05": 1},
      "n_true_zero": 1
    }
  },
  "duplicate_summary": {
    "keys_used": ["sample_id"],
    "n_duplicate_rows_detected": 1,
    "action": "dropped_first_kept"
  },
  "outlier_summary": {
    "yield_mg_L": {"method": "iqr", "k": 1.5, "n_outliers": 1, "action": "flag", "sample_values": [88.0]}
  }
}
```

### Statistical Analysis Excerpt (`/app/work/analysis_results.json`)
```json
{
  "status": "ok",
  "analyses": {
    "group_yield": {
      "comparison_direction": "CatalystA - Control",
      "routing_reason": "Normality rejected or small/zero-variance sample detected; non-parametric Mann-Whitney U selected as primary with Welch's t reported as sensitivity.",
      "primary_test": {"method": "mann_whitney_u", "statistic": 16.0, "p_value": 0.028571},
      "effect_sizes": {"hedges_g": 1.220585, "cliffs_delta": 1.0}
    }
  },
  "facts": {
    "group.yield_mg_L_by_group.p_value": {"value": 0.028571, "unit": "p"},
    "group.yield_mg_L_by_group.hedges_g": {"value": 1.220585, "unit": "SD"},
    "group.yield_mg_L_by_group.cliffs_delta": {"value": 1.0, "unit": "delta"}
  }
}
```

### Advisory Output Audit Excerpt (`/app/work/output_audit.json`)
```text
[audit_output] files=3 advisories(high=0, med=0) backfill=8/8 -> /app/work/output_audit.json
```
