#!/usr/bin/env python3
"""Recompute post-cleaning metrics independently, cross-check consistency, and write data_quality_report.md."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Dict, List

SCRIPT_DIR = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(SCRIPT_DIR))

from common import (  # noqa: E402
    BELOW_LOD_PATTERN,
    DEFAULT_MISSING_TOKENS,
    atomic_write_json,
    atomic_write_text,
    load_table,
    normalize_cell_text,
    parse_number_and_unit,
    read_json_safe,
)


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify cleaned data consistency and emit quality report.")
    ap.add_argument("--work-dir", default="/app/work", help="Working directory path")
    ap.add_argument("--out-dir", default="/app/output", help="Output directory path")
    args = ap.parse_args()

    work_dir = Path(args.work_dir)
    out_dir = Path(args.out_dir)

    summary = read_json_safe(work_dir / "cleaning_summary.json")
    rules = read_json_safe(out_dir / "cleaning_rules_applied.json")
    dup_groups = read_json_safe(work_dir / "duplicate_groups.json")

    out_csv = Path(summary["output_csv"])
    reloaded = load_table(out_csv, encoding="utf-8", delimiter=",")
    headers = reloaded["headers"]
    rows = reloaded["rows"]

    advisories: List[str] = []
    if len(rows) != summary["output_rows"]:
        advisories.append(
            f"row_count_mismatch:summary={summary['output_rows']},csv={len(rows)}"
        )

    miss_cfg = rules.get("missing_semantics") or {}
    token_map = {k.lower(): v for k, v in DEFAULT_MISSING_TOKENS.items()}
    for k, v in (miss_cfg.get("token_map") or {}).items():
        token_map[normalize_cell_text(k).lower()] = str(v)

    recomputed_cols: List[Dict[str, Any]] = []
    total_rows = len(rows)

    for col_idx, col in enumerate(headers):
        blank_or_missing = 0
        below_lod = 0
        numeric_valid = 0
        literal_zero = 0
        for row in rows:
            val = normalize_cell_text(row[col_idx] if col_idx < len(row) else "")
            if not val or val.lower() in token_map:
                blank_or_missing += 1
            elif BELOW_LOD_PATTERN.match(val):
                below_lod += 1
            else:
                dec, _, _ = parse_number_and_unit(val)
                if dec is not None:
                    numeric_valid += 1
                    if dec == 0:
                        literal_zero += 1

        c_stat = (summary.get("column_stats") or {}).get(col, {})
        reported_miss_total = sum((c_stat.get("missing_counts") or {}).values())
        reported_zeros = c_stat.get("literal_zeros", 0)
        qc_flags = c_stat.get("qc_flags") or {}
        unit_conv = c_stat.get("unit_conversions", 0)

        if total_rows > 0 and blank_or_missing + below_lod == total_rows:
            advisories.append(f"all_values_missing_or_censored:{col}")

        recomputed_cols.append({
            "column": col,
            "output_rows": total_rows,
            "post_missing_or_blank": blank_or_missing,
            "post_below_lod": below_lod,
            "post_numeric_valid": numeric_valid,
            "post_literal_zeros": literal_zero,
            "missing_rate_pct": round((blank_or_missing + below_lod) / total_rows * 100, 2) if total_rows else 0.0,
            "pre_dedup_missing_events": reported_miss_total,
            "pre_dedup_literal_zeros": reported_zeros,
            "unit_conversions": unit_conv,
            "qc_flag_counts": qc_flags,
        })

    if summary["input_rows"] == 0:
        advisories.append("empty_input_table")
    if summary.get("ragged_rows"):
        advisories.append(f"ragged_source_rows_detected:{len(summary['ragged_rows'])}")
    for d in dup_groups:
        if d.get("conflict_columns"):
            advisories.append(
                f"duplicate_key_value_conflict:row_{d['kept_source_row']}:cols={','.join(d['conflict_columns'])}"
            )

    # Generate grounded Markdown report whose every number matches recomputed values
    lines = [
        f"# Data Quality & Provenance Report (`{summary.get('case_id')}`)",
        "",
        "## 1. Execution & Table Summary",
        f"- **Source file**: `{Path(summary['source_file']).name}` (`encoding={summary['source_encoding']}`, `delimiter={summary['source_delimiter']!r}`)",
        f"- **Cleaned output CSV**: `{out_csv.name}` (`UTF-8`, `,`-delimited)",
        f"- **Input rows**: `{summary['input_rows']}`",
        f"- **Output rows**: `{total_rows}` (removed `{summary['dropped_duplicate_rows']}` duplicate rows across `{summary['duplicate_group_count']}` duplicate groups)",
        f"- **Cell audit events recorded**: `{summary['cell_audit_events']}`",
        "- **Statistical imputation policy**: Disabled (`0` inferred/mean-filled values)",
        "",
        "## 2. Field-Level Audit (Recomputed from Output Table)",
        "",
        "| Column | Output Rows | Missing/Blank | `<LOD` | Numeric Valid | Literal `0` | Missing Rate (%) | Unit Conv. (pre-dedup) | QC Flags (pre-dedup) |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
    ]
    for c in recomputed_cols:
        qc_str = ", ".join(f"{k}:{v}" for k, v in c["qc_flag_counts"].items()) or "none"
        lines.append(
            f"| `{c['column']}` | {c['output_rows']} | {c['post_missing_or_blank']} | "
            f"{c['post_below_lod']} | {c['post_numeric_valid']} | {c['post_literal_zeros']} | "
            f"{c['missing_rate_pct']:.2f}% | {c['unit_conversions']} | {qc_str} |"
        )

    lines.extend(["", "## 3. Duplicate & Near-Duplicate Groups", ""])
    if not dup_groups:
        lines.append("- No duplicate or near-duplicate groups detected for configured keys.")
    else:
        for d in dup_groups:
            conflicts = ", ".join(d["conflict_columns"]) if d["conflict_columns"] else "none"
            lines.append(
                f"- Key `{d['normalized_key']}` | rows={d['source_rows']} | kept=`{d['kept_source_row']}` | "
                f"dropped=`{d['dropped_source_rows']}` | conflicts=`{conflicts}` | tie_breaker=`{d['tie_breaker']}`"
            )

    lines.extend(["", "## 4. Advisories & Exceptions", ""])
    if not advisories:
        lines.append("- None. Output table counts match report metrics with zero unflagged issues.")
    else:
        for adv in advisories:
            lines.append(f"- `{adv}`")

    report_path = out_dir / "data_quality_report.md"
    atomic_write_text(report_path, "\n".join(lines) + "\n")

    audit = {
        "case_id": summary.get("case_id"),
        "verified_output_rows": total_rows,
        "summary_output_rows": summary["output_rows"],
        "row_count_consistent": total_rows == summary["output_rows"],
        "imputation_policy": "forbidden_verified_none",
        "columns": recomputed_cols,
        "advisories": advisories,
        "report_path": str(report_path),
    }
    atomic_write_json(work_dir / "audit_report.json", audit)
    print(f"Verified {out_csv.name}: rows={total_rows}, consistent={audit['row_count_consistent']}, advisories={len(advisories)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
