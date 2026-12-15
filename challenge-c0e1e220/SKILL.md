---
name: sci-stat-analysis-interpreter
description: >
  Reproducible scientific statistical analysis and evidence-grounded result interpretation Skill.
  Use when profiling and cleaning dirty tabular or SQLite research datasets (missing sentinels,
  outliers, exact vs ID duplicates, mixed types/units), selecting assumption-checked statistical
  tests (descriptives, parametric/nonparametric inference, multiplicity correction, regression,
  contingency tables), computing matched effect sizes with 95% confidence intervals, running
  sensitivity analyses, generating publication-grade PNG diagnostics, and delivering plain-language
  scientific conclusions with explicit uncertainty and provenance.
---

# Scientific Statistical Analysis & Result Interpretation (`sci-stat-analysis-interpreter`)

Deliver verifiable, reproducible statistical analyses and honest scientific interpretations from real tabular and SQLite datasets under strict budget discipline (`64` requests / `900s`).

## Core Principles
1. **数据字典优先 (Schema & Units First)**: Inspect `/input/case.json`, `/input/task.md`, data dictionaries, and SQLite `PRAGMA` / `typeof(col)` before computing any number. Never assume units or coerce dirty strings/missing sentinels to `0`.
2. **非破坏留痕清洗 (Auditable Non-Destructive Cleaning)**: Preserve raw snapshots and cleaning rules; flag missing sentinels, exact vs. ID duplicates, and IQR/MAD outliers explicitly, and run **sensitivity analyses** (with vs. without outliers/duplicates) instead of silent deletion.
3. **假设驱动选法 (Assumption-Checked Inference)**: Check sample size, zero variance, normality (Shapiro-Wilk + shape diagnostics for $n > 300$), and Brown-Forsythe variance homogeneity before picking tests; cross-check parametric vs. nonparametric methods and adjust multiple comparisons (Holm-Bonferroni / BH-FDR).
4. **效应量与区间绑定 (Effect Size + 95% CI)**: Never report bare $p$-values. Always pair $p$-values with design-matched effect sizes (Hedges' $g$, Cliff's $\delta$/rank-biserial $r$, $\omega^2$/$\epsilon^2$, $r$/$\rho$, Cramér's $V$, OR) and 95% CIs (clarifying that a CI quantifies precision of the population estimate, **not** individual observation range).
5. **诚实解读 (Honest Interpretation)**: Distinguish statistical significance from practical/scientific importance; disclose small-$n$, zero-variance, unit ambiguity, DB errors, and scope limits in `uncertainty` rather than fabricating results.

## Skill Root & Path Resolution
```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -d "$SKILL_DIR/scripts" ] || SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)"
mkdir -p /app/work/cleaned /app/output/figures
```
Keep intermediate artifacts in `/app/work` and final deliverables (including `/app/output/result.json`, reproducible tables/code/logs, and PNG figures) in `/app/output`.

## 5-Step Workflow

*(Steps 1–3 and 5 form the core reproducible backbone; Step 4 figures may be omitted if unrequested, and custom logged Python transforms/models may supplement `run_stats.py` when `/input/task.md` asks for specialized models.)*

### Step 1: Inspect Case, Data Dictionary & SQLite Schema
```bash
python3 "$SKILL_DIR/scripts/inspect_case.py" \
  --case /input/case.json --task /input/task.md --input-dir /input \
  --out /app/work/case_brief.json
```
Read `/app/work/case_brief.json` and `/input/task.md` to confirm `case_id`, all required `output_contract` fields, input files/SQLite tables, `typeof()` storage-type issues, metadata tables, and package versions.
- If a required file or SQLite DB is corrupt/unreadable, emit an honest `/app/output/result.json` with `status: "failed"` or `"partial"` and log the exact error in `uncertainty`.

### Step 2: Profile & Non-Destructively Clean Data
Run on each target CSV/TSV/JSON/Excel file or SQLite table (`--table <name>` or `--sql "<query>"`):
```bash
python3 "$SKILL_DIR/scripts/profile_and_clean.py" \
  --input "<DATA_OR_SQLITE_PATH>" [--table "<TABLE>"] [--id-cols "<ID_COL>"] [--group-cols "<GRP_COL>"] \
  --dedup auto --out-dir /app/work/cleaned --prefix primary
```
Review `/app/work/cleaned/primary_profile.json`:
- Verify missing sentinel counts, datetime vs. numeric types, mixed units, non-numeric tokens, zero-variance/small-$n$ flags, exact vs. ID duplicates (including conflicting ID keys), and IQR/MAD outlier rows.
- Three saved views are emitted: `primary_clean.csv` (primary), `primary_no_outliers.csv` (outlier sensitivity), and `primary_dedup_exact.csv` (exact-duplicate sensitivity). Low-cardinality FK columns (e.g., `species_id`) are not auto-deduped as record IDs.
- **Protected ID/group labels**: Columns in `--group-cols` / `--id-cols` (or `--preserve-tokens-cols`) bypass unit/numeric coercion and preserve literal labels such as `"None"`, `"NA"`, `"ND"`, `"1A"`, `"1B"` by default so control groups are never silently dropped (pass `--blank-group-missing-tokens` only if those tokens genuinely denote missing).
- **Mixed-unit columns**: When mixed units are detected (e.g., `mg` vs `ug`), `profile_and_clean.py` prints `MIXED_UNITS_DETECTED`, preserves per-row units in `<col>__unit` (and original strings in `primary_raw_snapshot.csv`), and skips outlier flagging on that column. Harmonize units explicitly from `<col>__unit` or `primary_raw_snapshot.csv` via a logged Python transform before Step 3, or exclude the column from inference and disclose the ambiguity in `uncertainty`.

### Step 3: Run Deterministic Statistical Engine
Create a concise declarative `/app/work/analysis_spec.json` matching the research questions in `/input/task.md` (include `"units": {"col": "unit"}` and `"analyses": [...]`), or pass `--auto` for exploratory profiling:
- `{"name": "d1", "type": "describe", "columns": [...], "group": "grp"}`
- `{"name": "g1", "type": "compare_groups", "target": "y", "group": "grp"}`
- `{"name": "p1", "type": "paired_compare", "col_a": "post", "col_b": "pre"}` (or long format: `"target": "y", "group": "time", "id_col": "subj_id", "level_a": "post", "level_b": "pre"`)
- `{"name": "c1", "type": "correlate", "pairs": [["x1", "y1"], ["x2", "y2"]]}`
- `{"name": "r1", "type": "regress", "target": "y", "predictors": ["x1", "x2"]}`
- `{"name": "t1", "type": "contingency", "col_a": "arm", "col_b": "outcome"}`
- `{"name": "o1", "type": "one_sample", "target": "y", "mu0": 0.0}`
```bash
python3 "$SKILL_DIR/scripts/run_stats.py" \
  --data /app/work/cleaned/primary_clean.csv \
  --spec /app/work/analysis_spec.json \
  --sensitivity-data no_outliers=/app/work/cleaned/primary_no_outliers.csv \
  --sensitivity-data dedup_exact=/app/work/cleaned/primary_dedup_exact.csv \
  --seed 42 \
  --out-json /app/work/stats_results.json \
  --out-md /app/work/stats_summary.md
```
Consult `$SKILL_DIR/resources/method_decision_matrix.json` when interpreting assumptions, multiplicity adjustments (`p_dunn_holm`, `p_games_howell`, `p_tukey_hsd`, `p_mw_holm`, `p_bh_fdr`), parametric vs. nonparametric agreement, and sensitivity effect-size/direction stability.

### Step 4: Generate Publication-Grade Diagnostic & Result Figures
```bash
python3 "$SKILL_DIR/scripts/make_figures.py" \
  --data /app/work/cleaned/primary_clean.csv \
  --stats /app/work/stats_results.json \
  --out-dir /app/output/figures \
  --audit-out /app/work/figure_audit.json --seed 42
```
Check `/app/work/figure_audit.json` for any blank/overlap warnings; keep only relevant, clean 300 DPI figures in `/app/output/figures/`.

### Step 5: Assemble Deliverables & Advisory Audit
Write a valid `/app/output/result.json` early (and always before request 45 so the 64-request budget never leaves empty outputs), then refine. Copy reproducibility artifacts (e.g., `/app/output/analysis_report.md`, cleaning rules, `stats_results.json`) into `/app/output/` as requested by `/input/task.md`. Ensure `/app/output/result.json` contains:
1. Exact `case_id` and **every** root field declared in `output_contract`.
2. Provenance & honesty envelope:
   - `status`: `"completed"` | `"partial"` | `"unanswerable"` | `"failed"`
   - `sources`: file paths, SQLite table/query, SHA256 hashes, data dictionary citations
   - `uncertainty`: missing/mixed units, small-$n$/zero-variance warnings, collinearity/leverage/assumption violations, sensitivity discrepancies, human confirmation items
   - `change_records`: cleaning rules, sentinel standardization, dedup/outlier handling, unit conversions
   - `reproducibility`: Python/package versions, `seed: 42`, commands/script versions
3. Run the non-blocking advisory auditor (optionally passing `--report /app/output/analysis_report.md`) and fix any reported `errors` (and relevant `warnings`):
```bash
python3 "$SKILL_DIR/scripts/audit_output.py" \
  --result /app/output/result.json \
  --case /input/case.json \
  --stats /app/work/stats_results.json \
  --out /app/work/audit_report.json
```

## Boundaries & Honesty Guardrails
- **Out of scope**: Do not fabricate experiment designs, a priori sample-size power plans, or manuscript prose outside the requested statistical interpretation.
- **No overclaiming**: Never write "$p < 0.05$ proves efficacy/causation" or "$p \ge 0.05$ proves no difference". Distinguish statistical significance from practical importance, avoid causal claims from observational data, and always pair statistic, `df`, exact `p` (`p_adj` + family size `m`), effect size, 95% CI (for population parameter precision, not individual observation range), and physical units.
- **Graceful failure**: For $n < 3$, zero variance, sparse contingency cells, missing/mixed unit definitions, or failed DB queries, state the exact statistical limit and required human confirmation.
