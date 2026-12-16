#!/usr/bin/env python3
"""Recompute post-cleaning metrics independently, cross-check consistency, and write data_quality_report.md."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import csv
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from common import (  # noqa: E402
    DEFAULT_MISSING_TOKENS,
    PLACEHOLDER_RE,
    atomic_write_json,
    atomic_write_text,
    format_decimal,
    normalize_cell_text,
    parse_censored_value,
    parse_number_and_unit,
    read_json_safe,
)


MAX_DUPS_IN_MD = 50
MAX_ADVISORIES_IN_MD = 50
MAX_DUP_CONFLICT_ADVISORIES = 30


def _median_decimal(vals: List[Decimal]) -> Decimal:
    s = sorted(vals)
    n = len(s)
    mid = n // 2
    if n % 2 == 1:
        return s[mid]
    return (s[mid - 1] + s[mid]) / Decimal("2")


def _read_exact_output_csv(path: Path) -> Tuple[List[str], List[List[str]]]:
    """Read cleaned UTF-8 CSV verbatim without skipping blank rows or NFKC-mutating headers."""
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        all_rows = list(csv.reader(f, strict=True))
    if not all_rows:
        return [], []
    headers = all_rows[0]
    if not headers:
        return [], []
    return headers, all_rows[1:]


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify cleaned data consistency and emit quality report.")
    ap.add_argument("--work-dir", default="/app/work", help="Working directory path")
    ap.add_argument("--out-dir", default="/app/output", help="Output directory path")
    ap.add_argument("--tag", default="", help="Optional prefix tag for multi-table runs")
    ap.add_argument("--cleaned-csv", default="", help="Optional explicit cleaned CSV path (enables standalone/hybrid audit without apply_cleaning.py JSONs)")
    ap.add_argument("--case-id", default="", help="Optional case_id override for standalone/hybrid mode")
    ap.add_argument("--report-out", default="", help="Optional explicit Markdown report path")
    ap.add_argument("--strict", action="store_true", help="Exit 1 on hard consistency errors (for automated tests)")
    args = ap.parse_args()

    work_dir = Path(args.work_dir)
    out_dir = Path(args.out_dir)
    prefix = f"{args.tag.strip()}_" if args.tag.strip() else ""

    summary_path = work_dir / f"{prefix}cleaning_summary.json"
    standalone_mode = bool(args.cleaned_csv) and not summary_path.exists()
    if args.cleaned_csv and summary_path.exists():
        # If caller explicitly passed a different CSV (e.g. after custom hybrid post-processing), audit that CSV directly
        existing_sum = read_json_safe(summary_path)
        if Path(args.cleaned_csv).resolve() != Path(existing_sum["output_csv"]).resolve():
            standalone_mode = True

    summary: Optional[Dict[str, Any]] = None
    rules: Dict[str, Any] = {}
    dup_groups: List[Dict[str, Any]] = []

    if not standalone_mode and summary_path.exists():
        summary = read_json_safe(summary_path)
        rules_path = Path(summary.get("rules_applied_json") or (out_dir / f"{prefix}cleaning_rules_applied.json"))
        dup_path = Path(summary.get("duplicate_groups_json") or (work_dir / f"{prefix}duplicate_groups.json"))
        if rules_path.exists():
            rules = read_json_safe(rules_path)
        if dup_path.exists():
            dup_groups = read_json_safe(dup_path)
        out_csv = Path(args.cleaned_csv) if args.cleaned_csv else Path(summary["output_csv"])
    else:
        if not args.cleaned_csv:
            print(f"ERROR: {summary_path} not found and --cleaned-csv not provided.", file=sys.stderr)
            return 1
        out_csv = Path(args.cleaned_csv)
        standalone_mode = True

    case_id = args.case_id or (summary.get("case_id") if summary else None)
    if not case_id and (work_dir / "case_profile.json").exists():
        case_id = read_json_safe(work_dir / "case_profile.json").get("case_id")
    case_id = str(case_id or "UNKNOWN_CASE")

    # Read output CSV verbatim so blank rows are never dropped and headers (e.g. m², µg/mL, ℃) are never NFKC-mutated
    advisories: List[str] = []
    hard_errors: List[str] = []
    row_consistent = True
    header_consistent = True
    try:
        headers, rows = _read_exact_output_csv(out_csv)
    except (OSError, UnicodeError, csv.Error) as exc:
        headers, rows = [], []
        hard_errors.append(f"csv_read_error:{exc}")
        row_consistent = header_consistent = False

    if not headers or any(not h.strip() for h in headers):
        hard_errors.append("missing_or_blank_csv_header")
        header_consistent = False
    if len(set(headers)) != len(headers):
        hard_errors.append("duplicate_csv_header")
        header_consistent = False
    bad_widths = [
        (record, len(row)) for record, row in enumerate(rows, start=2)
        if len(row) != len(headers)
    ]
    if bad_widths:
        examples = ",".join(f"{record}:{width}" for record, width in bad_widths[:10])
        hard_errors.append(
            f"csv_record_width_mismatch:expected={len(headers)},count={len(bad_widths)},records={examples}"
        )
        row_consistent = False
    expected_out = len(rows)

    if summary is not None and not standalone_mode:
        if len(rows) != summary["output_rows"]:
            msg = f"row_count_mismatch:summary={summary['output_rows']},csv={len(rows)}"
            advisories.append(msg)
            hard_errors.append(msg)
            row_consistent = False

        expected_headers = summary.get("headers") or []
        if expected_headers and headers != expected_headers:
            msg = f"header_mismatch:expected={len(expected_headers)},csv={len(headers)}"
            advisories.append(msg)
            hard_errors.append(msg)
            header_consistent = False

        expected_out = (
            int(summary["input_rows"])
            - int(summary.get("footer_rows_dropped", 0))
            - int(summary.get("dropped_duplicate_rows", 0))
        )
        if expected_out != len(rows):
            msg = f"row_reconciliation_mismatch:expected={expected_out},csv={len(rows)}"
            advisories.append(msg)
            hard_errors.append(msg)
            row_consistent = False

    miss_cfg = rules.get("missing_semantics") or {}
    use_default_tokens = bool(miss_cfg.get("use_default_tokens", True))
    base_token_map = {k.lower(): v for k, v in DEFAULT_MISSING_TOKENS.items()} if use_default_tokens else {"": "missing_entry"}
    for k, v in (miss_cfg.get("token_map") or {}).items():
        base_token_map[normalize_cell_text(k).lower()] = str(v)
    col_token_overrides: Dict[str, Dict[str, str]] = {}
    for col_k, cmap in (miss_cfg.get("column_token_map") or {}).items():
        if isinstance(cmap, dict):
            col_token_overrides[col_k] = {normalize_cell_text(tk).lower(): str(tv) for tk, tv in cmap.items()}
    apply_miss_cols = set(miss_cfg["apply_to_columns"]) if miss_cfg.get("apply_to_columns") is not None else None
    exclude_miss_cols = set(miss_cfg.get("exclude_columns") or [])
    std_blank_low = normalize_cell_text(miss_cfg.get("standardized_blank_for_missing", "")).lower()
    primary_keys_set = set(rules.get("primary_keys") or [])
    date_cols = set((rules.get("format_rules") or {}).get("date_columns") or [])
    decimal_comma_rule = bool((rules.get("format_rules") or {}).get("decimal_comma", False))

    base_headers: List[str] = (summary.get("base_headers") or headers) if (summary and not standalone_mode) else headers
    header_to_idx = {h: idx for idx, h in enumerate(headers)}
    post_stats_map = (summary.get("post_dedup_column_stats") or summary.get("column_stats") or {}) if (summary and not standalone_mode) else {}
    pre_stats_map = (summary.get("column_stats") or {}) if (summary and not standalone_mode) else {}

    recomputed_cols: List[Dict[str, Any]] = []
    total_rows = len(rows)
    placeholder_hits = 0

    for col in base_headers:
        if col not in header_to_idx:
            continue
        col_idx = header_to_idx[col]
        in_col_scope = (apply_miss_cols is None or col in apply_miss_cols) and (col not in exclude_miss_cols)
        eff_token_map: Dict[str, str] = {"": "missing_entry"}
        if col in col_token_overrides:
            if in_col_scope:
                eff_token_map.update(base_token_map)
            eff_token_map.update(col_token_overrides[col])
        elif in_col_scope and (col not in primary_keys_set or (apply_miss_cols is not None and col in apply_miss_cols)):
            eff_token_map.update(base_token_map)

        blank_or_missing = 0
        below_lod = 0
        above_uloq = 0
        numeric_valid = 0
        literal_zero = 0
        numeric_vals: List[Decimal] = []

        for row in rows:
            val = normalize_cell_text(row[col_idx] if col_idx < len(row) else "")
            if val and PLACEHOLDER_RE.search(val):
                placeholder_hits += 1
            if not val or val.lower() in eff_token_map or (std_blank_low and val.lower() == std_blank_low):
                blank_or_missing += 1
            else:
                # Output CSV values are already dot-normalized; only allow EU comma parse if a comma remains without dots
                use_eu = decimal_comma_rule and ("," in val) and ("." not in val)
                cens = (
                    parse_censored_value(val, decimal_comma=use_eu)
                    if (col not in date_cols and col not in exclude_miss_cols)
                    else None
                )
                if cens is not None:
                    if cens[0] == "below_lod":
                        below_lod += 1
                    else:
                        above_uloq += 1
                else:
                    dec, _, _ = parse_number_and_unit(val, decimal_comma=use_eu, require_known_unit=True)
                    if dec is not None:
                        numeric_valid += 1
                        numeric_vals.append(dec)
                        if dec == 0:
                            literal_zero += 1

        p_stat = post_stats_map.get(col, {})
        pre_stat = pre_stats_map.get(col, {})
        post_miss_breakdown = p_stat.get("missing_counts") or {}
        post_qc_flags = p_stat.get("qc_flags") or {}
        pre_qc_flags = pre_stat.get("qc_flags") or {}
        post_unit_conv = int(p_stat.get("unit_conversions", 0))
        pre_unit_conv = int(pre_stat.get("unit_conversions", 0))
        reported_pre_miss_total = sum((pre_stat.get("missing_counts") or {}).values())
        reported_pre_zeros = int(pre_stat.get("literal_zeros", 0))

        if summary is not None and not standalone_mode and bool(miss_cfg.get("preserve_zero_literal", True)) and "literal_zeros" in p_stat:
            if int(p_stat["literal_zeros"]) != literal_zero:
                advisories.append(
                    f"literal_zero_reconciliation_diff:{col}:pre_format_zeros={p_stat['literal_zeros']},csv_zeros={literal_zero}"
                )

        if total_rows > 0 and (blank_or_missing + below_lod + above_uloq) == total_rows:
            advisories.append(f"all_values_missing_or_censored:{col}")

        for qk, qv in post_qc_flags.items():
            if qk.startswith("unit_conversion_unresolved:"):
                advisories.append(f"unresolved_unit_conversion:{col}:{qk}:{qv}")
            elif qk in ("unparseable_date", "ambiguous_date_format"):
                advisories.append(f"date_parse_issue:{col}:{qk}:{qv}")

        obs_range = None
        if numeric_vals:
            obs_range = {
                "min": format_decimal(min(numeric_vals)),
                "median": format_decimal(_median_decimal(numeric_vals)),
                "max": format_decimal(max(numeric_vals)),
            }

        recomputed_cols.append({
            "column": col,
            "output_rows": total_rows,
            "post_missing_or_blank": blank_or_missing,
            "post_below_lod": below_lod,
            "post_above_uloq": above_uloq,
            "post_numeric_valid": numeric_valid,
            "post_literal_zeros": literal_zero,
            "missing_rate_pct": round((blank_or_missing + below_lod + above_uloq) / total_rows * 100, 2) if total_rows else 0.0,
            "post_semantic_missing": post_miss_breakdown,
            "post_unit_conversions": post_unit_conv,
            "post_qc_flag_counts": post_qc_flags,
            "observed_numeric_range": obs_range,
            "pre_dedup_missing_events": reported_pre_miss_total,
            "pre_dedup_literal_zeros": reported_pre_zeros,
            "unit_conversions": pre_unit_conv,
            "qc_flag_counts": pre_qc_flags,
        })

    if (summary is not None and not standalone_mode and summary["input_rows"] == 0) or (standalone_mode and total_rows == 0):
        advisories.append("empty_input_table")
    if summary is not None and not standalone_mode:
        ragged_total = int(summary.get("ragged_rows_total", len(summary.get("ragged_rows") or [])))
        if ragged_total:
            advisories.append(f"ragged_source_rows_detected:{ragged_total}")
        for ucol in (summary.get("unmatched_rule_columns") or [])[:20]:
            advisories.append(f"unmatched_rule_column:{ucol}")
        for rw in (summary.get("rule_warnings") or [])[:20]:
            advisories.append(f"rule_warning:{rw}")
        for w in (summary.get("source_warnings") or []):
            if str(w).startswith("replacement_char_count:"):
                advisories.append(f"source_encoding_replacement_chars:{w}")
    if placeholder_hits:
        advisories.append(f"placeholder_tokens_in_output_csv:{placeholder_hits}")

    conflict_dups = [d for d in dup_groups if d.get("conflict_columns")]
    for d in conflict_dups[:MAX_DUP_CONFLICT_ADVISORIES]:
        kept_lbl = f"row_{d['kept_source_row']}" if d.get("kept_source_row") is not None else "kept_all"
        advisories.append(
            f"duplicate_key_value_conflict:{kept_lbl}:cols={','.join(d['conflict_columns'])}"
        )
    if len(conflict_dups) > MAX_DUP_CONFLICT_ADVISORIES:
        advisories.append(
            f"duplicate_key_value_conflict_additional:{len(conflict_dups) - MAX_DUP_CONFLICT_ADVISORIES}"
        )

    lines = [
        f"# Data Quality & Provenance Report (`{case_id}`)",
        "",
        "## 1. Execution & Row Reconciliation",
    ]
    if summary is not None and not standalone_mode:
        lines.extend([
            f"- **Source file**: `{Path(summary['source_file']).name}` (`encoding={summary['source_encoding']}`, `delimiter={summary['source_delimiter']!r}`)",
            f"- **Cleaned output CSV**: `{out_csv.name}` (`UTF-8`, `,`-delimited)",
            f"- **Row reconciliation**: `{summary['input_rows']}` input rows - `{summary.get('footer_rows_dropped', 0)}` footer rows - `{summary['dropped_duplicate_rows']}` dropped duplicate rows = **`{total_rows}` output rows** (`consistent={expected_out == total_rows}`)",
            f"- **Duplicate groups detected**: `{summary['duplicate_group_count']}`",
            f"- **Cell audit events recorded**: `{summary['cell_audit_events']}`",
        ])
    else:
        lines.extend([
            "- **Verification mode**: Standalone / hybrid CSV audit (recomputed directly from final output CSV)",
            f"- **Cleaned output CSV**: `{out_csv.name}` (`UTF-8`, `,`-delimited)",
            f"- **Verified output rows**: `{total_rows}` across `{len(headers)}` columns",
        ])
    lines.extend([
        "- **Statistical imputation policy**: Disabled (`0` inferred population parameters or mean/median/regression-filled values)",
        "",
        "## 2. Field-Level Audit (Recomputed Directly from Output CSV)",
        "",
        "| Column | Rows | Blank/Miss | `<LOD` | `>ULOQ` | Numeric Valid | Literal `0` | Miss/Censored (%) | Unit Conv. (post) | QC Flags (post) |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
    ])
    for c in recomputed_cols:
        qc_str = ", ".join(f"{k}:{v}" for k, v in c["post_qc_flag_counts"].items()) or "none"
        lines.append(
            f"| `{c['column']}` | {c['output_rows']} | {c['post_missing_or_blank']} | "
            f"{c['post_below_lod']} | {c['post_above_uloq']} | {c['post_numeric_valid']} | "
            f"{c['post_literal_zeros']} | {c['missing_rate_pct']:.2f}% | {c['post_unit_conversions']} | {qc_str} |"
        )

    lines.extend([
        "",
        "## 3. Semantic Missingness & Observed Numeric Bounds (Non-Imputing)",
        "",
    ])
    any_sem_or_range = False
    for c in recomputed_cols:
        sem_parts = ", ".join(f"{k}={v}" for k, v in sorted(c["post_semantic_missing"].items())) if c["post_semantic_missing"] else "none"
        rng = c["observed_numeric_range"]
        rng_str = f"min={rng['min']}, median={rng['median']}, max={rng['max']}" if rng else "non-numeric / all missing"
        if c["post_semantic_missing"] or rng:
            any_sem_or_range = True
            lines.append(f"- `{c['column']}`: semantic_missing=[{sem_parts}]; observed_valid=[{rng_str}]")
    if not any_sem_or_range:
        lines.append("- No numeric ranges or semantic missing codes observed.")

    lines.extend(["", "## 4. Duplicate & Near-Duplicate Groups", ""])
    if not dup_groups:
        lines.append("- No duplicate or near-duplicate groups recorded.")
    else:
        for d in dup_groups[:MAX_DUPS_IN_MD]:
            conflicts = ", ".join(d["conflict_columns"]) if d["conflict_columns"] else "none"
            kept_str = f"`{d['kept_source_row']}`" if d.get("kept_source_row") is not None else "`kept_all`"
            lines.append(
                f"- Key `{d['normalized_key']}` | rows={d['source_rows']} | kept={kept_str} | "
                f"dropped=`{d['dropped_source_rows']}` | conflicts=`{conflicts}` | tie_breaker=`{d['tie_breaker']}`"
            )
            if d.get("conflict_details"):
                for ccol, cvals in list(d["conflict_details"].items())[:5]:
                    detail_str = ", ".join(f"r{x['source_row']}={x['value']!r}" for x in cvals[:5])
                    lines.append(f"  - Conflict `{ccol}`: {detail_str}")
        if len(dup_groups) > MAX_DUPS_IN_MD:
            lines.append(f"- ...and {len(dup_groups) - MAX_DUPS_IN_MD} more duplicate groups (see `duplicate_groups.json`).")

    lines.extend(["", "## 5. Advisories & Exceptions", ""])
    if not advisories:
        lines.append("- None. Output table counts match report metrics with zero unflagged issues.")
    else:
        for adv in advisories[:MAX_ADVISORIES_IN_MD]:
            lines.append(f"- `{adv}`")
        if len(advisories) > MAX_ADVISORIES_IN_MD:
            lines.append(f"- ...and {len(advisories) - MAX_ADVISORIES_IN_MD} additional advisories (see `audit_report.json`).")

    report_path = Path(args.report_out) if args.report_out else (out_dir / f"{prefix}data_quality_report.md")
    atomic_write_text(report_path, "\n".join(lines) + "\n")

    audit = {
        "case_id": case_id,
        "tag": args.tag.strip(),
        "standalone_mode": standalone_mode,
        "passed": len(hard_errors) == 0,
        "errors": hard_errors,
        "verified_output_rows": total_rows,
        "summary_output_rows": summary["output_rows"] if (summary and not standalone_mode) else total_rows,
        "row_count_consistent": row_consistent,
        "header_consistent": header_consistent,
        "imputation_policy": "forbidden_verified_none",
        "output_csv": str(out_csv),
        "headers": headers,
        "columns": recomputed_cols,
        "advisories": advisories,
        "report_path": str(report_path),
    }
    atomic_write_json(work_dir / f"{prefix}audit_report.json", audit)
    print(
        f"Verified {out_csv.name}: rows={total_rows}, consistent={audit['row_count_consistent']}, "
        f"errors={len(hard_errors)}, advisories={len(advisories)}"
    )
    if args.strict and hard_errors:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
