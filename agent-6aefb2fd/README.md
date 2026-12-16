# `sci-multistep-data-analysis` (`agent-6aefb2fd`)

A lightweight, auditable 5-script Skill for multistep scientific data analysis (data ingestion, reversible cleaning, assumption-checked statistics, publication-style visualization with automated visual QA, and report numeric back-fill verification) designed for Harbor DeepSeek Agents.

## Package Structure

```text
submission/
├── SKILL.md                                 # Core Agent workflow & contract instructions
├── SUBMISSION.md                            # Task motivation, design & verification summary
├── GITHUB_URL.txt                           # Public GitHub repository link
├── README.md                                # Usage, dependencies & troubleshooting
├── resources/
│   └── statistical_routing_matrix.json      # Assumption checks, test routing & effect size table
├── examples/
│   └── minimal_example.md                   # Labeled illustrative end-to-end walkthrough
└── scripts/
    ├── inspect_case.py                      # Step 1: Case contract, tabular & read-only SQLite profiler
    ├── clean_and_audit.py                   # Step 2: Reversible cleaning + SHA-256 & QC audit log
    ├── run_analysis.py                      # Step 3: Assumption-checked stats, effect sizes, CIs & SQL log
    ├── plot_and_check.py                    # Step 4: 300-DPI Matplotlib plots + bbox/pixel visual audit
    └── audit_output.py                      # Step 5: Non-blocking output_contract & numeric back-fill audit
```

## Environment & Dependencies

- Python 3.9+
- Standard library (`sqlite3`, `csv`, `json`, `hashlib`, `math`, `re`)
- Scientific Python preinstalled in Harbor: `numpy`, `pandas`, `scipy`, `matplotlib`
- Optional: `openpyxl` (only needed if `.xlsx` files are present)

No network access or external API keys are required.

## Quick Start (End-to-End CLI)

```bash
SKILL_DIR="/skills/weekly-skill"
mkdir -p /app/work /app/output/figures

# 1. Profile inputs, schemas, SQLite DBs & output_contract
python3 "$SKILL_DIR/scripts/inspect_case.py" \
  --case /input/case.json --task /input/task.md --input-dir /input \
  --out /app/work/case_brief.json

# 2. Clean & audit (conservative flag-only defaults unless --rules specifies drops/imputations)
python3 "$SKILL_DIR/scripts/clean_and_audit.py" \
  --input /input/raw_data.csv --rules /app/work/cleaning_rules.json \
  --out-data /app/work/cleaned_data.csv --out-audit /app/work/cleaning_audit.json

# 3. Run assumption-checked statistics (supports multi-task --spec JSON or SQLite --sql)
python3 "$SKILL_DIR/scripts/run_analysis.py" \
  --data /app/work/cleaned_data.csv --spec /app/work/analysis_spec.json \
  --out /app/work/analysis_results.json

# 4. Generate publication-style 300-DPI PNGs & automated visual QA
python3 "$SKILL_DIR/scripts/plot_and_check.py" \
  --data /app/work/cleaned_data.csv --spec /app/work/plot_spec.json \
  --out-dir /app/output/figures --out-audit /app/work/plot_audit.json

# 5. Non-blocking advisory audit on /app/output/result.json & report.md
python3 "$SKILL_DIR/scripts/audit_output.py" \
  --case-brief /app/work/case_brief.json --output-dir /app/output \
  --work-dir /app/work --out /app/work/output_audit.json
```

## Boundaries & Maintenance

- **Read-only raw preservation**: Raw input files and SQLite databases (`?mode=ro`) are never mutated; non-`SELECT`/`WITH` or multi-statement SQL queries are rejected.
- **No silent zero-fill or label wiping**: Sentinel missing tokens (`NA`, `-999`, blank) and censored values (`<LOD`, `ND`) are separated from true `0` values, while protected `--group-cols`/`--id-cols` preserve literal labels (`"None"`, `"NA"`, `"ND"`) across Steps 2–4 and mixed-unit columns are flagged rather than silently merged.
- **Strict JSON & advisory auditing**: All scripts emit strict RFC 8259 JSON (`allow_nan=False`), set `sys.dont_write_bytecode = True`, and `audit_output.py` always exits `0` so agents are never locked into unproductive retry loops.
- **Scope**: Focused on reproducible tabular/SQLite scientific analysis, not wet-lab experimental design or prior power calculation.
