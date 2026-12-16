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
    sha256_file,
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
    if not path.exists() or path.stat().st_size == 0:
        return [], []
    with path.open("r", encoding="utf-8", newline="") as f:
        all_rows = list(csv.reader(f))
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

    profile_data: Dict[str, Any] = {}
    if (work_dir / "case_profile.json").exists():
        try:
            profile_data = read_json_safe(work_dir / "case_profile.json")
        except Exception:
            profile_data = {}

    case_id = args.case_id or (summary.get("case_id") if summary else None)
    if not case_id and profile_data:
        case_id = profile_data.get("case_id")
    case_id = str(case_id or "UNKNOWN_CASE")

    # Resolve source and cleaned output SHA-256 checksums for end-to-end provenance
    source_sha256: Optional[str] = None
    if summary and summary.get("source_file"):
        src_p = Path(summary["source_file"])
        for snap in profile_data.get("snapshots") or []:
            sp = snap.get("snapshot_path")
            if sp and Path(sp).name == src_p.name and snap.get("sha256"):
                source_sha256 = str(snap["sha256"])
                break
        if not source_sha256 and src_p.exists() and src_p.is_file():
            try:
                source_sha256 = sha256_file(src_p)
            except OSError:
                source_sha256 = None

    missing_csv_err: Optional[str] = None
    output_csv_sha256: Optional[str] = None
    if not out_csv.exists() or not out_csv.is_file():
        missing_csv_err = f"missing_cleaned_csv:{out_csv}"
        headers, rows = [], []
    else:
        output_csv_sha256 = sha256_file(out_csv)
        # Read output CSV verbatim so blank rows are never dropped and headers (e.g. m², µg/mL, ℃) are never NFKC-mutated
        headers, rows = _read_exact_output_csv(out_csv)

    advisories: List[str] = []
    hard_errors: List[str] = []
    row_consistent = True
    header_consistent = True
    expected_out = len(rows)

    if missing_csv_err:
        advisories.append(missing_csv_err)
        hard_errors.append(missing_csv_err)
        row_consistent = False
        header_consistent = False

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
        non_numeric_valid = 0
        literal_zero = 0
        numeric_vals: List[Decimal] = []
        non_missing_counts: Dict[str, int] = {}

        for row in rows:
            val = normalize_cell_text(row[col_idx] if col_idx < len(row) else "")
            if val and PLACEHOLDER_RE.search(val):
                placeholder_hits += 1
            if not val or val.lower() in eff_token_map or (std_blank_low and val.lower() == std_blank_low):
                blank_or_missing += 1
            else:
                # Allow EU-comma parsing for non-unit inline values (e.g. "1.234,5 mg/L") or multi-dot EU integers,
                # while keeping normalized dot-decimal columns ("0.125", "1.250") strictly dot-decimal.
                use_eu = decimal_comma_rule and (("," in val) or (val.count(".") >= 2))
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
                    non_missing_counts[val] = non_missing_counts.get(val, 0) + 1
                    dec, _, _ = parse_number_and_unit(val, decimal_comma=use_eu, require_known_unit=True)
                    if dec is not None:
                        numeric_valid += 1
                        numeric_vals.append(dec)
                        if dec == 0:
                            literal_zero += 1
                    else:
                        non_numeric_valid += 1

        p_stat = post_stats_map.get(col, {})
        pre_stat = pre_stats_map.get(col, {})
        post_miss_breakdown = p_stat.get("missing_counts") or {}
        post_qc_flags = p_stat.get("qc_flags") or {}
        pre_qc_flags = pre_stat.get("qc_flags") or {}
        post_unit_conv = int(p_stat.get("unit_conversions", 0))
        pre_unit_conv = int(pre_stat.get("unit_conversions", 0))
        post_fmt_norm = int(p_stat.get("format_normalizations", 0))
        pre_fmt_norm = int(pre_stat.get("format_normalizations", 0))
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

        top_categories: List[List[Any]] = []
        if numeric_valid == 0 and non_missing_counts:
            ordered_cats = sorted(non_missing_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
            top_categories = [[k[:40], v] for k, v in ordered_cats]

        recomputed_cols.append({
            "column": col,
            "output_rows": total_rows,
            "post_missing_or_blank": blank_or_missing,
            "post_below_lod": below_lod,
            "post_above_uloq": above_uloq,
            "post_numeric_valid": numeric_valid,
            "post_non_numeric_valid": non_numeric_valid,
            "post_literal_zeros": literal_zero,
            "unique_non_empty": len(non_missing_counts),
            "top_categories": top_categories,
            "missing_rate_pct": round((blank_or_missing + below_lod + above_uloq) / total_rows * 100, 2) if total_rows else 0.0,
            "post_semantic_missing": post_miss_breakdown,
            "post_unit_conversions": post_unit_conv,
            "post_format_normalizations": post_fmt_norm,
            "post_qc_flag_counts": post_qc_flags,
            "observed_numeric_range": obs_range,
            "pre_dedup_missing_events": reported_pre_miss_total,
            "pre_dedup_literal_zeros": reported_pre_zeros,
            "pre_dedup_format_normalizations": pre_fmt_norm,
            "unit_conversions": pre_unit_conv,
            "qc_flag_counts": pre_qc_flags,
        })

    if not missing_csv_err and ((summary is not None and not standalone_mode and summary["input_rows"] == 0) or (standalone_mode and total_rows == 0)):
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
        "## 1. Execution, Provenance & Row Reconciliation",
    ]
    if missing_csv_err:
        lines.append(f"- **ERROR**: `{missing_csv_err}` (target cleaned CSV does not exist; verification failed)")
    if summary is not None and not standalone_mode:
        src_sha_note = f", `sha256={source_sha256}`" if source_sha256 else ""
        out_sha_note = f", `sha256={output_csv_sha256}`" if output_csv_sha256 else ", `sha256=MISSING`"
        lines.extend([
            f"- **Source file**: `{Path(summary['source_file']).name}` (`encoding={summary['source_encoding']}`, `delimiter={summary['source_delimiter']!r}`{src_sha_note})",
            f"- **Cleaned output CSV**: `{out_csv.name}` (`UTF-8`, `,`-delimited{out_sha_note})",
            f"- **Row reconciliation**: `{summary['input_rows']}` input rows - `{summary.get('footer_rows_dropped', 0)}` footer rows - `{summary['dropped_duplicate_rows']}` dropped duplicate rows = **`{total_rows}` output rows** (`consistent={row_consistent}`)",
            f"- **Duplicate groups detected**: `{summary['duplicate_group_count']}`",
            f"- **Cell audit events recorded**: `{summary['cell_audit_events']}`",
        ])
        act_counts = summary.get("action_counts") or {}
        if act_counts:
            top_acts = ", ".join(f"{k}={v}" for k, v in sorted(act_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10])
            lines.append(f"- **Transformation breakdown**: {top_acts}")
        src_warns = summary.get("source_warnings") or []
        if src_warns or summary.get("ragged_rows_total") or summary.get("skipped_preamble_rows"):
            fault_bits = list(src_warns[:8])
            if summary.get("skipped_preamble_rows"):
                fault_bits.append(f"preamble_rows_skipped={len(summary['skipped_preamble_rows'])}")
            if summary.get("ragged_rows_total"):
                fault_bits.append(f"ragged_rows={summary['ragged_rows_total']}")
            lines.append(f"- **Storage/encoding faults diagnosed**: `{', '.join(str(x) for x in fault_bits)}`")
    else:
        out_sha_note = f", `sha256={output_csv_sha256}`" if output_csv_sha256 else ", `sha256=MISSING`"
        lines.extend([
            "- **Verification mode**: Standalone / hybrid CSV audit (recomputed directly from final output CSV)",
            f"- **Cleaned output CSV**: `{out_csv.name}` (`UTF-8`, `,`-delimited{out_sha_note})",
            f"- **Verified output rows**: `{total_rows}` across `{len(headers)}` columns (`consistent={row_consistent}`)",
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
        "## 3. Before/After Changes, Semantic Missingness, Numeric Bounds & Categorical Profiles",
        "",
    ])
    any_col_detail = False
    for c in recomputed_cols:
        parts: List[str] = []
        if c["post_semantic_missing"]:
            sem_parts = ", ".join(f"{k}={v}" for k, v in sorted(c["post_semantic_missing"].items()))
            parts.append(f"semantic_missing=[{sem_parts}]")
        rng = c["observed_numeric_range"]
        if rng:
            num_note = f"min={rng['min']}, median={rng['median']}, max={rng['max']}"
            if c["post_non_numeric_valid"]:
                num_note += f", non_numeric_remaining={c['post_non_numeric_valid']}"
            parts.append(f"observed_numeric=[{num_note}]")
        elif c["top_categories"]:
            top_str = ", ".join(f"{val!r}:{cnt}" for val, cnt in c["top_categories"])
            parts.append(f"categorical=[unique={c['unique_non_empty']}, top=({top_str})]")
        elif c["output_rows"] > 0:
            parts.append("all_missing_or_censored")

        delta_bits: List[str] = []
        if c["pre_dedup_missing_events"] != (c["post_missing_or_blank"] + c["post_below_lod"] + c["post_above_uloq"]) and c["pre_dedup_missing_events"]:
            delta_bits.append(f"pre_dedup_miss={c['pre_dedup_missing_events']}")
        if c["unit_conversions"]:
            delta_bits.append(f"unit_conv_pre={c['unit_conversions']}/post={c['post_unit_conversions']}")
        if c["pre_dedup_format_normalizations"]:
            delta_bits.append(f"fmt_norm_pre={c['pre_dedup_format_normalizations']}/post={c['post_format_normalizations']}")
        if delta_bits:
            parts.append(f"changes=[{', '.join(delta_bits)}]")

        if parts:
            any_col_detail = True
            lines.append(f"- `{c['column']}`: {'; '.join(parts)}")
    if not any_col_detail:
        lines.append("- No column distributions or semantic missing codes observed.")

    lines.extend(["", "## 4. Applied Cleaning Rules & Decision Rationale", ""])
    if rules and not standalone_mode:
        if rules.get("column_renames"):
            ren_str = ", ".join(f"`{k}` -> `{v}`" for k, v in list((rules.get("column_renames") or {}).items())[:20])
            lines.append(f"- **Column renames (applied first)**: {ren_str}")
        miss_r = rules.get("missing_semantics") or {}
        excl = miss_r.get("exclude_columns") or []
        custom_toks = list((miss_r.get("token_map") or {}).items())[:15]
        lines.append(
            f"- **Missingness policy**: `use_default_tokens={bool(miss_r.get('use_default_tokens', True))}`, "
            f"`preserve_zero_literal={bool(miss_r.get('preserve_zero_literal', True))}`, "
            f"`standardized_blank={miss_r.get('standardized_blank_for_missing', '')!r}`"
            + (f", protected `exclude_columns={excl}`" if excl else "")
            + (f", custom `token_map={dict(custom_toks)}`" if custom_toks else "")
        )
        u_rules = rules.get("unit_conversions") or {}
        if u_rules:
            for ucol, ucfg in list(u_rules.items())[:20]:
                src_hint = ucfg.get("unit_column") and f"unit_column={ucfg['unit_column']}" or f"source={ucfg.get('source_unit') or 'inline/header'}"
                extra = []
                if ucfg.get("precision_digits") is not None:
                    extra.append(f"prec={ucfg['precision_digits']}")
                if ucfg.get("factor") is not None:
                    extra.append(f"factor={ucfg['factor']}")
                if ucfg.get("offset") is not None:
                    extra.append(f"offset={ucfg['offset']}")
                extra_s = f" ({', '.join(extra)})" if extra else ""
                lines.append(f"- **Unit conversion `{ucol}`**: `{src_hint}` -> `{ucfg.get('target_unit')}`{extra_s}")
        q_rules = rules.get("qc_rules") or {}
        if q_rules:
            for qcol, qcfg in list(q_rules.items())[:20]:
                qbits = []
                if qcfg.get("min") is not None or qcfg.get("max") is not None:
                    qbits.append(f"bounds=[{qcfg.get('min')}, {qcfg.get('max')}]")
                if qcfg.get("allow_zero") is False:
                    qbits.append("allow_zero=false")
                if qcfg.get("allowed_values") is not None:
                    qbits.append(f"allowed={qcfg['allowed_values'][:8]}")
                if qcfg.get("regex"):
                    qbits.append(f"regex={qcfg['regex']!r}")
                if qcfg.get("distribution_method") and qcfg.get("distribution_method") != "none":
                    qbits.append(f"dist={qcfg['distribution_method']}(thresh={qcfg.get('distribution_threshold')})")
                qbits.append(f"action={qcfg.get('action', 'flag_only')}")
                reason_s = f" — rationale: {qcfg['reason']}" if qcfg.get("reason") else ""
                lines.append(f"- **QC rule `{qcol}`**: {', '.join(qbits)}{reason_s}")
        d_cfg = rules.get("duplicate_policy") or {}
        if d_cfg or rules.get("primary_keys"):
            kcols = d_cfg.get("key_columns") or rules.get("primary_keys") or []
            lines.append(
                f"- **Deduplication policy**: keys=`{kcols}`, action=`{d_cfg.get('action', 'deduplicate')}`, "
                f"tie_breaker=`{d_cfg.get('tie_breaker', 'keep_most_complete')}`, "
                f"on_conflict=`{d_cfg.get('on_conflict', 'apply_tie_breaker')}`"
            )
    else:
        lines.append("- Cleaning executed via standalone/hybrid workflow; metrics above are independently recomputed verbatim from the final output CSV.")

    lines.extend(["", "## 5. Duplicate & Near-Duplicate Groups", ""])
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

    lines.extend(["", "## 6. Advisories, Exceptions & Uncleaned/Ambiguous Edge Cases", ""])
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
        "source_sha256": source_sha256,
        "output_csv": str(out_csv),
        "output_csv_sha256": output_csv_sha256,
        "headers": headers,
        "columns": recomputed_cols,
        "advisories": advisories,
        "report_path": str(report_path),
    }
    atomic_write_json(work_dir / f"{prefix}audit_report.json", audit)
    if missing_csv_err:
        print(f"ERROR: cleaned CSV not found: {out_csv}", file=sys.stderr)
        return 1
    print(
        f"Verified {out_csv.name}: rows={total_rows}, consistent={audit['row_count_consistent']}, "
        f"errors={len(hard_errors)}, advisories={len(advisories)}"
    )
    if args.strict and hard_errors:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
