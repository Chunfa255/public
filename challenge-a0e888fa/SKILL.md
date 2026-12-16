---
name: scientific-data-cleaning
description: >-
  Deterministic, auditable scientific data cleaning and quality reporting for published aggregate tables,
  experimental sheets, and workorder-driven tabular curation. Activate whenever cleaning CSV/TSV/XLSX/JSON
  research tables, diagnosing encoding/mojibake/storage faults, distinguishing semantic missing codes vs literal zero,
  performing reversible Decimal unit conversions, deduplicating near-duplicate sample keys, or auditing
  data quality report consistency without fabricating values or performing statistical imputation.
---

# Scientific Data Cleaning & Provenance (`scientific-data-cleaning`)

Clean scientific tables deterministically from data dictionaries, per-metric unit/QC rules, and cleaning workorders while preserving immutable source provenance, exact `Decimal` precision, and 100% numeric consistency between output tables and quality reports.

## Non-Negotiable Rules
1. **Preserve Originals**: Never modify files under `/input/` in place. Always snapshot and operate from `/app/work/snapshots/`.
2. **NO Statistical Imputation or Population Inference**: Never infer population statistics or impute missing/invalid/`<LOD`/`>ULOQ`/`ND`/`-999`/Excel-error cells via mean, median, mode, regression, or interpolation. Keep semantic missing categories and literal `0` distinct.
3. **Ground Every Rule in Actual Case Files**: Read `/input/case.json` (`output_contract`), `/input/task.md`, data dictionaries, unit/QC specs, and workorders before writing rules. Never assume unpromised hidden files (there is no `quality-gold.md`).
4. **Exact Decimal Precision & Table-Report Consistency**: Perform unit conversions with `Decimal` arithmetic (syncing paired `unit_column` cells) and always recompute report counts directly from the final cleaned CSV.
5. **Honest Reporting & Budget Discipline**: Save a valid cleaned deliverable early (well before step 45 of 64). Report unresolved units, ambiguous dates, encoding/permission faults, or duplicate value conflicts honestly in `exceptions`/`uncertainty` with zero placeholder tokens (`TODO`/`TBD`/`placeholder`).

## Skill Root & Directories
Resolve the skill directory before running helper scripts:
```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -d "$SKILL_DIR/scripts" ] || SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)"
mkdir -p /app/work /app/output
```
Keep intermediate artifacts under `/app/work` and write final deliverables under `/app/output`.

---

## 4-Step Workflow

### Step 1: Inspect Case Contract, Files & Snapshot Originals
```bash
python3 -B "$SKILL_DIR/scripts/inspect_inputs.py" \
  --input-dir /input --work-dir /app/work
```
*(Optional: `--case <path>`, `--task <path>`.)* Read `/app/work/case_profile.json`, `/input/task.md`, and any dictionary, QC rule, or workorder files (read full files directly if `truncated: true`):
- Confirm `case_id`, `output_root`, every required field/filename in `output_contract`, and exact workorder specs for target column names/order (`output_column_order`), rounding precision, and missing-value encoding.
- Review detected encodings (`utf-8-sig`, `gb18030`, `cp1252`, `utf-16`), mojibake markers, delimiters, preamble banners, possible units rows, multi-sheet Excel `sheet_names`, ragged source lines, exact duplicates, and any `unreadable_files`.
- Check `ambiguous_domain_tokens` (`Na` for Sodium, `None` for control group, `-999`) against the data dictionary before blanking any token.

### Step 2: Author Declarative `/app/work/rules.json`
Write `/app/work/rules.json` grounded in the case dictionary, unit/QC rules, and workorder. Core Happy Path keys (see [cleaning_rules_schema.json](./resources/cleaning_rules_schema.json) for all optional knobs such as `header_row`, `combine_header_rows`, `units_row`, `drop_footer_patterns`, `decimal_comma`, `target_timezone`, `emit_flag_columns`, `allowed_values`, `regex`, `distribution_method`, `distribution_threshold`, `on_conflict`, `timestamp_column`):
- **Core I/O & Renaming**: `case_id`, `primary_source` (snapshot path), `output_path` (exact workorder CSV path, default `/app/output/cleaned_table.csv`), `primary_keys`, and optional `column_renames`.
  - **Execution Order Rule**: `column_renames` runs **FIRST**. Every other rule block (`date_columns`, `missing_semantics`, `unit_conversions`, `qc_rules`, `primary_keys`, `duplicate_policy`, `output_column_order`) MUST reference **post-rename** column names (unmatched keys emit an explicit warning).
- **Missingness (`missing_semantics`)**: `token_map` / per-column `column_token_map` (`unmeasured` | `below_lod` | `above_uloq` | `not_applicable` | `missing_entry` | `invalid_token`), `exclude_columns` (protect `Na`, `None`, `ND` in domain columns), `preserve_zero_literal: true`.
- **Unit Conversions (`unit_conversions`)**: Per column set `target_unit`, `precision_digits`, and `source_unit` / `unit_column` / `factor` / `inline_unit_factors`.
  - **Unit Precedence**: `inline unit > unit_column > source_unit > units_row`. Always set `source_unit` when a column contains unitless or literal `0` cells so fallback resolution succeeds cleanly. Case-sensitive built-ins distinguish `M`/`mM`/`μM`/`nM` vs `m`/`mm`/`μm`/`nm`, `MPa` vs `mPa`, `MA` vs `mA`, `MV` vs `mV`, `mS` vs `ms`, plus affine `°C`/`K`/`°F`.
