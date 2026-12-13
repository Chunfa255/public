#!/usr/bin/env python3
"""Deterministic scientific table cleaning engine without statistical imputation."""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(SCRIPT_DIR))

from common import (  # noqa: E402
    BELOW_LOD_PATTERN,
    DEFAULT_MISSING_TOKENS,
    FORBIDDEN_IMPUTE_HINTS,
    atomic_write_json,
    atomic_write_text,
    canonicalize_unit,
    format_decimal,
    load_table,
    normalize_cell_text,
    parse_number_and_unit,
    read_json_safe,
    resolve_unit_factor,
)


DATE_INPUT_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%Y.%m.%d",
    "%Y年%m月%d日",
    "%Y-%m-%d %H:%M:%S",
    "%Y/%m/%d %H:%M:%S",
)


def assert_no_forbidden_imputation(rules: Dict[str, Any]) -> None:
    blob = json.dumps(rules, ensure_ascii=False).lower()
    for token in FORBIDDEN_IMPUTE_HINTS:
        if token in blob:
            # Allow documentation reminders; forbid active policy keys/values requesting imputation
            miss = rules.get("missing_semantics", {})
            for k, v in (miss.get("token_map") or {}).items():
                if any(bad in str(v).lower() for bad in ("mean", "median", "mode", "impute")):
                    raise ValueError(f"Forbidden statistical imputation policy in token_map[{k!r}]={v!r}")
            if any(bad in str(miss.get("strategy", "")).lower() for bad in ("mean", "median", "mode", "impute")):
                raise ValueError("Forbidden missing_semantics.strategy: statistical imputation is prohibited.")


def normalize_dup_token(val: str, modes: List[str]) -> str:
    s = normalize_cell_text(val, use_nfkc=("nfkc" in modes or True), strip_invisible=True)
    if "strip" in modes:
        s = s.strip()
    if "lower" in modes:
        s = s.lower()
    if "collapse_spaces" in modes:
        s = re.sub(r"\s+", " ", s)
    if "strip_unit_punct" in modes:
        s = re.sub(r"[\s_\-/·]+", "", s)
    return s


def parse_date_iso(raw: str, target_fmt: str = "%Y-%m-%d") -> Tuple[Optional[str], Optional[str]]:
    s = normalize_cell_text(raw)
    if not s:
        return None, None
    for fmt in DATE_INPUT_FORMATS:
        try:
            dt = datetime.strptime(s, fmt)
            return dt.strftime(target_fmt), fmt
        except ValueError:
            continue
    return None, "unparseable_date"


def convert_unit_value(
    dec: Decimal,
    inline_unit: str,
    row_unit: str,
    rule: Dict[str, Any],
) -> Tuple[Decimal, str, Optional[str]]:
    """Return (converted_decimal, conversion_note, error_flag)."""
    target_unit = rule.get("target_unit", "")
    explicit_inline = rule.get("inline_unit_factors") or {}
    effective_src_unit = inline_unit or row_unit or rule.get("source_unit") or ""
    canon_src = canonicalize_unit(effective_src_unit)

    factor: Optional[Decimal] = None
    offset = Decimal(str(rule.get("offset", "0")))

    # 1. Explicit inline_unit_factors lookup (case/alias normalized)
    if effective_src_unit:
        for k, fval in explicit_inline.items():
            if canonicalize_unit(k) == canon_src:
                factor = Decimal(str(fval))
                break

    # 2. Explicit scalar factor when unit matches declared source_unit or is implicit
    if factor is None and rule.get("factor") is not None:
        declared_src = canonicalize_unit(rule.get("source_unit"))
        if not effective_src_unit or not declared_src or canon_src == declared_src:
            factor = Decimal(str(rule["factor"]))

    # 3. Deterministic dimensional lookup
    if factor is None and effective_src_unit and target_unit:
        factor = resolve_unit_factor(effective_src_unit, target_unit)

    if factor is None:
        if effective_src_unit and canonicalize_unit(target_unit) == canon_src:
            factor = Decimal("1")
        else:
            return dec, "", f"unit_conversion_unresolved:{effective_src_unit}->{target_unit}"

    converted = dec * factor + offset
    note = f"{effective_src_unit or 'implicit'}->{target_unit}(x{factor})"
    return converted, note, None


