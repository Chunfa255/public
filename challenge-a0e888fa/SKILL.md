---
name: scientific-data-cleaning
description: >-
  Deterministic, auditable scientific data cleaning and quality reporting for published aggregate tables,
  experimental sheets, and workorder-driven tabular curation. Activate whenever cleaning CSV/TSV/XLSX/JSON
  research tables, diagnosing encoding/storage faults, distinguishing semantic missing codes vs literal zero,
  performing reversible Decimal unit conversions, deduplicating near-duplicate sample keys, or auditing
  data quality report consistency without fabricating values or performing statistical imputation.
---

# Scientific Data Cleaning & Provenance Skill

Clean scientific tables deterministically from data dictionaries, unit/QC rules, and cleaning workorders while preserving full source provenance and numerical consistency between tables and reports.

## Iron Rules (Never Violate)

1. **Preserve Originals**: Never modify files under `/input/` in place. Always inspect and operate from `/app/work/snapshots/`.
2. **NO Statistical Imputation**: Never infer population statistics or impute missing/invalid/`<LOD`/`-999` values via column mean, median, mode, or regression. Preserve semantic status and literal zeros (`0`) distinctly.
3. **Read Actual Case Files**: Check `/input/case.json`, `/input/task.md`, dictionary files, unit/QC specs, and workorders first. Do not assume hidden file names (e.g., there is no `quality-gold.md` file).
4. **Keep Decimal Precision & Report Consistency**: Use `Decimal` unit conversions and always regenerate quality report metrics directly from the final output CSV.

---

## Standard 4-Step Execution Workflow

Assume skill scripts live at `<SKILL_DIR>/scripts/` (under `/skills/weekly-skill/scripts/` in Harbor evaluation).

### Step 1: Inspect Inputs & Snapshot Originals
```bash
python3 <SKILL_DIR>/scripts/inspect_inputs.py --input-dir /input --work-dir /app/work
```
* Copies all `/input/` files read-only into `/app/work/snapshots/` with SHA-256 hashes.
* Detects BOM, source encodings (`utf-8-sig`, `gb18030`, `utf-16`, `latin1`), delimiters, ragged rows, invisible chars (`\u00a0`, `\u200b`), missing-token candidates, and inline units.
* Read `/app/work/case_profile.json` plus any dictionary, QC rule, and workorder files under `/input/`.

### Step 2: Author Declarative `/app/work/rules.json`
Write a clean `/app/work/rules.json` matching [cleaning_rules_schema.json](./resources/cleaning_rules_schema.json) grounded strictly in the case's dictionary, unit/QC rules, and workorder:
* `case_id`: from `/input/case.json`.
* `primary_source`: path to target table snapshot (or original `/input/...`).
* `output_path`: exact cleaned CSV path requested by the workorder (default `/app/output/cleaned_table.csv`).
* `missing_semantics.token_map`: classify raw missing markers (`ND`, `<LOD`, `-999`, `NA`, blank) into `unmeasured` / `below_lod` / `not_applicable` / `missing_entry`; set `preserve_zero_literal: true`.
* `unit_conversions`: specify `target_unit` plus explicit `factor`/`offset` or `inline_unit_factors` (or `unit_column`) and `precision_digits`.
* `qc_rules`: per-column physical bounds (`min`, `max`, `allow_zero`, default `action: "flag_only"` unless workorder explicitly mandates cap/nullify).
* `duplicate_policy`: `key_columns`, normalization (`["strip", "lower", "collapse_spaces", "nfkc"]`), and `tie_breaker`.

### Step 3: Run Deterministic Cleaning
```bash
python3 <SKILL_DIR>/scripts/apply_cleaning.py \
  --rules /app/work/rules.json \
  --work-dir /app/work \
  --out-dir /app/output
```
Produces:
* Cleaned primary CSV (`output_path`), plus `/app/output/cleaned_table_with_flags.csv` (provenance `_source_row` & `_qc_flags`).
* `/app/output/cleaning_mapping_tables.json` and `/app/output/cleaning_rules_applied.json`.
* `/app/work/cell_audit.jsonl` and `/app/work/duplicate_groups.json`.

### Step 4: Verify Consistency, Emit Report & Output Contract
```bash
python3 <SKILL_DIR>/scripts/verify_and_report.py --work-dir /app/work --out-dir /app/output
python3 <SKILL_DIR>/scripts/emit_result.py --work-dir /app/work --out-dir /app/output
```
* Recomputes every post-cleaning table metric independently to guarantee `/app/output/data_quality_report.md` matches the output CSV row-for-row.
* Check `audit_report.json` advisories (`advisories` are non-blocking diagnostics). If the workorder or `/input/case.json` specifies extra root keys in `output_contract`, ensure `/app/output/result.json` satisfies all of them with verified paths and honest `status` (`success` vs `partial`).

---

## Edge Cases & Exception Handling

* **Empty Table or All-Missing Column**: Scripts complete safely, emit headers/zero-row metrics, and log `empty_input_table` or `all_values_missing_or_censored:<col>` in `exceptions`.
* **Ragged Rows / Corrupted Encoding**: `inspect_inputs.py` flags exact 1-based source line numbers in `ragged_rows` and replacement chars (`\ufffd`); never drop rows silently.
* **Unresolved Units or Duplicate Key Conflicts**: Leave raw value uncorrupted, tag `unit_conversion_unresolved:*` or record `conflict_columns` in `duplicate_groups.json` and `exceptions` for review.