- **Format, QC & Deduplication**: `format_rules` (`date_columns`, `target_date_format`, `fix_mojibake`), `qc_rules` (`min`, `max`, `allow_zero`, default `action: "flag_only"`, plus a concise dictionary/workorder `reason` that flows into `data_quality_report.md`), and `duplicate_policy` (`key_columns`, `normalize`, `action`, `tie_breaker`).

### Step 3: Run Deterministic Cleaning (or Hybrid Python Step)
```bash
python3 -B "$SKILL_DIR/scripts/apply_cleaning.py" \
  --rules /app/work/rules.json \
  --work-dir /app/work \
  --out-dir /app/output
```
Produces primary CSV (`output_path`), `/app/output/cleaned_table_with_flags.csv`, `/app/output/cleaning_mapping_tables.json`, `/app/output/cleaning_rules_applied.json`, `/app/work/cell_audit.jsonl`, `/app/work/duplicate_groups.json`, and `/app/work/cleaning_summary.json`.

- **Multi-table workorders**: Give every table a **distinct `output_path`** in its `rules.json` (never share the default `cleaned_table.csv`). Either leave the primary table untagged and pass `--tag <t2>` for secondary tables, OR tag every table (`--tag <t1>`, `--tag <t2>`) and pass `--tag <t1> --extra-tag <t2>` to `emit_result.py`.
- **Hybrid / Non-DSL Escape Hatch**: If a workorder requires transforms outside `rules.json` (e.g., cross-table primary-key joins, splitting `"mean ± SD"` columns, categorical recoding, or cross-column logical QC), save a clean reproducible Python script (under `/app/output/` if requested by the workorder, else `/app/work/`) reading from `/app/work/snapshots/` (or post-processing Step 3's CSV) into `/app/output/<target>.csv`, then audit and emit directly with `--cleaned-csv` in Step 4.

### Step 4: Verify Consistency, Emit Report & Satisfy `output_contract`
```bash
python3 -B "$SKILL_DIR/scripts/verify_and_report.py" \
  --work-dir /app/work --out-dir /app/output
python3 -B "$SKILL_DIR/scripts/emit_result.py" \
  --work-dir /app/work --out-dir /app/output --case /input/case.json
```
- **Multi-table / Hybrid flags**:
  - All tables tagged: pass `--tag <t1>` to `verify_and_report.py` and `--tag <t1> --extra-tag <t2>` to `emit_result.py`.
  - Hybrid / custom-script CSV: pass `--cleaned-csv /app/output/<target>.csv` to both `verify_and_report.py` and `emit_result.py` (optional: `--report-out <path>`, `--strict` for tests).
- `verify_and_report.py` reads the final CSV verbatim (preserving blank rows and exact symbols in headers), recomputes all numeric + categorical metrics, and embeds input/output SHA-256 checksums, storage/encoding faults, applied rules/rationales, before/after deltas, and duplicate conflicts into `/app/output/data_quality_report.md` + `/app/work/audit_report.json` (never hand-edit verified counts).
- `emit_result.py` writes `/app/output/reproducibility_log.md` (with Python/package versions and input/output SHA-256 hashes), auto-maps `/input/case.json` `output_contract` path fields, emits `/app/output/result.json`, and writes `/app/work/contract_audit.json`.
- **Verify all `output_contract` fields directly against `/input/case.json`**: For custom non-path or unmapped fields, pass `--contract-map field=value` or `--extra-json /app/work/extra.json`. Both audits are **advisory** (exit 0); resolve any reported `errors` until `"passed": true`.

---

## Scope, Dependencies & Limitations
- **In Scope**: Deterministic tabular cleaning (encoding/mojibake repair, missingness semantics vs literal `0`, `Decimal` unit conversion, QC flagging, exact/near-duplicate resolution, and table-consistent quality reporting).
- **Out of Scope**: Statistical modeling/hypothesis testing, statistical imputation or population inference, publication chart typesetting, and database administration.
- **Dependencies & Known Limits**:
  - CSV/TSV/JSON require Python 3.10+ standard library only; `.xlsx`/`.xlsm` requires `openpyxl` (no pure-stdlib XML fallback); legacy binary `.xls` is unsupported.
  - Cross-dimension molar-mass conversions (e.g., `mg/L` ↔ `mmol/L`) depend on analyte molecular weight and require an explicit `factor` in `rules.json`.
  - `inspect_inputs.py` auto-detects preamble banners and units rows; multi-row headers require explicit `combine_header_rows` in `rules.json`.
- **Edge Cases & Honesty**: Empty/all-missing tables complete cleanly with `status: "partial"` and explicit `exceptions`; unreadable/permission-denied files are logged in `unreadable_files` without aborting inspection; ambiguous dates, unresolved units, incomplete composite primary keys, and duplicate value conflicts are preserved/flagged rather than guessed or silently merged.
