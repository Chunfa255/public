# Minimal Usage Example (Synthetic Demonstration — Not Formal Test Data)

> **Note**: All tables, numbers, and paths below are **synthetic demonstration examples** showing the exact interface and outputs of this skill.

---

## 1. Synthetic Input Table Example (`/input/assay_summary.csv`, GBK/UTF-8 mixed with NBSP & inline units)

```text
Sample_ID,Collection_Date,Conc,Batch,Note
" S-001 ",2025/03/01,"12.5 mg/L",B1,normal
"s-001",2025-03-01,"12500 ug/L",B1,duplicate_spacing_case
"S-002",2025.03.02,"<0.05 mg/L",B1,below_lod
"S-003",2025-03-03,"0",B2,true_zero_measurement
"S-004",2025-03-04,"-999",B2,missing_sentinel
"S-005",2025-03-05,"1,850.0 ug/mL",B2,high_outlier_check
```

## 2. Example Invocation Sequence

### Step 1: Inspect & Snapshot
```bash
python3 scripts/inspect_inputs.py --input-dir /input --work-dir /app/work
```

### Step 2: Synthetic `/app/work/rules.json`
```json
{
  "case_id": "SYN-CLEAN-01",
  "primary_source": "/app/work/snapshots/assay_summary.csv",
  "output_path": "/app/output/cleaned_table.csv",
  "primary_keys": ["Sample_ID", "Batch"],
  "format_rules": {
    "normalize_unicode_nfkc": true,
    "strip_invisible_chars": true,
    "strip_thousand_sep": true,
    "date_columns": ["Collection_Date"],
    "target_date_format": "%Y-%m-%d"
  },
  "missing_semantics": {
    "token_map": {
      "-999": "missing_entry"
    },
    "keep_raw_in_value": false,
    "standardized_blank_for_missing": "",
    "preserve_zero_literal": true
  },
  "unit_conversions": {
    "Conc": {
      "target_unit": "mg/L",
      "extract_inline_unit": true,
      "precision_digits": 3
    }
  },
  "qc_rules": {
    "Conc": {
      "min": 0,
      "max": 1000,
      "allow_zero": true,
      "action": "flag_only",
      "reason": "Flag concentrations above physical expected range 1000 mg/L for review without deleting true high observations."
    }
  },
  "duplicate_policy": {
    "key_columns": ["Sample_ID", "Batch"],
    "normalize": ["strip", "lower", "collapse_spaces", "nfkc"],
    "action": "deduplicate",
    "tie_breaker": "keep_most_complete"
  }
}
```

### Step 3–4: Run Cleaning, Verification & Result Emission
```bash
python3 scripts/apply_cleaning.py --rules /app/work/rules.json --work-dir /app/work --out-dir /app/output
python3 scripts/verify_and_report.py --work-dir /app/work --out-dir /app/output
python3 scripts/emit_result.py --work-dir /app/work --out-dir /app/output
```

## 3. Illustrative Synthetic Outputs

* `/app/output/cleaned_table.csv`:
  * `S-001` & `s-001` merge after converting `12500 ug/L` -> `12.500` (`mg/L`) cleanly with zero conflict.
  * `S-002` keeps `<0.050` with `below_lod` semantic flag (never replaced by `0`).
  * `S-003` preserves literal `0` as `0.000` (counted separately from missing rows).
  * `S-004` converts `-999` to blank with `missing_entry` provenance (never mean-imputed).
  * `S-005` converts `1,850.0 ug/mL` -> `1850.000` (`mg/L`) and records `qc_above_max(1000)` in `_qc_flags`.
* `/app/output/data_quality_report.md`: Field-level counts recomputed directly from `/app/output/cleaned_table.csv`.
* `/app/output/result.json`: Lists `case_id`, `status`, snapshot hashes, output paths, counts, compliance flags, and advisories.
