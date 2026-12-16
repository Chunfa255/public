#!/usr/bin/env python3
"""Deterministic scientific table cleaning engine without statistical imputation."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import csv
import json
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from common import (  # noqa: E402
    DEFAULT_MISSING_TOKENS,
    FORBIDDEN_IMPUTE_HINTS,
    atomic_write_json,
    atomic_write_text,
    canonicalize_unit,
    format_decimal,
    load_table,
    normalize_cell_text,
    parse_censored_value,
    parse_number_and_unit,
    read_json_safe,
    repair_mojibake_cell,
    resolve_unit_transform,
)


DATE_INPUT_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%Y.%m.%d",
    "%Y年%m月%d日",
    "%Y-%m-%d %H:%M:%S",
    "%Y/%m/%d %H:%M:%S",
    "%Y.%m.%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y/%m/%d %H:%M",
    "%d-%b-%Y",
    "%d %b %Y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%Y%m%d",
)

AMBIGUOUS_SLASH_DATE_RE = re.compile(r"^(\d{1,2})[/\-](\d{1,2})[/\-](\d{4})$")
TZ_OFFSET_RE = re.compile(r"^([+-])(\d{2}):?(\d{2})$")
NO_COLON_TZ_SUFFIX_RE = re.compile(r"([+-]\d{2})(\d{2})$")
EXCEL_EPOCH = datetime(1899, 12, 30)


def assert_no_forbidden_imputation(rules: Dict[str, Any]) -> None:
    """Reject active rule configurations that request statistical imputation."""
    bad_words = ("mean", "median", "mode", "impute", "regress", "knn", "interpolate", "infer_population")

    miss = rules.get("missing_semantics") or {}
    if isinstance(miss, dict):
        for k, v in (miss.get("token_map") or {}).items():
            if any(bad in str(v).lower() for bad in bad_words):
                raise ValueError(f"Forbidden statistical imputation policy in token_map[{k!r}]={v!r}")
        for col, cmap in (miss.get("column_token_map") or {}).items():
            if isinstance(cmap, dict):
                for k, v in cmap.items():
                    if any(bad in str(v).lower() for bad in bad_words):
                        raise ValueError(f"Forbidden statistical imputation policy in column_token_map[{col!r}][{k!r}]={v!r}")
        for key in ("strategy", "fill_method", "imputation", "impute"):
            val = miss.get(key)
            if val and any(bad in str(val).lower() for bad in bad_words):
                raise ValueError(f"Forbidden missing_semantics.{key}: statistical imputation is prohibited.")

    for key in ("imputation", "impute", "fill_strategy"):
        if rules.get(key):
            raise ValueError(f"Forbidden top-level key {key!r}: statistical imputation is prohibited.")

    for col, qcfg in (rules.get("qc_rules") or {}).items():
        if isinstance(qcfg, dict):
            act = str(qcfg.get("action") or "").lower()
            if any(tok in act for tok in FORBIDDEN_IMPUTE_HINTS) or any(b in act for b in ("mean", "median", "mode")):
                raise ValueError(f"Forbidden qc_rules[{col!r}].action={act!r}: statistical imputation is prohibited.")


def normalize_dup_token(val: str, modes: List[str]) -> str:
    s = normalize_cell_text(
        val,
        use_nfkc=("nfkc" in modes),
        strip_invisible=True,
        strip_ws=("strip" in modes),
        normalize_minus=True,
    )
    if "lower" in modes:
        s = s.lower()
    if "collapse_spaces" in modes:
        s = re.sub(r"\s+", " ", s)
    if "strip_punct" in modes or "strip_unit_punct" in modes:
        s = re.sub(r"[\s_\-/·\.]+", "", s)
    return s


def _resolve_tz(tz_spec: Optional[str]) -> Optional[timezone]:
    if not tz_spec:
        return None
    up = tz_spec.strip().upper()
    if up in ("UTC", "Z", "GMT"):
        return timezone.utc
    m = TZ_OFFSET_RE.match(up)
    if m:
        sign = 1 if m.group(1) == "+" else -1
        hours, mins = int(m.group(2)), int(m.group(3))
        return timezone(timedelta(hours=sign * hours, minutes=sign * mins))
    return None


def parse_date_iso(
    raw: str,
    target_fmt: str = "%Y-%m-%d",
    extra_formats: Optional[List[str]] = None,
    target_tz: Optional[str] = None,
    parse_excel_serial: bool = False,
) -> Tuple[Optional[str], Optional[str]]:
    s = normalize_cell_text(raw)
    if not s:
        return None, None
    tz_obj = _resolve_tz(target_tz)

    # 1. Explicit user-configured formats take priority (supports %z + target_timezone conversion)
    for fmt in (extra_formats or []):
        try:
            dt = datetime.strptime(s, fmt)
            if tz_obj is not None and dt.tzinfo is not None:
                dt = dt.astimezone(tz_obj)
            return dt.strftime(target_fmt), fmt
        except ValueError:
            continue

    # 2. ISO-8601 with T and/or timezone offset / Z (normalize +0800 -> +08:00 for Python 3.10 compat)
    if "T" in s or s.endswith("Z") or re.search(r"[+-]\d{2}:?\d{2}$", s):
        iso_cand = s[:-1] + "+00:00" if s.endswith("Z") else s
        iso_cand = NO_COLON_TZ_SUFFIX_RE.sub(r"\1:\2", iso_cand)
        try:
            dt = datetime.fromisoformat(iso_cand)
            if tz_obj is not None and dt.tzinfo is not None:
                dt = dt.astimezone(tz_obj)
            return dt.strftime(target_fmt), "iso8601"
        except ValueError:
            pass

    # 3. Standard unambiguous formats
    for fmt in DATE_INPUT_FORMATS:
        try:
            dt = datetime.strptime(s, fmt)
            return dt.strftime(target_fmt), fmt
        except ValueError:
            continue

    # 4. Guard against silently guessing ambiguous MM/DD/YYYY vs DD/MM/YYYY
    m_amb = AMBIGUOUS_SLASH_DATE_RE.match(s)
    if m_amb:
        p1, p2 = int(m_amb.group(1)), int(m_amb.group(2))
        if p1 <= 12 and p2 <= 12:
            return None, "ambiguous_date_format"
        if p1 > 12 and p2 <= 12:
            try:
                dt = datetime(int(m_amb.group(3)), p2, p1)
                return dt.strftime(target_fmt), "unambiguous_dmy"
            except ValueError:
                pass
        if p2 > 12 and p1 <= 12:
            try:
                dt = datetime(int(m_amb.group(3)), p1, p2)
                return dt.strftime(target_fmt), "unambiguous_mdy"
            except ValueError:
                pass

    # 5. Optional Excel serial dates (e.g. 45717 -> 2025-03-01)
    if parse_excel_serial and re.match(r"^\d{5}(?:\.\d+)?$", s):
        try:
            serial = float(s)
            if 20000 <= serial <= 80000:
                dt = EXCEL_EPOCH + timedelta(days=serial)
                return dt.strftime(target_fmt), "excel_serial"
        except (ValueError, OverflowError):
            pass

    return None, "unparseable_date"


def convert_unit_value(
    dec: Decimal,
    inline_unit: str,
    row_unit: str,
    header_unit: str,
    rule: Dict[str, Any],
) -> Tuple[Decimal, str, Optional[str]]:
    """Return (converted_decimal, conversion_note, error_flag).

    Unit resolution precedence: inline unit > unit_column > source_unit > units_row.
    Explicit scalar factor/offset applies ONLY when the cell has an implicit unit or matches declared source_unit.
    """
    target_unit = rule.get("target_unit", "")
    explicit_inline = rule.get("inline_unit_factors") or {}
    extract_inline = bool(rule.get("extract_inline_unit", True))
    eff_inline = inline_unit if extract_inline else ""
    explicit_cell_unit = eff_inline or row_unit
    effective_src_unit = explicit_cell_unit or rule.get("source_unit") or header_unit or ""
    canon_src = canonicalize_unit(effective_src_unit)
    declared_src = canonicalize_unit(rule.get("source_unit"))

    factor: Optional[Decimal] = None
    offset: Decimal = Decimal("0")
    has_explicit_offset = rule.get("offset") is not None
    explicit_offset_val = Decimal(str(rule["offset"])) if has_explicit_offset else Decimal("0")

    # Matches declared source_unit (or cell has no explicit overriding unit)
    matches_declared_rule = (not explicit_cell_unit) or (bool(declared_src) and canon_src == declared_src)

    # 1. Explicit inline_unit_factors lookup (case/alias normalized)
    if effective_src_unit:
        for k, fval in explicit_inline.items():
            if canonicalize_unit(k) == canon_src:
                factor = Decimal(str(fval))
                if matches_declared_rule and has_explicit_offset:
                    offset = explicit_offset_val
                break

    # 2. Explicit scalar factor / offset when cell unit is implicit or explicitly matches declared source_unit
    if factor is None and matches_declared_rule:
        if rule.get("factor") is not None:
            factor = Decimal(str(rule["factor"]))
            if has_explicit_offset:
                offset = explicit_offset_val
        elif has_explicit_offset and (not effective_src_unit or (declared_src and canon_src == declared_src)):
            factor = Decimal("1")
            offset = explicit_offset_val

    # 3. Deterministic dimensional / affine lookup (uses resolved auto_offset; never adds unrelated rule offset!)
    if factor is None and effective_src_unit and target_unit:
        tr = resolve_unit_transform(effective_src_unit, target_unit)
        if tr is not None:
            factor, offset = tr

    if factor is None:
        if effective_src_unit and canonicalize_unit(target_unit) == canon_src:
            factor = Decimal("1")
            offset = Decimal("0")
        else:
            return dec, "", f"unit_conversion_unresolved:{effective_src_unit}->{target_unit}"

    converted = dec * factor + offset
    if offset != Decimal("0"):
        note = f"{effective_src_unit or 'implicit'}->{target_unit}(x{factor}+{offset})"
    else:
        note = f"{effective_src_unit or 'implicit'}->{target_unit}(x{factor})"
    return converted, note, None


def _compute_quantile(sorted_vals: List[Decimal], q: Decimal) -> Decimal:
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    pos = (Decimal(n - 1)) * q
    lo = int(pos)
    hi = min(lo + 1, n - 1)
    frac = pos - Decimal(lo)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac


def _run_distribution_qc(
    target_rows: List[Dict[str, Any]],
    col: str,
    qcfg: Dict[str, Any],
    col_stats: Dict[str, Dict[str, Any]],
    audit_events: List[Dict[str, Any]],
) -> None:
    """Run opt-in IQR/MAD distribution QC on post-dedup rows and populate cell_flags & qc_flags_by_col."""
    method = str(qcfg.get("distribution_method") or "none").lower()
    if method not in ("iqr", "mad"):
        return

    pairs: List[Tuple[Dict[str, Any], Decimal]] = []
    for item in target_rows:
        dec = item["numeric_vals"].get(col)
        if dec is not None:
            pairs.append((item, dec))
    if len(pairs) < 4:
        return

    vals = sorted(d for _, d in pairs)
    if method == "iqr":
        k = Decimal(str(qcfg.get("distribution_threshold") or "1.5"))
        q1 = _compute_quantile(vals, Decimal("0.25"))
        q3 = _compute_quantile(vals, Decimal("0.75"))
        iqr = q3 - q1
        if iqr == 0:
            return
        lo, hi = q1 - k * iqr, q3 + k * iqr
        for item, dec in pairs:
            if dec < lo or dec > hi:
                tag = f"qc_dist_outlier_iqr(k={k})"
                item["flags"].append(f"{col}:{tag}")
                item["cell_flags"].setdefault(col, []).append(tag)
                item["qc_flags_by_col"].setdefault(col, []).append(tag)
                col_stats[col]["qc_flags"][tag] = col_stats[col]["qc_flags"].get(tag, 0) + 1
                audit_events.append({
                    "source_row": item["source_row"],
                    "column": col,
                    "raw": item["data"].get(col, ""),
                    "cleaned": item["data"].get(col, ""),
                    "action": "qc_distribution_flag_only",
                    "rule": f"{tag}; bounds=[{format_decimal(lo, 4)}, {format_decimal(hi, 4)}]",
                })
    elif method == "mad":
        thresh = Decimal(str(qcfg.get("distribution_threshold") or "3.5"))
        med = _compute_quantile(vals, Decimal("0.5"))
        abs_devs = sorted(abs(v - med) for v in vals)
        mad = _compute_quantile(abs_devs, Decimal("0.5"))
        if mad == 0:
            return
        scale = Decimal("0.6745")
        for item, dec in pairs:
            mod_z = scale * abs(dec - med) / mad
            if mod_z > thresh:
                tag = f"qc_dist_outlier_mad(z>{thresh})"
                item["flags"].append(f"{col}:{tag}")
                item["cell_flags"].setdefault(col, []).append(tag)
                item["qc_flags_by_col"].setdefault(col, []).append(tag)
                col_stats[col]["qc_flags"][tag] = col_stats[col]["qc_flags"].get(tag, 0) + 1
                audit_events.append({
                    "source_row": item["source_row"],
                    "column": col,
                    "raw": item["data"].get(col, ""),
                    "cleaned": item["data"].get(col, ""),
                    "action": "qc_distribution_flag_only",
                    "rule": f"{tag}; mod_z={format_decimal(mod_z, 3)}",
                })


def main() -> int:
    ap = argparse.ArgumentParser(description="Clean scientific tables deterministically per rules.json.")
    ap.add_argument("--rules", required=True, help="Path to rules.json")
    ap.add_argument("--work-dir", default="/app/work", help="Working directory path")
    ap.add_argument("--out-dir", default="/app/output", help="Output directory path")
    ap.add_argument("--tag", default="", help="Optional prefix tag for multi-table runs")
    args = ap.parse_args()

    rules_path = Path(args.rules)
    work_dir = Path(args.work_dir)
    out_dir = Path(args.out_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    prefix = f"{args.tag.strip()}_" if args.tag.strip() else ""

    rules = read_json_safe(rules_path)
    assert_no_forbidden_imputation(rules)

    src_path = Path(rules["primary_source"])
    snap_dir = work_dir / "snapshots"
    src_posix = str(src_path).replace("\\", "/")
    if src_posix.startswith("/input/"):
        rel_part = src_posix[len("/input/"):]
        cand = snap_dir / rel_part
        if cand.exists():
            src_path = cand
    if not src_path.exists():
        for alt in (snap_dir / src_path, snap_dir / src_path.name):
            if alt.exists():
                src_path = alt
                break
    if not src_path.exists():
        print(f"ERROR: primary_source not found: {rules['primary_source']} (checked {src_path} and {snap_dir})", file=sys.stderr)
        return 1

    fmt_rules = rules.get("format_rules") or {}
    fix_mojibake = bool(fmt_rules.get("fix_mojibake", True))

    table = load_table(
        src_path,
        sheet_name=rules.get("sheet_name"),
        encoding=rules.get("encoding"),
        delimiter=rules.get("delimiter"),
        header_row=rules.get("header_row"),
        skip_rows=int(rules.get("skip_rows") or 0),
        combine_header_rows=rules.get("combine_header_rows"),
        units_row=rules.get("units_row"),
        fix_header_mojibake=fix_mojibake,
    )
    orig_headers: List[str] = table["headers"]
    col_renames: Dict[str, str] = rules.get("column_renames") or {}
    rule_warnings: List[str] = []

    # Apply column_renames first and visibly disambiguate any target name collisions (never overwrite silently)
    headers: List[str] = []
    seen_renamed: Dict[str, int] = {}
    for h in orig_headers:
        target = col_renames.get(h, h)
        if target in seen_renamed:
            seen_renamed[target] += 1
            disambig = f"{target}__{seen_renamed[target]}"
            headers.append(disambig)
            rule_warnings.append(f"column_rename_collision:{target}->{disambig}")
        else:
            seen_renamed[target] = 1
            headers.append(target)

    headers_set = set(headers)
    units_by_header: Dict[str, str] = {
        col_renames.get(k, k): v for k, v in (table.get("units_by_header") or {}).items()
    }
    source_lines: List[int] = table.get("source_lines") or list(range(2, len(table["rows"]) + 2))

    use_nfkc = bool(fmt_rules.get("normalize_unicode_nfkc", True))
    strip_invis = bool(fmt_rules.get("strip_invisible_chars", True))
    norm_minus = bool(fmt_rules.get("normalize_minus", True))
    strip_thousands = bool(fmt_rules.get("strip_thousand_sep", True))
    decimal_comma = bool(fmt_rules.get("decimal_comma", False))
    norm_sci = bool(fmt_rules.get("normalize_scientific", True))
    date_cols = set(fmt_rules.get("date_columns") or [])
    extra_date_fmts = list(fmt_rules.get("input_date_formats") or [])
    target_date_fmt = str(fmt_rules.get("target_date_format") or "%Y-%m-%d")
    target_tz = fmt_rules.get("target_timezone")
    parse_excel_serial = bool(fmt_rules.get("parse_excel_serial_dates", False))

    miss_cfg = rules.get("missing_semantics") or {}
    use_default_tokens = bool(miss_cfg.get("use_default_tokens", True))
    base_token_map: Dict[str, str] = {k.lower(): v for k, v in DEFAULT_MISSING_TOKENS.items()} if use_default_tokens else {"": "missing_entry"}
    for k, v in (miss_cfg.get("token_map") or {}).items():
        base_token_map[normalize_cell_text(k).lower()] = str(v)
    col_token_overrides: Dict[str, Dict[str, str]] = {}
    for col_k, cmap in (miss_cfg.get("column_token_map") or {}).items():
        if isinstance(cmap, dict):
            col_token_overrides[col_k] = {normalize_cell_text(tk).lower(): str(tv) for tk, tv in cmap.items()}
    apply_miss_cols = set(miss_cfg["apply_to_columns"]) if miss_cfg.get("apply_to_columns") is not None else None
    exclude_miss_cols = set(miss_cfg.get("exclude_columns") or [])
    primary_keys_set = set(rules.get("primary_keys") or [])
    keep_raw_missing = bool(miss_cfg.get("keep_raw_in_value", False))
    std_blank = str(miss_cfg.get("standardized_blank_for_missing", ""))
    emit_flag_columns = bool(miss_cfg.get("emit_flag_columns", False))
    flag_col_suffix = str(miss_cfg.get("emit_flag_column_suffix") or "__qc_flag")
    preserve_zero = bool(miss_cfg.get("preserve_zero_literal", True))

    unit_rules: Dict[str, Any] = rules.get("unit_conversions") or {}
    shared_unit_rules: Dict[str, List[Tuple[str, str, bool]]] = {}
    for value_col, unit_rule in unit_rules.items():
        unit_col = unit_rule.get("unit_column")
        if unit_col:
            target = str(unit_rule.get("target_unit") or "")
            shared_unit_rules.setdefault(unit_col, []).append(
                (value_col, canonicalize_unit(target) or target, bool(unit_rule.get("update_unit_column", True)))
            )
    for unit_col, consumers in shared_unit_rules.items():
        if len(consumers) > 1 and any(update for _, _, update in consumers):
            if len({target for _, target, _ in consumers}) != 1 or not all(update for _, _, update in consumers):
                detail = ", ".join(f"{col}->{target}" for col, target, _ in consumers)
                print(f"ERROR: conflicting conversions share unit column '{unit_col}': {detail}", file=sys.stderr)
                return 2
    qc_rules: Dict[str, Any] = rules.get("qc_rules") or {}
    dup_cfg = rules.get("duplicate_policy") or {}
    footer_regexes = [re.compile(pat, re.IGNORECASE) for pat in (rules.get("drop_footer_patterns") or [])]

    # Validate rule column references against active (post-rename) headers so pre-rename typos never fail silently
    unmatched_rule_columns: List[str] = []
    orig_headers_set = set(orig_headers)
    for src_k in col_renames.keys():
        if src_k not in orig_headers_set:
            unmatched_rule_columns.append(f"column_renames:{src_k}")
    check_groups: List[Tuple[str, Any]] = [
        ("format_rules.date_columns", date_cols),
        ("missing_semantics.column_token_map", col_token_overrides.keys()),
        ("missing_semantics.apply_to_columns", apply_miss_cols or []),
        ("missing_semantics.exclude_columns", exclude_miss_cols),
        ("primary_keys", primary_keys_set),
        ("unit_conversions", unit_rules.keys()),
        ("qc_rules", qc_rules.keys()),
        ("duplicate_policy.key_columns", [c for c in (dup_cfg.get("key_columns") or []) if c != "*"]),
        ("output_column_order", rules.get("output_column_order") or []),
    ]
    for grp_name, cols_iter in check_groups:
        for cname in cols_iter:
            if cname not in headers_set:
                hint = f" (renamed to '{col_renames[cname]}')" if cname in col_renames else ""
                unmatched_rule_columns.append(f"{grp_name}:{cname}{hint}")
    for ucol_k, ucfg in unit_rules.items():
        if isinstance(ucfg, dict) and ucfg.get("unit_column") and ucfg["unit_column"] not in headers_set:
            unmatched_rule_columns.append(f"unit_conversions.{ucol_k}.unit_column:{ucfg['unit_column']}")
    if dup_cfg.get("timestamp_column") and dup_cfg["timestamp_column"] not in headers_set:
        unmatched_rule_columns.append(f"duplicate_policy.timestamp_column:{dup_cfg['timestamp_column']}")

    audit_events: List[Dict[str, Any]] = []
    processed_rows: List[Dict[str, Any]] = []
    dropped_rows: List[Dict[str, Any]] = []

    def _new_col_stat() -> Dict[str, Any]:
        return {
            "missing_counts": {},
            "unit_conversions": 0,
            "qc_flags": {},
            "format_normalizations": 0,
            "literal_zeros": 0,
        }

    col_stats: Dict[str, Dict[str, Any]] = {h: _new_col_stat() for h in headers}

    for r_idx, raw_row in enumerate(table["rows"], start=1):
        src_line = source_lines[r_idx - 1] if r_idx - 1 < len(source_lines) else (r_idx + 1)

        if footer_regexes:
            joined_line = " ".join(normalize_cell_text(c) for c in raw_row if normalize_cell_text(c))
            matched_pat = next((rx.pattern for rx in footer_regexes if rx.search(joined_line)), None)
            if matched_pat is not None:
                dropped_rows.append({
                    "source_row": r_idx,
                    "source_line": src_line,
                    "reason": f"footer_pattern:{matched_pat}",
                    "preview": joined_line[:160],
                })
                audit_events.append({
                    "source_row": r_idx,
                    "column": "__row__",
                    "raw": joined_line[:160],
                    "cleaned": "",
                    "action": "footer_row_dropped",
                    "rule": f"drop_footer_patterns:{matched_pat}",
                })
                continue

        row_dict: Dict[str, str] = {}
        row_flags: List[str] = []
        cell_flag_map: Dict[str, List[str]] = {}
        row_missing_sem: Dict[str, str] = {}
        row_unit_conv_cols: set[str] = set()
        row_fmt_norm_cols: set[str] = set()
        row_zero_cols: set[str] = set()
        row_qc_flags_by_col: Dict[str, List[str]] = {}
        row_numeric_vals: Dict[str, Decimal] = {}
        unit_col_updates: Dict[str, List[str]] = {}

        orig_norm_map: Dict[str, str] = {}
        for i in range(len(headers)):
            raw_c = raw_row[i] if i < len(raw_row) else ""
            if fix_mojibake:
                raw_c, _ = repair_mojibake_cell(raw_c)
            orig_norm_map[headers[i]] = normalize_cell_text(
                raw_c, use_nfkc=use_nfkc, strip_invisible=strip_invis, normalize_minus=norm_minus
            )

        for c_idx, col in enumerate(headers):
            raw_val = raw_row[c_idx] if c_idx < len(raw_row) else ""
            work_val = raw_val
            if fix_mojibake:
                repaired, did_repair = repair_mojibake_cell(work_val)
                if did_repair:
                    work_val = repaired
                    col_stats[col]["format_normalizations"] += 1
                    row_fmt_norm_cols.add(col)
                    audit_events.append({
                        "source_row": r_idx,
                        "column": col,
                        "raw": raw_val,
                        "cleaned": work_val,
                        "action": "mojibake_repaired",
                        "rule": "format_rules.fix_mojibake",
                    })

            norm_val = normalize_cell_text(
                work_val, use_nfkc=use_nfkc, strip_invisible=strip_invis, normalize_minus=norm_minus
            )
            cell_flags: List[str] = []

            if norm_val != work_val:
                col_stats[col]["format_normalizations"] += 1
                row_fmt_norm_cols.add(col)
                audit_events.append({
                    "source_row": r_idx,
                    "column": col,
                    "raw": work_val,
                    "cleaned": norm_val,
                    "action": "unicode_cleanup",
                    "rule": "format_rules.normalize_unicode_nfkc",
                })

            low = norm_val.lower()

            in_col_scope = (apply_miss_cols is None or col in apply_miss_cols) and (col not in exclude_miss_cols)
            eff_token_map: Dict[str, str] = {"": "missing_entry"}
            if col in col_token_overrides:
                if in_col_scope:
                    eff_token_map.update(base_token_map)
                eff_token_map.update(col_token_overrides[col])
            elif in_col_scope and (col not in primary_keys_set or (apply_miss_cols is not None and col in apply_miss_cols)):
                eff_token_map.update(base_token_map)

            # 1. Missingness & Excel-error semantics check (precedes numeric parsing)
            if low in eff_token_map:
                sem = eff_token_map[low]
                col_stats[col]["missing_counts"][sem] = col_stats[col]["missing_counts"].get(sem, 0) + 1
                row_missing_sem[col] = sem
                out_val = norm_val if (keep_raw_missing and norm_val) else std_blank
                cell_flags.append(f"missing:{sem}")
                if col in qc_rules and bool(qc_rules[col].get("required", False)):
                    cell_flags.append("qc_missing_required")
                    col_stats[col]["qc_flags"]["qc_missing_required"] = col_stats[col]["qc_flags"].get("qc_missing_required", 0) + 1
                    row_qc_flags_by_col.setdefault(col, []).append("qc_missing_required")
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
                cell_flag_map[col] = cell_flags
                if cell_flags:
                    row_flags.append(f"{col}:{'|'.join(cell_flags)}")
                continue

            # 2. Censored values: <LOD / <= and >ULOQ / >=
            cens = (
                parse_censored_value(norm_val, decimal_comma=decimal_comma)
                if (col not in date_cols and col not in exclude_miss_cols)
                else None
            )
            if cens is not None:
                sem_name, cens_op, thresh_dec, inline_u = cens
                col_stats[col]["missing_counts"][sem_name] = col_stats[col]["missing_counts"].get(sem_name, 0) + 1
                row_missing_sem[col] = sem_name
                cell_flags.append(f"missing:{sem_name}")
                out_val = norm_val
                converted_logged = False
                if col in unit_rules:
                    ucfg = unit_rules[col]
                    ucol = ucfg.get("unit_column")
                    row_u = orig_norm_map.get(ucol, "") if ucol else ""
                    hdr_u = units_by_header.get(col, "")
                    conv_dec, note, err = convert_unit_value(thresh_dec, inline_u, row_u, hdr_u, ucfg)
                    if err:
                        cell_flags.append(err)
                        col_stats[col]["qc_flags"][err] = col_stats[col]["qc_flags"].get(err, 0) + 1
                        row_qc_flags_by_col.setdefault(col, []).append(err)
                    else:
                        prec = ucfg.get("precision_digits")
                        out_val = f"{cens_op}{format_decimal(conv_dec, prec)}"
                        if ucol and bool(ucfg.get("update_unit_column", True)):
                            unit_col_updates.setdefault(ucol, []).append(str(ucfg.get("target_unit", "")))
                        if out_val != norm_val:
                            col_stats[col]["unit_conversions"] += 1
                            row_unit_conv_cols.add(col)
                            audit_events.append({
                                "source_row": r_idx,
                                "column": col,
                                "raw": raw_val,
                                "cleaned": out_val,
                                "action": f"{sem_name}_unit_conversion",
                                "rule": note,
                            })
                            converted_logged = True
                elif decimal_comma or re.search(r"[xX×\*]\s*10", norm_val):
                    out_val = f"{cens_op}{format_decimal(thresh_dec)}" + (f" {inline_u}" if inline_u else "")
                if not converted_logged:
                    audit_events.append({
                        "source_row": r_idx,
                        "column": col,
                        "raw": raw_val,
                        "cleaned": out_val,
                        "action": f"{sem_name}_preserved",
                        "rule": f"{sem_name}_pattern",
                    })
                row_dict[col] = out_val
                cell_flag_map[col] = cell_flags
                row_flags.append(f"{col}:{'|'.join(cell_flags)}")
                continue

            # 3. Date formatting
            if col in date_cols:
                iso_d, err = parse_date_iso(
                    norm_val,
                    target_fmt=target_date_fmt,
                    extra_formats=extra_date_fmts,
                    target_tz=target_tz,
                    parse_excel_serial=parse_excel_serial,
                )
                if iso_d is not None:
                    if iso_d != norm_val:
                        col_stats[col]["format_normalizations"] += 1
                        row_fmt_norm_cols.add(col)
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
                        row_qc_flags_by_col.setdefault(col, []).append(err)
                cell_flag_map[col] = cell_flags
                if cell_flags:
                    row_flags.append(f"{col}:{'|'.join(cell_flags)}")
                continue

            # 4. Numeric + scientific + unit conversion + QC check
            dec, inline_u, raw_decimals = parse_number_and_unit(
                norm_val,
                strip_thousand_sep=strip_thousands,
                decimal_comma=decimal_comma,
                require_known_unit=(col not in unit_rules),
            )
            out_val = norm_val
            final_dec = dec

            if dec is not None:
                if col in unit_rules:
                    ucfg = unit_rules[col]
                    ucol = ucfg.get("unit_column")
                    row_u = orig_norm_map.get(ucol, "") if ucol else ""
                    hdr_u = units_by_header.get(col, "")
                    conv_dec, note, err = convert_unit_value(dec, inline_u, row_u, hdr_u, ucfg)
                    if err:
                        # Do NOT feed unconverted raw magnitude into target-unit QC bounds/capping/IQR/MAD!
                        final_dec = None
                        cell_flags.append(err)
                        col_stats[col]["qc_flags"][err] = col_stats[col]["qc_flags"].get(err, 0) + 1
                        row_qc_flags_by_col.setdefault(col, []).append(err)
                    else:
                        final_dec = conv_dec
                        prec = ucfg.get("precision_digits")
                        out_val = format_decimal(conv_dec, prec)
                        if ucol and bool(ucfg.get("update_unit_column", True)):
                            unit_col_updates.setdefault(ucol, []).append(str(ucfg.get("target_unit", "")))
                        if out_val != norm_val:
                            col_stats[col]["unit_conversions"] += 1
                            row_unit_conv_cols.add(col)
                            audit_events.append({
                                "source_row": r_idx,
                                "column": col,
                                "raw": raw_val,
                                "cleaned": out_val,
                                "action": "unit_conversion",
                                "rule": note,
                            })
                else:
                    is_sci = bool(re.search(r"[eE][+-]?\d+|[xX×\*]\s*10(?:\s*\^|\s*[+-]\d)", norm_val))
                    needs_num_fmt = (
                        not inline_u
                        and (
                            ("," in norm_val and (strip_thousands or decimal_comma))
                            or (is_sci and norm_sci)
                            or norm_val.startswith(("–", "—"))
                        )
                    )
                    if needs_num_fmt:
                        out_val = format_decimal(dec, raw_decimals)
                        if out_val != norm_val:
                            col_stats[col]["format_normalizations"] += 1
                            row_fmt_norm_cols.add(col)
                            audit_events.append({
                                "source_row": r_idx,
                                "column": col,
                                "raw": raw_val,
                                "cleaned": out_val,
                                "action": "numeric_format_normalized",
                                "rule": "format_rules.numeric_normalization",
                            })

                if final_dec is not None:
                    row_numeric_vals[col] = final_dec
            else:
                # Flag unexpected non-numeric text in columns governed by unit_conversions or numeric min/max QC
                expects_numeric = (col in unit_rules) or (
                    col in qc_rules and (qc_rules[col].get("min") is not None or qc_rules[col].get("max") is not None)
                )
                if expects_numeric and norm_val:
                    tag = "qc_non_numeric_value"
                    cell_flags.append(tag)
                    col_stats[col]["qc_flags"][tag] = col_stats[col]["qc_flags"].get(tag, 0) + 1
                    row_qc_flags_by_col.setdefault(col, []).append(tag)
                    audit_events.append({
                        "source_row": r_idx,
                        "column": col,
                        "raw": raw_val,
                        "cleaned": out_val,
                        "action": "qc_flag_only",
                        "rule": tag,
                    })

            # Apply per-column QC checks (categorical, regex, and numeric bounds)
            if col in qc_rules:
                qcfg = qc_rules[col]
                allowed_vals = qcfg.get("allowed_values")
                if allowed_vals is not None and out_val and out_val not in allowed_vals:
                    tag = "qc_invalid_category"
                    cell_flags.append(tag)
                    col_stats[col]["qc_flags"][tag] = col_stats[col]["qc_flags"].get(tag, 0) + 1
                    row_qc_flags_by_col.setdefault(col, []).append(tag)
                    audit_events.append({
                        "source_row": r_idx,
                        "column": col,
                        "raw": out_val,
                        "cleaned": out_val,
                        "action": "qc_flag_only",
                        "rule": f"{tag}; allowed={allowed_vals[:10]}",
                    })

                rx_pat = qcfg.get("regex")
                if rx_pat and out_val and not re.match(rx_pat, out_val):
                    tag = "qc_regex_mismatch"
                    cell_flags.append(tag)
                    col_stats[col]["qc_flags"][tag] = col_stats[col]["qc_flags"].get(tag, 0) + 1
                    row_qc_flags_by_col.setdefault(col, []).append(tag)
                    audit_events.append({
                        "source_row": r_idx,
                        "column": col,
                        "raw": out_val,
                        "cleaned": out_val,
                        "action": "qc_flag_only",
                        "rule": f"{tag}; pattern={rx_pat}",
                    })

                if final_dec is not None:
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
                        row_qc_flags_by_col.setdefault(col, []).append(violation)
                        pre_qc = out_val
                        applied_action = action
                        if action == "nullify_with_audit":
                            out_val = std_blank
                            row_numeric_vals.pop(col, None)
                            row_missing_sem[col] = "invalid_token"
                            col_stats[col]["missing_counts"]["invalid_token"] = col_stats[col]["missing_counts"].get("invalid_token", 0) + 1
                        elif action == "cap_with_audit":
                            capped: Optional[Decimal] = None
                            if violation == "qc_zero_disallowed":
                                if qmin is not None and Decimal(str(qmin)) > 0:
                                    capped = Decimal(str(qmin))
                                else:
                                    applied_action = "flag_only_zero_cap_skipped"
                                    cell_flags.append("qc_zero_cap_skipped_no_positive_min")
                                    col_stats[col]["qc_flags"]["qc_zero_cap_skipped_no_positive_min"] = (
                                        col_stats[col]["qc_flags"].get("qc_zero_cap_skipped_no_positive_min", 0) + 1
                                    )
                                    row_qc_flags_by_col.setdefault(col, []).append("qc_zero_cap_skipped_no_positive_min")
                            elif violation.startswith("qc_below_min") and qmin is not None:
                                capped = Decimal(str(qmin))
                            elif violation.startswith("qc_above_max") and qmax is not None:
                                capped = Decimal(str(qmax))
                            else:
                                applied_action = "flag_only_cap_bound_missing"

                            if capped is not None:
                                prec = (unit_rules.get(col) or {}).get("precision_digits")
                                out_val = format_decimal(capped, prec)
                                row_numeric_vals[col] = capped
                        audit_events.append({
                            "source_row": r_idx,
                            "column": col,
                            "raw": pre_qc,
                            "cleaned": out_val,
                            "action": f"qc_{applied_action}",
                            "rule": f"{violation}; {qcfg.get('reason', '')}".strip("; "),
                        })

            if preserve_zero and col in row_numeric_vals and row_numeric_vals[col] == 0:
                col_stats[col]["literal_zeros"] += 1
                row_zero_cols.add(col)

            row_dict[col] = out_val
            cell_flag_map[col] = cell_flags
            if cell_flags:
                row_flags.append(f"{col}:{'|'.join(cell_flags)}")

        # Sync unit_column values after all value columns finish conversion on this row
        for ucol, targets in unit_col_updates.items():
            if ucol in row_dict:
                uniq_targets = sorted(set(t for t in targets if t))
                if len(uniq_targets) == 1 and row_dict[ucol] != uniq_targets[0]:
                    old_u = row_dict[ucol]
                    row_dict[ucol] = uniq_targets[0]
                    col_stats[ucol]["unit_conversions"] += 1
                    row_unit_conv_cols.add(ucol)
                    audit_events.append({
                        "source_row": r_idx,
                        "column": ucol,
                        "raw": old_u,
                        "cleaned": uniq_targets[0],
                        "action": "unit_column_synced",
                        "rule": f"unit_column_update:{old_u}->{uniq_targets[0]}",
                    })

        processed_rows.append({
            "source_row": r_idx,
            "source_line": src_line,
            "data": row_dict,
            "flags": row_flags,
            "cell_flags": cell_flag_map,
            "missing_sem": row_missing_sem,
            "unit_conv_cols": row_unit_conv_cols,
            "fmt_norm_cols": row_fmt_norm_cols,
            "zero_cols": row_zero_cols,
            "qc_flags_by_col": row_qc_flags_by_col,
            "numeric_vals": row_numeric_vals,
        })

    # 5. Duplicate & near-duplicate detection / resolution
    raw_key_cols = dup_cfg.get("key_columns") or rules.get("primary_keys") or []
    if raw_key_cols == ["*"]:
        key_cols = list(headers)
    else:
        key_cols = [c for c in raw_key_cols if c in headers]
    if "normalize" in dup_cfg and dup_cfg["normalize"] is not None:
        norm_modes: List[str] = list(dup_cfg["normalize"])
    else:
        norm_modes = ["strip", "lower", "collapse_spaces", "nfkc"]
    dup_action = dup_cfg.get("action", "deduplicate")
    tie_breaker = dup_cfg.get("tie_breaker", "keep_most_complete")
    on_conflict = dup_cfg.get("on_conflict", "apply_tie_breaker")
    ts_col = dup_cfg.get("timestamp_column")

    duplicate_groups: List[Dict[str, Any]] = []
    dropped_source_rows = set()

    if key_cols:
        buckets: Dict[Tuple[str, ...], List[Dict[str, Any]]] = {}
        for item in processed_rows:
            k_tuple = tuple(normalize_dup_token(item["data"].get(k, ""), norm_modes) for k in key_cols)
            if not any(k_tuple):
                item["flags"].append("blank_primary_key")
                continue
            if raw_key_cols != ["*"] and any(not part for part in k_tuple):
                # Never silently merge unrelated rows sharing a partial-blank composite primary key!
                item["flags"].append("missing_primary_key_component")
                continue
            buckets.setdefault(k_tuple, []).append(item)

        for k_tuple, grp in buckets.items():
            if len(grp) <= 1:
                continue
            conflict_cols: List[str] = []
            conflict_details: Dict[str, List[Dict[str, Any]]] = {}
            for h in headers:
                if h in key_cols:
                    continue
                vals = {x["data"].get(h, "") for x in grp}
                if len(vals) > 1:
                    conflict_cols.append(h)
                    conflict_details[h] = [
                        {"source_row": x["source_row"], "value": x["data"].get(h, "")} for x in grp
                    ]

            if tie_breaker == "keep_first":
                winner = grp[0]
            elif tie_breaker == "keep_last":
                winner = grp[-1]
            elif tie_breaker == "keep_latest_timestamp" and ts_col and ts_col in headers:
                winner = max(grp, key=lambda x: (x["data"].get(ts_col, ""), -x["source_row"]))
            else:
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
            should_drop = (
                dup_action == "deduplicate"
                and tie_breaker != "flag_conflict"
                and not (conflict_cols and on_conflict == "keep_all_and_flag")
            )
            if should_drop:
                dropped_source_rows.update(dropped_ids)
                if conflict_cols:
                    winner["flags"].append(f"duplicate_value_conflict(cols={','.join(conflict_cols)})")
                for l in losers:
                    l["flags"].append(f"duplicate_dropped_in_favor_of_row_{winner['source_row']}")
                    dropped_rows.append({
                        "source_row": l["source_row"],
                        "source_line": l["source_line"],
                        "reason": f"duplicate_of_row_{winner['source_row']}",
                        "key": dict(zip(key_cols, k_tuple)),
                    })
            else:
                tag = "duplicate_conflict_kept_all" if conflict_cols else "duplicate_flagged_kept"
                for x in grp:
                    x["flags"].append(tag)

            duplicate_groups.append({
                "normalized_key": dict(zip(key_cols, k_tuple)),
                "source_rows": [x["source_row"] for x in grp],
                "kept_source_row": winner["source_row"] if should_drop else None,
                "dropped_source_rows": dropped_ids if should_drop else [],
                "conflict_columns": conflict_cols,
                "conflict_details": conflict_details,
                "tie_breaker": tie_breaker,
                "on_conflict": on_conflict,
                "action": dup_action if should_drop else "flag_only",
            })

    final_rows = [x for x in processed_rows if x["source_row"] not in dropped_source_rows]

    # Run opt-in distribution QC (iqr/mad) POST-deduplication so duplicate rows never bias quartiles/MAD
    for col, qcfg in qc_rules.items():
        if col in headers and isinstance(qcfg, dict):
            _run_distribution_qc(final_rows, col, qcfg, col_stats, audit_events)

    # Recompute exact post-dedup column stats on final_rows so report matches output CSV 100%
    post_col_stats: Dict[str, Dict[str, Any]] = {h: _new_col_stat() for h in headers}
    for item in final_rows:
        for h in headers:
            if h in item["missing_sem"]:
                sem = item["missing_sem"][h]
                post_col_stats[h]["missing_counts"][sem] = post_col_stats[h]["missing_counts"].get(sem, 0) + 1
            if h in item["unit_conv_cols"]:
                post_col_stats[h]["unit_conversions"] += 1
            if h in item["fmt_norm_cols"]:
                post_col_stats[h]["format_normalizations"] += 1
            if h in item["zero_cols"]:
                post_col_stats[h]["literal_zeros"] += 1
            for qf in item["qc_flags_by_col"].get(h, []):
                post_col_stats[h]["qc_flags"][qf] = post_col_stats[h]["qc_flags"].get(qf, 0) + 1

    req_order = rules.get("output_column_order")
    if isinstance(req_order, list) and req_order:
        out_headers = [c for c in req_order if c in headers] + [c for c in headers if c not in req_order]
    else:
        out_headers = list(headers)

    primary_headers: List[str] = []
    for h in out_headers:
        primary_headers.append(h)
        if emit_flag_columns:
            primary_headers.append(f"{h}{flag_col_suffix}")

    raw_out_path = rules.get("output_path")
    if raw_out_path:
        cand_out = Path(raw_out_path)
        out_csv_path = cand_out if cand_out.is_absolute() else (out_dir / cand_out)
    else:
        out_csv_path = out_dir / f"{prefix}cleaned_table.csv"
    out_csv_path.parent.mkdir(parents=True, exist_ok=True)
    with out_csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=primary_headers)
        writer.writeheader()
        for item in final_rows:
            row_out: Dict[str, Any] = {}
            for h in out_headers:
                row_out[h] = item["data"].get(h, "")
                if emit_flag_columns:
                    row_out[f"{h}{flag_col_suffix}"] = "|".join(item["cell_flags"].get(h, []))
            writer.writerow(row_out)

    flagged_csv_path = out_dir / f"{prefix}cleaned_table_with_flags.csv"
    flag_headers = ["_source_row", "_source_line"] + out_headers + ["_qc_flags"]
    with flagged_csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=flag_headers)
        writer.writeheader()
        for item in final_rows:
            rec = {
                "_source_row": item["source_row"],
                "_source_line": item["source_line"],
                **{h: item["data"].get(h, "") for h in out_headers},
                "_qc_flags": "; ".join(item["flags"]),
            }
            writer.writerow(rec)

    audit_jsonl_path = work_dir / f"{prefix}cell_audit.jsonl"
    audit_lines = [json.dumps(ev, ensure_ascii=False) for ev in audit_events]
    atomic_write_text(audit_jsonl_path, ("\n".join(audit_lines) + "\n") if audit_lines else "")

    atomic_write_json(work_dir / f"{prefix}duplicate_groups.json", duplicate_groups)
    mapping_tables = {
        "source_encoding": table["encoding"],
        "target_encoding": "utf-8",
        "source_delimiter": table["delimiter"],
        "target_delimiter": ",",
        "column_renames": col_renames,
        "units_row_extracted": units_by_header,
        "missing_token_semantics": base_token_map,
        "column_missing_overrides": col_token_overrides,
        "unit_conversions": unit_rules,
        "qc_rules": qc_rules,
    }
    atomic_write_json(out_dir / f"{prefix}cleaning_mapping_tables.json", mapping_tables)
    atomic_write_json(out_dir / f"{prefix}cleaning_rules_applied.json", rules)

    action_counts: Dict[str, int] = {}
    for ev in audit_events:
        act = str(ev.get("action") or "unknown")
        action_counts[act] = action_counts.get(act, 0) + 1

    summary = {
        "case_id": rules.get("case_id"),
        "tag": args.tag.strip(),
        "source_file": str(src_path),
        "source_encoding": table["encoding"],
        "source_delimiter": table["delimiter"],
        "input_rows": len(table["rows"]),
        "footer_rows_dropped": sum(1 for d in dropped_rows if str(d.get("reason", "")).startswith("footer_pattern:")),
        "output_rows": len(final_rows),
        "dropped_duplicate_rows": len(dropped_source_rows),
        "duplicate_group_count": len(duplicate_groups),
        "cell_audit_events": len(audit_events),
        "action_counts": action_counts,
        "headers": primary_headers,
        "base_headers": out_headers,
        "emit_flag_columns": emit_flag_columns,
        "flag_column_suffix": flag_col_suffix,
        "skipped_preamble_rows": table.get("skipped_preamble_rows") or [],
        "ragged_rows": table["ragged_rows"][:100],
        "ragged_rows_total": len(table["ragged_rows"]),
        "source_warnings": table["warnings"][:50],
        "rule_warnings": rule_warnings,
        "unmatched_rule_columns": unmatched_rule_columns,
        "dropped_rows": dropped_rows[:200],
        "dropped_rows_total": len(dropped_rows),
        "column_stats": col_stats,
        "post_dedup_column_stats": post_col_stats,
        "output_csv": str(out_csv_path),
        "flagged_csv": str(flagged_csv_path),
        "mapping_tables_json": str(out_dir / f"{prefix}cleaning_mapping_tables.json"),
        "rules_applied_json": str(out_dir / f"{prefix}cleaning_rules_applied.json"),
        "cell_audit_jsonl": str(audit_jsonl_path),
        "duplicate_groups_json": str(work_dir / f"{prefix}duplicate_groups.json"),
    }
    atomic_write_json(work_dir / f"{prefix}cleaning_summary.json", summary)

    print(
        f"Cleaned {src_path.name}: in_rows={len(table['rows'])} -> out_rows={len(final_rows)}, "
        f"dup_groups={len(duplicate_groups)}, dropped_dups={len(dropped_source_rows)}, cell_events={len(audit_events)}"
    )
    if unmatched_rule_columns:
        print(f"  WARN unmatched_rule_columns (must use post-rename names): {unmatched_rule_columns[:10]}")
    if rule_warnings:
        print(f"  WARN rule_warnings: {rule_warnings[:10]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
