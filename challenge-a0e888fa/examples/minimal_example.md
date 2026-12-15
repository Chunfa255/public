# Minimal Usage Example (Synthetic Demonstration — Not Formal Test Data)

> **Note**: All tables, numbers, and paths below are **synthetic demonstration examples** showing the exact interface and outputs of this skill.

---

## 1. Synthetic Input Table Example (`/input/assay_summary.csv`, mixed encodings, NBSP, Unicode minus & inline units)

```text
Sample_ID,Collection_Date,Element,Conc,Batch,Note
" S-001 ",2025/03/01,Na,"12.5 mg L-1",B1,normal
"s-001",2025-03-01,Na,"12500 μg/L",B1,normal
"S-002",2025.03.02,K,"<0.05 mg/L",B1,below_lod
"S-003",2025-03-03,Ca,"0",B2,true_zero_measurement
"S-004",2025-03-04,Mg,"−999",B2,unicode_minus_sentinel
"S-005",2025-03-05,Fe,"1,850.0 µg/mL",B2,high_outlier_check
```

## 2. Example Invocation Sequence

### Step 1: Inspect & Snapshot
```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
python3 -B "$SKILL_DIR/scripts/inspect_inputs.py" --input-dir /input --work-dir /app/work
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
    "normalize_minus": true,
    "fix_mojibake": true,
    "strip_thousand_sep": true,
    "date_columns": ["Collection_Date"],
    "target_date_format": "%Y-%m-%d"
  },
  "missing_semantics": {
    "token_map": {
      "-999": "missing_entry"
    },
    "exclude_columns": ["Element"],
    "keep_raw_in_value": false,
    "standardized_blank_for_missing": "",
    "preserve_zero_literal": true
  },
  "unit_conversions": {
    "Conc": {
      "source_unit": "mg/L",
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
      "reason": "Flag concentrations above 1000 mg/L for review without deleting true high observations."
    }
  },
  "duplicate_policy": {
    "key_columns": ["Sample_ID", "Batch"],
    "normalize": ["strip", "lower", "collapse_spaces", "nfkc"],
    "action": "deduplicate",
    "tie_breaker": "keep_most_complete",
    "on_conflict": "apply_tie_breaker"
  }
}
```
*(Unit resolution precedence: `inline unit > unit_column > source_unit > units_row`. Setting `"source_unit": "mg/L"` provides the fallback unit for unitless cells such as `"0"`.)*

### Step 3–4: Run Cleaning, Verification & Result Emission
```bash
python3 -B "$SKILL_DIR/scripts/apply_cleaning.py" --rules /app/work/rules.json --work-dir /app/work --out-dir /app/output
python3 -B "$SKILL_DIR/scripts/verify_and_report.py" --work-dir /app/work --out-dir /app/output
python3 -B "$SKILL_DIR/scripts/emit_result.py" --work-dir /app/work --out-dir /app/output --case /input/case.json
```

## 3. Illustrative Synthetic Outputs

* `/app/output/cleaned_table.csv` (5 output rows from 6 input rows):
  * `Element="Na"` (Sodium) is preserved intact because `Element` is listed in `exclude_columns`.
  * `S-001` & `s-001` merge cleanly with zero conflict after converting `12.5 mg L-1` and `12500 μg/L` -> `12.500` (`mg/L`) and normalizing dates (`2025/03/01` -> `2025-03-01`).
  * `S-002` keeps `<0.050` with `below_lod` semantic flag (never replaced by `0`).
  * `S-003` uses fallback `source_unit="mg/L"` to preserve literal `0` as `0.000` (counted separately from missing rows).
  * `S-004` normalizes Unicode minus `−999` -> `-999` -> blank with `missing_entry` provenance (never mean-imputed).
  * `S-005` converts `1,850.0 µg/mL` -> `1850.000` (`mg/L`) and records `qc_above_max(1000)` in `_qc_flags`.
* `/app/output/data_quality_report.md`: Row reconciliation (`6 - 0 - 1 = 5`) and field-level counts recomputed directly from `/app/output/cleaned_table.csv`.
* `/app/output/result.json`: Satisfies `/input/case.json` `output_contract` alongside `case_id`, `status`, snapshot SHA-256 hashes, counts, compliance checks, `contract_audit`, exceptions, and honest uncertainty notes.