def main() -> int:
    ap = argparse.ArgumentParser(description="Clean scientific tables deterministically per rules.json.")
    ap.add_argument("--rules", required=True, help="Path to rules.json")
    ap.add_argument("--work-dir", default="/app/work", help="Working directory path")
    ap.add_argument("--out-dir", default="/app/output", help="Output directory path")
    args = ap.parse_args()

    rules_path = Path(args.rules)
    work_dir = Path(args.work_dir)
    out_dir = Path(args.out_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    rules = read_json_safe(rules_path)
    assert_no_forbidden_imputation(rules)

    src_path = Path(rules["primary_source"])
    # Prefer immutable snapshot copy if primary_source points to /input/
    if not src_path.exists():
        alt = work_dir / "snapshots" / src_path.name
        if alt.exists():
            src_path = alt

    table = load_table(
        src_path,
        sheet_name=rules.get("sheet_name"),
        encoding=rules.get("encoding"),
        delimiter=rules.get("delimiter"),
    )
    orig_headers: List[str] = table["headers"]
    col_renames: Dict[str, str] = rules.get("column_renames") or {}
    headers: List[str] = [col_renames.get(h, h) for h in orig_headers]

    fmt_rules = rules.get("format_rules") or {}
    use_nfkc = bool(fmt_rules.get("normalize_unicode_nfkc", True))
    strip_invis = bool(fmt_rules.get("strip_invisible_chars", True))
    strip_thousands = bool(fmt_rules.get("strip_thousand_sep", True))
    date_cols = set(fmt_rules.get("date_columns") or [])
    target_date_fmt = str(fmt_rules.get("target_date_format") or "%Y-%m-%d")

    miss_cfg = rules.get("missing_semantics") or {}
    token_map: Dict[str, str] = {k.lower(): v for k, v in DEFAULT_MISSING_TOKENS.items()}
    for k, v in (miss_cfg.get("token_map") or {}).items():
        token_map[normalize_cell_text(k).lower()] = str(v)
    keep_raw_missing = bool(miss_cfg.get("keep_raw_in_value", False))
    std_blank = str(miss_cfg.get("standardized_blank_for_missing", ""))
    preserve_zero = bool(miss_cfg.get("preserve_zero_literal", True))

    unit_rules: Dict[str, Any] = rules.get("unit_conversions") or {}
    qc_rules: Dict[str, Any] = rules.get("qc_rules") or {}

    audit_events: List[Dict[str, Any]] = []
    processed_rows: List[Dict[str, Any]] = []
    col_stats: Dict[str, Dict[str, Any]] = {
        h: {
            "missing_counts": {},
            "unit_conversions": 0,
            "qc_flags": {},
            "format_normalizations": 0,
            "literal_zeros": 0,
        }
        for h in headers
    }

    for r_idx, raw_row in enumerate(table["rows"], start=1):
        row_dict: Dict[str, str] = {}
        row_flags: List[str] = []

        # Map original headers first for unit_column lookup
        orig_norm_map = {
            headers[i]: normalize_cell_text(raw_row[i] if i < len(raw_row) else "", use_nfkc=use_nfkc, strip_invisible=strip_invis)
            for i in range(len(headers))
        }

        for c_idx, col in enumerate(headers):
            raw_val = raw_row[c_idx] if c_idx < len(raw_row) else ""
            norm_val = orig_norm_map[col]
            cell_flags: List[str] = []

            if norm_val != raw_val:
                col_stats[col]["format_normalizations"] += 1
                audit_events.append({
                    "source_row": r_idx,
                    "column": col,
                    "raw": raw_val,
                    "cleaned": norm_val,
                    "action": "unicode_cleanup",
                    "rule": "format_rules.normalize_unicode_nfkc",
                })

            low = norm_val.lower()

            # 1. Missingness semantics check (must precede numeric parsing)
            if low in token_map:
                sem = token_map[low]
                col_stats[col]["missing_counts"][sem] = col_stats[col]["missing_counts"].get(sem, 0) + 1
                out_val = norm_val if keep_raw_missing else std_blank
                cell_flags.append(f"missing:{sem}")
                if out_val != norm_val or norm_val:
                    audit_events.append({
                        "source_row": r_idx,
                        "column": col,
                        "raw": raw_val,
                        "cleaned": out_val,
                        "action": f"missing_semantic:{sem}",
                        "rule": "missing_semantics.token_map",
                    })
                row_dict[col] = out_val
                if cell_flags:
                    row_flags.append(f"{col}:{'|'.join(cell_flags)}")
                continue

            m_lod = BELOW_LOD_PATTERN.match(norm_val)
            if m_lod and col not in date_cols:
                col_stats[col]["missing_counts"]["below_lod"] = col_stats[col]["missing_counts"].get("below_lod", 0) + 1
                cell_flags.append("missing:below_lod")
                out_val = norm_val
                # Optionally convert threshold unit when explicit unit rule applies
                if col in unit_rules:
                    try:
                        thresh_dec = Decimal(m_lod.group(2).replace(",", ""))
                        inline_u = m_lod.group(3).strip()
                        ucfg = unit_rules[col]
                        ucol = ucfg.get("unit_column")
                        row_u = orig_norm_map.get(ucol, "") if ucol else ""
                        conv_dec, note, err = convert_unit_value(thresh_dec, inline_u, row_u, ucfg)
                        if err:
                            cell_flags.append(err)
                        else:
                            prec = ucfg.get("precision_digits")
                            out_val = f"{m_lod.group(1)}{format_decimal(conv_dec, prec)}"
                            col_stats[col]["unit_conversions"] += 1
                            audit_events.append({
                                "source_row": r_idx,
                                "column": col,
                                "raw": raw_val,
                                "cleaned": out_val,
                                "action": "below_lod_unit_conversion",
                                "rule": note,
                            })
                    except InvalidOperation:
                        pass
                if out_val == norm_val:
                    audit_events.append({
                        "source_row": r_idx,
                        "column": col,
                        "raw": raw_val,
                        "cleaned": out_val,
                        "action": "below_lod_preserved",
                        "rule": "below_lod_pattern",
                    })
                row_dict[col] = out_val
                row_flags.append(f"{col}:{'|'.join(cell_flags)}")
                continue

            # 2. Date formatting
            if col in date_cols:
                iso_d, err = parse_date_iso(norm_val, target_date_fmt)
                if iso_d is not None:
                    if iso_d != norm_val:
                        col_stats[col]["format_normalizations"] += 1
                        audit_events.append({
                            "source_row": r_idx,
                            "column": col,
                            "raw": raw_val,
                            "cleaned": iso_d,
                            "action": "date_normalized",
                            "rule": f"{err}->{target_date_fmt}",
                        })
                    row_dict[col] = iso_d
                else:
                    row_dict[col] = norm_val
                    if err:
                        cell_flags.append(err)
                        col_stats[col]["qc_flags"][err] = col_stats[col]["qc_flags"].get(err, 0) + 1
                if cell_flags:
                    row_flags.append(f"{col}:{'|'.join(cell_flags)}")
                continue

            # 3. Numeric + optional inline/paired unit conversion + QC check
            dec, inline_u, raw_decimals = parse_number_and_unit(norm_val, strip_thousand_sep=strip_thousands)
            out_val = norm_val
            final_dec = dec

            if dec is not None:
                if dec == 0 and preserve_zero:
                    col_stats[col]["literal_zeros"] += 1

                if col in unit_rules:
                    ucfg = unit_rules[col]
                    ucol = ucfg.get("unit_column")
                    row_u = orig_norm_map.get(ucol, "") if ucol else ""
                    conv_dec, note, err = convert_unit_value(dec, inline_u, row_u, ucfg)
                    if err:
                        cell_flags.append(err)
                        col_stats[col]["qc_flags"][err] = col_stats[col]["qc_flags"].get(err, 0) + 1
                    else:
                        final_dec = conv_dec
                        prec = ucfg.get("precision_digits")
                        out_val = format_decimal(conv_dec, prec)
                        if out_val != norm_val:
                            col_stats[col]["unit_conversions"] += 1
                            audit_events.append({
                                "source_row": r_idx,
                                "column": col,
                                "raw": raw_val,
                                "cleaned": out_val,
                                "action": "unit_conversion",
                                "rule": note,
                            })
                else:
                    # Normalize thousand separators or scientific format only when pure numeric without unit string
                    if not inline_u and "," in norm_val and strip_thousands:
                        out_val = format_decimal(dec, raw_decimals)
                        col_stats[col]["format_normalizations"] += 1
                        audit_events.append({
                            "source_row": r_idx,
                            "column": col,
                            "raw": raw_val,
                            "cleaned": out_val,
                            "action": "strip_thousand_separator",
                            "rule": "format_rules.strip_thousand_sep",
                        })

                # Apply QC bounds if configured for this column
                if col in qc_rules and final_dec is not None:
                    qcfg = qc_rules[col]
                    qmin = qcfg.get("min")
                    qmax = qcfg.get("max")
                    allow_zero = bool(qcfg.get("allow_zero", True))
                    action = qcfg.get("action", "flag_only")
                    violation: Optional[str] = None
                    if not allow_zero and final_dec == 0:
                        violation = "qc_zero_disallowed"
                    elif qmin is not None and final_dec < Decimal(str(qmin)):
                        violation = f"qc_below_min({qmin})"
                    elif qmax is not None and final_dec > Decimal(str(qmax)):
                        violation = f"qc_above_max({qmax})"

                    if violation:
                        cell_flags.append(violation)
                        col_stats[col]["qc_flags"][violation] = col_stats[col]["qc_flags"].get(violation, 0) + 1
                        pre_qc = out_val
                        if action == "nullify_with_audit":
                            out_val = std_blank
                        elif action == "cap_with_audit":
                            capped = Decimal(str(qmin)) if "below_min" in violation else Decimal(str(qmax))
                            out_val = format_decimal(capped)
                        audit_events.append({
                            "source_row": r_idx,
                            "column": col,
                            "raw": pre_qc,
                            "cleaned": out_val,
                            "action": f"qc_{action}",
                            "rule": f"{violation}; {qcfg.get('reason', '')}".strip("; "),
                        })

            row_dict[col] = out_val
            if cell_flags:
                row_flags.append(f"{col}:{'|'.join(cell_flags)}")

        processed_rows.append({
            "source_row": r_idx,
            "data": row_dict,
            "flags": row_flags,
        })

    # 4. Duplicate & near-duplicate detection / resolution
    dup_cfg = rules.get("duplicate_policy") or {}
    key_cols: List[str] = [c for c in (dup_cfg.get("key_columns") or rules.get("primary_keys") or []) if c in headers]
    norm_modes: List[str] = list(dup_cfg.get("normalize") or ["strip", "lower", "collapse_spaces", "nfkc"])
    dup_action = dup_cfg.get("action", "deduplicate")
    tie_breaker = dup_cfg.get("tie_breaker", "keep_most_complete")
    ts_col = dup_cfg.get("timestamp_column")

    duplicate_groups: List[Dict[str, Any]] = []
    dropped_source_rows = set()

    if key_cols:
        buckets: Dict[Tuple[str, ...], List[Dict[str, Any]]] = {}
        for item in processed_rows:
            k_tuple = tuple(normalize_dup_token(item["data"].get(k, ""), norm_modes) for k in key_cols)
            if not any(k_tuple):
                continue
            buckets.setdefault(k_tuple, []).append(item)

        for k_tuple, grp in buckets.items():
            if len(grp) <= 1:
                continue
            conflict_cols = []
            for h in headers:
                if h in key_cols:
                    continue
                vals = {x["data"].get(h, "") for x in grp}
                if len(vals) > 1:
                    conflict_cols.append(h)

            if tie_breaker == "keep_first":
                winner = grp[0]
            elif tie_breaker == "keep_latest_timestamp" and ts_col and ts_col in headers:
                winner = max(grp, key=lambda x: (x["data"].get(ts_col, ""), -x["source_row"]))
            else:  # keep_most_complete or flag_conflict
                winner = max(
                    grp,
                    key=lambda x: (
                        sum(1 for h in headers if x["data"].get(h, "") != ""),
                        -len(x["flags"]),
                        -x["source_row"],
                    ),
                )

            losers = [x for x in grp if x["source_row"] != winner["source_row"]]
            dropped_ids = [x["source_row"] for x in losers]
            if dup_action == "deduplicate" and tie_breaker != "flag_conflict":
                dropped_source_rows.update(dropped_ids)
                for l in losers:
                    l["flags"].append(f"duplicate_dropped_in_favor_of_row_{winner['source_row']}")
            else:
                for x in grp:
                    x["flags"].append("duplicate_flagged_kept")

            duplicate_groups.append({
                "normalized_key": dict(zip(key_cols, k_tuple)),
                "source_rows": [x["source_row"] for x in grp],
                "kept_source_row": winner["source_row"],
                "dropped_source_rows": dropped_ids if (dup_action == "deduplicate" and tie_breaker != "flag_conflict") else [],
                "conflict_columns": conflict_cols,
                "tie_breaker": tie_breaker,
                "action": dup_action,
            })

    final_rows = [x for x in processed_rows if x["source_row"] not in dropped_source_rows]

    # Write schema-clean primary CSV output
    out_csv_path = Path(rules.get("output_path") or (out_dir / "cleaned_table.csv"))
    out_csv_path.parent.mkdir(parents=True, exist_ok=True)
    with out_csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=headers)
        writer.writeheader()
        for item in final_rows:
            writer.writerow(item["data"])

    # Companion audited table preserving provenance + row flags
    flagged_csv_path = out_dir / "cleaned_table_with_flags.csv"
    flag_headers = ["_source_row"] + headers + ["_qc_flags"]
    with flagged_csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=flag_headers)
        writer.writeheader()
        for item in final_rows:
            rec = {"_source_row": item["source_row"], **item["data"], "_qc_flags": "; ".join(item["flags"])}
            writer.writerow(rec)

    # Write JSONL cell audit log + duplicate groups + mapping tables + summary
    audit_jsonl_path = work_dir / "cell_audit.jsonl"
    audit_lines = [json.dumps(ev, ensure_ascii=False) for ev in audit_events]
    atomic_write_text(audit_jsonl_path, ("\n".join(audit_lines) + "\n") if audit_lines else "")

    atomic_write_json(work_dir / "duplicate_groups.json", duplicate_groups)
    mapping_tables = {
        "column_renames": col_renames,
        "missing_token_semantics": token_map,
        "unit_conversions": unit_rules,
        "qc_rules": qc_rules,
    }
    atomic_write_json(out_dir / "cleaning_mapping_tables.json", mapping_tables)
    atomic_write_json(out_dir / "cleaning_rules_applied.json", rules)

    summary = {
        "case_id": rules.get("case_id"),
        "source_file": str(src_path),
        "source_encoding": table["encoding"],
        "source_delimiter": table["delimiter"],
        "input_rows": len(table["rows"]),
        "output_rows": len(final_rows),
        "dropped_duplicate_rows": len(dropped_source_rows),
        "duplicate_group_count": len(duplicate_groups),
        "cell_audit_events": len(audit_events),
        "headers": headers,
        "ragged_rows": table["ragged_rows"],
        "column_stats": col_stats,
        "output_csv": str(out_csv_path),
        "flagged_csv": str(flagged_csv_path),
    }
    atomic_write_json(work_dir / "cleaning_summary.json", summary)

    print(
        f"Cleaned {src_path.name}: in_rows={len(table['rows'])} -> out_rows={len(final_rows)}, "
        f"dup_groups={len(duplicate_groups)}, cell_events={len(audit_events)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
