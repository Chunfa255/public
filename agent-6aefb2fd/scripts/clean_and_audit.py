#!/usr/bin/env python3
"""Auditable, reversible scientific data cleaning and provenance logger.

Reads a CSV/TSV/Excel or read-only SQLite table/query, applies explicit declarative rules
(or conservative flag-only defaults), never mutates raw inputs, never silently zero-fills
missing/censored values, and writes cleaned data plus a field-level cleaning audit JSON.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import decimal
import hashlib
import json
import math
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import quote

sys.dont_write_bytecode = True

import numpy as np
import pandas as pd

DEFAULT_MISSING_TOKENS = {
    "",
    "na",
    "n/a",
    "nan",
    "null",
    "none",
    "missing",
    "unknown",
    "-999",
    "-9999",
    "9999",
    "99999",
    ".",
    "-",
    "--",
}
CENSORED_RE = re.compile(r"^(?:<|<=|≤)\s*\d+(?:\.\d+)?$|^nd$|^n\.d\.$|^blq$|^bdl$|^<\s*lod$|^<\s*loq$", re.I)
UNICODE_MINUS_TRANS = str.maketrans({"\u2212": "-", "\u2013": "-", "\u2014": "-", "\uff0d": "-"})
THOUSANDS_RE = re.compile(r"^[-+]?[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?$")
EU_COMMA_DEC_RE = re.compile(r"^[-+]?\d+,\d+$")
UNIT_VALUE_RE = re.compile(
    r"^\s*([-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?)(\s*)([A-Za-z%°µμΩ/][A-Za-z0-9%°µμΩ/^._-]{0,14})\s*$"
)
KNOWN_COMPACT_UNITS = {
    "%", "°c", "°f", "c", "f", "k", "mg", "ug", "µg", "μg", "ng", "pg", "kg", "g",
    "ml", "ul", "µl", "μl", "dl", "l", "mm", "cm", "km", "nm", "um", "µm", "μm", "m",
    "ms", "us", "µs", "ns", "min", "hr", "hrs", "h", "s", "d", "day", "days",
    "mpa", "kpa", "gpa", "pa", "bar", "mbar", "atm", "psi", "torr",
    "mol", "mmol", "umol", "µmol", "mm", "um", "µm", "nm", "ppm", "ppb", "wt%", "vol%",
    "hz", "khz", "mhz", "ghz", "v", "mv", "kv", "ma", "ua", "w", "mw", "kw", "j", "kj", "mj", "ev", "kev", "mev", "ohm", "ω",
}


QC_COL_SUFFIXES = ("__censored_raw", "__unit", "__outlier_flag", "__raw_orig_unit", "__imputed_flag")
QC_EXACT_NAMES = {"__duplicate_flag"}
KNOWN_RULE_KEYS = {
    "column_rename",
    "group_cols",
    "id_cols",
    "preserve_tokens_cols",
    "blank_group_missing_tokens",
    "blank_none_in_text_cols",
    "missing_tokens",
    "type_casts",
    "unit_conversions",
    "missing_strategy",
    "dedup_keys",
    "dedup_keep",
    "dedup_normalize_text",
    "outlier_rules",
}
SQL_WRITE_KEYWORDS_RE = re.compile(
    r"\b(?:INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|ATTACH|DETACH|VACUUM|REINDEX|PRAGMA)\b",
    re.I,
)


def is_qc_column_name(col: str) -> bool:
    return col in QC_EXACT_NAMES or col.endswith(QC_COL_SUFFIXES)


def is_scalar_na(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, (list, dict, tuple, set, np.ndarray)):
        return False
    try:
        res = pd.isna(val)
        return bool(res) if isinstance(res, (bool, np.bool_)) else False
    except Exception:
        return False


def scalar_to_str(val: Any) -> str:
    if is_scalar_na(val):
        return ""
    if isinstance(val, (list, dict)):
        return json.dumps(sanitize_json(val), ensure_ascii=False)
    return str(val).strip()


def deduplicate_columns(df: pd.DataFrame, warnings: List[str], context: str) -> pd.DataFrame:
    if not df.columns.duplicated().any():
        return df
    seen: Dict[str, int] = {}
    new_cols: List[str] = []
    dups: List[str] = []
    for c in df.columns:
        name = str(c)
        cnt = seen.get(name, 0) + 1
        seen[name] = cnt
        if cnt == 1:
            new_cols.append(name)
        else:
            new_name = f"{name}__dup{cnt}"
            while new_name in seen:
                cnt += 1
                new_name = f"{name}__dup{cnt}"
            seen[new_name] = 1
            new_cols.append(new_name)
            dups.append(f"{name}->{new_name}")
    df = df.copy()
    df.columns = new_cols
    warnings.append(f"Deduplicated colliding column names ({context}): {dups[:10]}")
    return df


def sanitize_json(obj: Any) -> Any:
    """Recursively convert numpy/pandas/NaN/Inf/bytes into strict RFC 8259 JSON values."""
    if isinstance(obj, dict):
        return {str(k): sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_json(v) for v in obj]
    if isinstance(obj, np.ndarray):
        return [sanitize_json(v) for v in obj.tolist()]
    if obj is pd.NA or obj is pd.NaT:
        return None
    if isinstance(obj, (pd.Timestamp, datetime.datetime, datetime.date)):
        return obj.isoformat()
    if isinstance(obj, decimal.Decimal):
        f = float(obj)
        return f if math.isfinite(f) else None
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        f = float(obj)
        return f if math.isfinite(f) else None
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, (bytes, bytearray, memoryview)):
        return f"<BLOB:{len(obj)} bytes>"
    return obj


def _strip_sql_literals_and_comments(sql: str) -> str:
    """Strip single/double-quoted literals and -- / /* */ comments accurately in one scan."""
    out: List[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            out.append(" ")
        elif ch == "/" and i + 1 < n and sql[i + 1] == "*":
            i += 2
            while i + 1 < n and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            i += 2
            out.append(" ")
        elif ch in ("'", '"'):
            quote_ch = ch
            i += 1
            while i < n:
                if sql[i] == quote_ch:
                    if i + 1 < n and sql[i + 1] == quote_ch:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            out.append(" '' ")
        else:
            out.append(ch)
            i += 1
    return "".join(out).strip()


def validate_readonly_sql(sql: str) -> None:
    cleaned = _strip_sql_literals_and_comments(sql)
    body = cleaned.rstrip(";").strip()
    if ";" in body:
        raise ValueError("Only single-statement read-only SELECT/WITH SQL queries are permitted.")
    upper = body.lstrip("(").upper()
    if not (upper.startswith("SELECT") or upper.startswith("WITH")):
        raise ValueError("Only read-only SELECT/WITH SQL queries are permitted.")
    if SQL_WRITE_KEYWORDS_RE.search(body):
        raise ValueError("Rejected SQL containing non-read-only keyword.")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_source(
    input_path: Path,
    table: Optional[str] = None,
    sql: Optional[str] = None,
    sheet: Optional[str] = None,
    delimiter: Optional[str] = None,
) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    meta: Dict[str, Any] = {
        "source_path": str(input_path),
        "raw_sha256": sha256_file(input_path),
    }
    suf = input_path.suffix.lower()

    if suf in (".sqlite", ".sqlite3", ".db"):
        if input_path.stat().st_size == 0:
            raise ValueError("SQLite database file is 0 bytes.")
        encoded_path = quote(input_path.resolve().as_posix(), safe="/:")
        conn = None
        last_exc: Optional[Exception] = None
        for uri in (f"file:{encoded_path}?mode=ro", f"file:{encoded_path}?mode=ro&immutable=1"):
            try:
                cand = sqlite3.connect(uri, uri=True)
                cand.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
                conn = cand
                if "immutable=1" in uri:
                    meta["sqlite_read_mode"] = "ro_immutable_fallback"
                break
            except Exception as exc:
                last_exc = exc
                try:
                    cand.close()  # type: ignore[name-defined]
                except Exception:
                    pass
        if conn is None:
            raise ValueError(f"Unable to open SQLite database read-only: {last_exc}")
        try:
            if sql:
                validate_readonly_sql(sql)
                df = pd.read_sql_query(sql, conn)
                meta["sql_query"] = sql
            elif table:
                qname = '"' + table.replace('"', '""') + '"'
                df = pd.read_sql_query(f"SELECT * FROM {qname}", conn)
                meta["sqlite_table"] = table
            else:
                cur = conn.cursor()
                cur.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
                )
                tables = [r[0] for r in cur.fetchall()]
                if not tables:
                    raise ValueError("SQLite database contains no user tables.")
                qname = '"' + tables[0].replace('"', '""') + '"'
                df = pd.read_sql_query(f"SELECT * FROM {qname}", conn)
                meta["sqlite_table"] = tables[0]
                meta["note"] = f"Defaulted to first table '{tables[0]}' among {tables}"
        finally:
            conn.close()
        return df, meta

    if suf in (".xlsx", ".xls"):
        df = pd.read_excel(input_path, sheet_name=sheet or 0, dtype=str, keep_default_na=False)
        meta["excel_sheet"] = sheet or 0
        return df, meta

    if suf in (".jsonl", ".ndjson"):
        if input_path.stat().st_size == 0:
            meta["encoding"] = "utf-8"
            return pd.DataFrame(), meta
        raw_bytes = input_path.read_bytes()
        used_enc = "utf-8-sig"
        for enc in ("utf-8-sig", "utf-8", "gb18030", "cp1252", "latin1"):
            try:
                txt = raw_bytes.decode(enc)
                used_enc = enc
                break
            except UnicodeDecodeError:
                continue
        else:
            txt = raw_bytes.decode("latin1", errors="replace")
            used_enc = "latin1"
        records = [json.loads(ln) for ln in txt.splitlines() if ln.strip()]
        df = pd.DataFrame(records)
        meta["encoding"] = used_enc
        return df, meta

    if suf == ".json":
        raw_bytes = input_path.read_bytes()
        used_enc = "utf-8-sig"
        for enc in ("utf-8-sig", "utf-8", "gb18030", "cp1252", "latin1"):
            try:
                txt = raw_bytes.decode(enc)
                used_enc = enc
                break
            except UnicodeDecodeError:
                continue
        else:
            txt = raw_bytes.decode("latin1", errors="replace")
            used_enc = "latin1"
        parsed = json.loads(txt)
        if isinstance(parsed, list):
            df = pd.DataFrame(parsed)
        elif isinstance(parsed, dict):
            # Unwrap common wrapper objects like {"metadata": {...}, "data": [{...}, ...]}
            unwrapped = None
            for wkey in ("data", "records", "rows", "items", "results"):
                wval = parsed.get(wkey)
                if isinstance(wval, list) and (not wval or isinstance(wval[0], dict)):
                    unwrapped = wval
                    meta["json_unwrapped_key"] = wkey
                    break
            if unwrapped is not None:
                df = pd.DataFrame(unwrapped)
            elif parsed and all(isinstance(v, list) for v in parsed.values()):
                df = pd.DataFrame(parsed)
            else:
                df = pd.DataFrame([parsed])
        else:
            raise ValueError(f"Unsupported JSON root type for tabular cleaning: {type(parsed).__name__}")
        meta["encoding"] = used_enc
        return df, meta

    # CSV / TSV
    if input_path.stat().st_size == 0:
        meta["encoding"] = "utf-8"
        meta["delimiter"] = delimiter or ","
        return pd.DataFrame(), meta

    raw_bytes = input_path.read_bytes()
    used_enc = "utf-8"
    decoded_sample = ""
    for enc in ("utf-8-sig", "utf-8", "gb18030", "cp1252", "latin1"):
        try:
            full_txt = raw_bytes.decode(enc)
            decoded_sample = full_txt[:131072]
            used_enc = enc
            break
        except UnicodeDecodeError:
            continue
    if not decoded_sample:
        decoded_sample = raw_bytes[:131072].decode(used_enc, errors="replace")

    if delimiter:
        sep = delimiter
    elif suf == ".tsv":
        sep = "\t"
    else:
        sample_lines = [ln for ln in decoded_sample.splitlines() if ln.strip()][:20]
        sep = ","
        if sample_lines:
            try:
                sep = csv.Sniffer().sniff("\n".join(sample_lines), delimiters=",\t;|").delimiter
            except Exception:
                first_ln = sample_lines[0]
                counts = {d: first_ln.count(d) for d in (",", "\t", ";", "|")}
                best = max(counts, key=counts.get)
                sep = best if counts[best] > 0 else ","
    try:
        df = pd.read_csv(
            input_path,
            sep=sep,
            encoding=used_enc,
            dtype=str,
            keep_default_na=False,
        )
    except pd.errors.EmptyDataError:
        df = pd.DataFrame()
    meta["encoding"] = used_enc
    meta["delimiter"] = sep
    return df, meta


def normalize_numeric_strings(series: pd.Series) -> Tuple[pd.Series, Dict[str, int]]:
    """Normalize Unicode minus, thousands separators, and column-consistent EU comma decimals."""
    stats_norm: Dict[str, int] = {"unicode_minus": 0, "thousands_sep": 0, "eu_comma_decimal": 0}
    non_null = series.dropna()
    if len(non_null) == 0:
        return series, stats_norm

    str_vals = [scalar_to_str(v) for v in non_null]
    has_dot_decimal = any(re.match(r"^[-+]?\d+(?:,\d{3})*\.\d+$", v.translate(UNICODE_MINUS_TRANS)) for v in str_vals)
    # Detect unambiguous EU comma decimals (e.g., 1,25 / 12,45 / 0,5) that cannot be 3-digit English thousands
    unambiguous_eu = sum(
        1
        for v in str_vals
        if EU_COMMA_DEC_RE.match(v.translate(UNICODE_MINUS_TRANS)) and not THOUSANDS_RE.match(v.translate(UNICODE_MINUS_TRANS))
    )
    allow_eu_comma = (unambiguous_eu > 0) and (not has_dot_decimal)

    out_vals: List[Any] = []
    for raw in series:
        if is_scalar_na(raw):
            out_vals.append(np.nan)
            continue
        s = scalar_to_str(raw)
        s_minus = s.translate(UNICODE_MINUS_TRANS)
        if s_minus != s:
            stats_norm["unicode_minus"] += 1
            s = s_minus
        if allow_eu_comma and EU_COMMA_DEC_RE.match(s):
            s = s.replace(",", ".")
            stats_norm["eu_comma_decimal"] += 1
        elif THOUSANDS_RE.match(s):
            s = s.replace(",", "")
            stats_norm["thousands_sep"] += 1
        out_vals.append(s)

    return pd.Series(out_vals, index=series.index), stats_norm


def try_numeric_series(series: pd.Series) -> Tuple[pd.Series, int, int, Dict[str, int]]:
    """Attempt numeric conversion on non-null values with scientific format normalization."""
    non_null = series.dropna()
    empty_norm = {"unicode_minus": 0, "thousands_sep": 0, "eu_comma_decimal": 0}
    if len(non_null) == 0:
        return pd.to_numeric(series, errors="coerce"), 0, 0, empty_norm
    norm_s, norm_stats = normalize_numeric_strings(series)
    num = pd.to_numeric(norm_s, errors="coerce")
    # Reject +/-inf strings as invalid numeric coercions
    inf_mask = num.notna() & (~np.isfinite(num.to_numpy(dtype=float, na_value=np.nan)))
    if inf_mask.any():
        num = num.mask(inf_mask, np.nan)
    n_ok = int(num.notna().sum())
    n_fail = int(len(non_null) - n_ok)
    return num, n_ok, n_fail, norm_stats


def detect_embedded_units(series: pd.Series) -> Optional[Dict[str, Any]]:
    """Detect whether a column holds numeric values with attached unit strings (e.g., '12.5 mg', '500 ug')."""
    non_null = series.dropna()
    if len(non_null) == 0:
        return None
    norm_s, _ = normalize_numeric_strings(series)
    nums: List[Any] = []
    units: List[str] = []
    unit_counts: Dict[str, int] = {}
    n_with_unit = 0
    n_plain_num = 0
    n_other = 0
    for val in norm_s:
        if pd.isna(val):
            nums.append(np.nan)
            units.append("")
            continue
        sv = str(val).strip()
        m = UNIT_VALUE_RE.match(sv)
        if m:
            num_tok, sep_space, unit_tok = m.group(1), m.group(2), m.group(3).strip()
            has_sep = len(sep_space) > 0
            u_low = unit_tok.lower()
            is_plausible_unit = has_sep or ("/" in unit_tok) or ("°" in unit_tok) or ("%" in unit_tok) or (u_low in KNOWN_COMPACT_UNITS)
            if is_plausible_unit:
                fv = float(num_tok)
                if math.isfinite(fv):
                    nums.append(fv)
                    units.append(unit_tok)
                    unit_counts[unit_tok] = unit_counts.get(unit_tok, 0) + 1
                    n_with_unit += 1
                    continue
        try:
            fv = float(sv)
            if math.isfinite(fv):
                nums.append(fv)
                units.append("")
                n_plain_num += 1
                continue
        except ValueError:
            pass
        nums.append(np.nan)
        units.append("")
        n_other += 1

    # Require unit-bearing tokens and predominantly numeric+unit structure (>= 60% of non-null)
    if n_with_unit == 0 or (n_with_unit + n_plain_num) < max(1, int(0.6 * len(non_null))):
        return None
    distinct_units = list(unit_counts.keys())
    return {
        "n_with_unit": n_with_unit,
        "n_plain_numeric": n_plain_num,
        "n_unparsed": n_other,
        "unit_counts": unit_counts,
        "distinct_units": distinct_units,
        "is_mixed": len(distinct_units) > 1 or (len(distinct_units) == 1 and n_plain_num > 0 and n_with_unit < len(non_null) and n_plain_num > 0),
        "strictly_mixed_units": len(distinct_units) > 1,
        "parsed_numeric": pd.Series(nums, index=series.index, dtype=float),
        "parsed_units": pd.Series(units, index=series.index, dtype=object),
    }


def compute_mad_outliers(s: pd.Series, k: float = 3.5) -> Tuple[pd.Series, Dict[str, Any]]:
    valid = s.dropna()
    if len(valid) < 4:
        return pd.Series(False, index=s.index), {"method": "mad", "k": k, "status": "insufficient_n"}
    med = float(np.median(valid))
    mad = float(np.median(np.abs(valid - med)))
    if mad == 0.0:
        return pd.Series(False, index=s.index), {"method": "mad", "k": k, "median": med, "mad": 0.0, "status": "zero_mad"}
    half_width = k * mad / 0.6745
    lo, hi = med - half_width, med + half_width
    mod_z = 0.6745 * (s - med) / mad
    mask = mod_z.abs() > k
    return mask.fillna(False), {"method": "mad", "k": k, "median": med, "mad": mad, "lower": lo, "upper": hi}


def compute_iqr_outliers(s: pd.Series, k: float = 1.5) -> Tuple[pd.Series, Dict[str, Any]]:
    valid = s.dropna()
    if len(valid) < 4:
        return pd.Series(False, index=s.index), {"method": "iqr", "k": k, "status": "insufficient_n"}
    q1 = float(np.percentile(valid, 25))
    q3 = float(np.percentile(valid, 75))
    iqr = q3 - q1
    if iqr == 0.0:
        return pd.Series(False, index=s.index), {"method": "iqr", "k": k, "q1": q1, "q3": q3, "iqr": 0.0, "status": "zero_iqr"}
    lo, hi = q1 - k * iqr, q3 + k * iqr
    mask = (s < lo) | (s > hi)
    return mask.fillna(False), {"method": "iqr", "k": k, "q1": q1, "q3": q3, "iqr": iqr, "lower": lo, "upper": hi}


def main() -> int:
    parser = argparse.ArgumentParser(description="Auditable scientific data cleaning.")
    parser.add_argument("--input", required=True, help="Raw input file (CSV/TSV/Excel/JSON/JSONL/SQLite)")
    parser.add_argument("--table", default=None, help="SQLite table name (optional)")
    parser.add_argument("--sql", default=None, help="Read-only SQLite SELECT query (optional)")
    parser.add_argument("--sheet", default=None, help="Excel sheet name (optional)")
    parser.add_argument("--delimiter", default=None, help="Explicit delimiter for delimited text")
    parser.add_argument("--rules", default=None, help="Optional JSON rules file")
    parser.add_argument("--group-cols", default=None, help="Comma-separated group columns whose literal labels (e.g. None/NA/ND) are preserved")
    parser.add_argument("--id-cols", default=None, help="Comma-separated ID columns preserved verbatim without numeric coercion")
    parser.add_argument("--preserve-tokens-cols", default=None, help="Additional comma-separated columns exempt from missing-token/unit coercion")
    parser.add_argument(
        "--blank-group-missing-tokens",
        action="store_true",
        help="Opt-in: convert NA/None/ND tokens inside group columns to missing instead of preserving them",
    )
    parser.add_argument("--out-data", default="/app/work/cleaned_data.csv", help="Cleaned CSV output path")
    parser.add_argument("--out-audit", default="/app/work/cleaning_audit.json", help="Cleaning audit JSON output path")
    args = parser.parse_args()

    in_path = Path(args.input)
    out_data = Path(args.out_data)
    out_audit = Path(args.out_audit)
    out_data.parent.mkdir(parents=True, exist_ok=True)
    out_audit.parent.mkdir(parents=True, exist_ok=True)

    rules: Dict[str, Any] = {}
    warnings: List[str] = []
    if args.rules:
        try:
            parsed_rules = json.loads(Path(args.rules).read_text(encoding="utf-8-sig"))
            if not isinstance(parsed_rules, dict):
                raise ValueError(f"Rules JSON must be an object, got {type(parsed_rules).__name__}.")
            rules = parsed_rules
        except Exception as exc:
            audit = {
                "status": "rules_error",
                "input": str(in_path),
                "rules_path": str(args.rules),
                "error": str(exc),
                "warnings": [f"Failed to load rules JSON: {exc}"],
            }
            out_audit.write_text(json.dumps(sanitize_json(audit), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
            print(f"[clean_and_audit] ERROR loading rules {args.rules}: {exc}")
            return 0
        unknown_keys = sorted(set(rules.keys()) - KNOWN_RULE_KEYS)
        if unknown_keys:
            warnings.append(f"Unknown top-level key(s) in cleaning rules (ignored): {unknown_keys}")
    try:
        df, source_meta = load_source(
            in_path, table=args.table, sql=args.sql, sheet=args.sheet, delimiter=args.delimiter
        )
    except Exception as exc:
        audit = {
            "status": "load_error",
            "input": str(in_path),
            "error": str(exc),
            "warnings": [f"Failed to load input: {exc}"],
        }
        out_audit.write_text(json.dumps(sanitize_json(audit), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        print(f"[clean_and_audit] ERROR loading {in_path}: {exc}")
        return 0

    raw_shape = [int(df.shape[0]), int(df.shape[1])]
    if df.empty:
        df.to_csv(out_data, index=False, encoding="utf-8")
        audit = {
            "status": "empty_input",
            "source": source_meta,
            "raw_shape": raw_shape,
            "cleaned_shape": raw_shape,
            "warnings": ["Input table has 0 rows; nothing to clean."],
        }
        out_audit.write_text(json.dumps(sanitize_json(audit), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        print(f"[clean_and_audit] empty input ({raw_shape}); wrote {out_audit}")
        return 0

    # Preserve original row index for traceability & deduplicate colliding headers
    df = df.copy()
    df.columns = [str(c).strip() for c in df.columns]
    df = deduplicate_columns(df, warnings, "raw_input")
    raw_columns = list(df.columns)

    # 1. Column rename (explicit mapping)
    rename_map = rules.get("column_rename") or {}
    applied_renames = {k: v for k, v in rename_map.items() if k in df.columns}
    if applied_renames:
        df = df.rename(columns=applied_renames)
        df = deduplicate_columns(df, warnings, "post_column_rename")
    missing_rename_keys = [k for k in rename_map if k not in raw_columns]
    if missing_rename_keys:
        warnings.append(f"Rename keys not found in raw columns: {missing_rename_keys}")

    def _parse_col_list_ordered(cli_val: Optional[str], rule_key: str) -> List[str]:
        cols_list: List[str] = []
        if cli_val:
            cols_list.extend(c.strip() for c in cli_val.split(",") if c.strip())
        rv = rules.get(rule_key)
        if isinstance(rv, list):
            cols_list.extend(str(c).strip() for c in rv if str(c).strip())
        elif isinstance(rv, str) and rv.strip():
            cols_list.extend(c.strip() for c in rv.split(",") if c.strip())
        mapped = [applied_renames.get(c, c) for c in cols_list]
        return list(dict.fromkeys(mapped))

    group_cols = set(_parse_col_list_ordered(args.group_cols, "group_cols"))
    id_cols = set(_parse_col_list_ordered(args.id_cols, "id_cols"))
    preserve_cols = set(_parse_col_list_ordered(args.preserve_tokens_cols, "preserve_tokens_cols"))
    dedup_key_list = _parse_col_list_ordered(None, "dedup_keys")
    dedup_key_cols = set(dedup_key_list)
    blank_group_missing = bool(args.blank_group_missing_tokens or rules.get("blank_group_missing_tokens", False))
    protected_label_cols = id_cols | preserve_cols | dedup_key_cols | (set() if blank_group_missing else group_cols)
    no_coerce_cols = id_cols | group_cols | preserve_cols | dedup_key_cols

    # 2. Missing value & censored/LOD classification (never silently coerce to 0; skip pre-existing QC columns on 2nd pass)
    extra_missing = {str(x).strip().lower() for x in (rules.get("missing_tokens") or [])}
    missing_tokens = DEFAULT_MISSING_TOKENS | extra_missing
    blank_none_in_text = bool(rules.get("blank_none_in_text_cols", False))
    missing_summary: Dict[str, Any] = {}
    qc_flag_cols: List[str] = [c for c in df.columns if is_qc_column_name(c)]

    for col in list(df.columns):
        if col in qc_flag_cols:
            continue
        s_raw = df[col]
        # Convert to stripped string representation for token inspection (safe for nested JSON lists/dicts)
        s_str = s_raw.apply(scalar_to_str)
        n_true_null = int(sum(1 for x in s_raw if is_scalar_na(x)))
        sentinel_hits: Dict[str, int] = {}
        censored_indices: List[int] = []
        censored_values: Dict[str, int] = {}
        preserved_tokens: Dict[str, int] = {}
        cleaned_vals: List[Any] = []

        is_protected = col in protected_label_cols
        # Check if an unprotected column is purely categorical/text (0 numeric-like values)
        col_has_numeric = False
        if not is_protected:
            for v in s_str:
                if not v or v.lower() in missing_tokens or CENSORED_RE.match(v):
                    continue
                v_norm = v.translate(UNICODE_MINUS_TRANS)
                if THOUSANDS_RE.match(v_norm):
                    v_norm = v_norm.replace(",", "")
                elif EU_COMMA_DEC_RE.match(v_norm):
                    v_norm = v_norm.replace(",", ".")
                try:
                    fv = float(v_norm)
                    if math.isfinite(fv):
                        col_has_numeric = True
                        break
                except ValueError:
                    um = UNIT_VALUE_RE.match(v_norm)
                    if um:
                        sep_sp, u_tok = um.group(2), um.group(3).strip()
                        if len(sep_sp) > 0 or ("/" in u_tok) or ("°" in u_tok) or ("%" in u_tok) or (u_tok.lower() in KNOWN_COMPACT_UNITS):
                            col_has_numeric = True
                            break

        for idx, val in enumerate(s_str):
            low = val.lower()
            if is_scalar_na(s_raw.iloc[idx]):
                cleaned_vals.append(np.nan)
                continue
            if val == "":
                sentinel_hits["<EMPTY>"] = sentinel_hits.get("<EMPTY>", 0) + 1
                cleaned_vals.append(np.nan)
                continue
            if is_protected:
                if low in missing_tokens or CENSORED_RE.match(val):
                    preserved_tokens[val] = preserved_tokens.get(val, 0) + 1
                cleaned_vals.append(val)
                continue
            if (not col_has_numeric) and (not blank_none_in_text) and low == "none":
                # Preserve literal "None" control/treatment category in purely text columns
                preserved_tokens[val] = preserved_tokens.get(val, 0) + 1
                cleaned_vals.append(val)
                continue
            if low in missing_tokens:
                sentinel_hits[val] = sentinel_hits.get(val, 0) + 1
                cleaned_vals.append(np.nan)
            elif CENSORED_RE.match(val):
                censored_indices.append(idx)
                censored_values[val] = censored_values.get(val, 0) + 1
                cleaned_vals.append(np.nan)
            else:
                cleaned_vals.append(val)

        df[col] = cleaned_vals
        if censored_indices:
            flag_col = f"{col}__censored_raw"
            df[flag_col] = [s_str.iloc[i] if i in set(censored_indices) else "" for i in range(len(df))]
            if flag_col not in qc_flag_cols:
                qc_flag_cols.append(flag_col)

        ms_rec: Dict[str, Any] = {
            "n_raw_null": n_true_null,
            "sentinel_converted_to_na": sentinel_hits,
            "n_censored_below_lod": len(censored_indices),
            "censored_tokens": censored_values,
            "total_na_after_classification": int(df[col].isna().sum()),
            "missing_rate": round(float(df[col].isna().mean()), 6),
        }
        if preserved_tokens:
            ms_rec["preserved_literal_tokens"] = preserved_tokens
        missing_summary[col] = ms_rec

    # 3. Type inference, scientific numeric normalization, embedded unit detection & explicit type casts
    type_casts = rules.get("type_casts") or {}
    type_cast_issues: Dict[str, Any] = {}
    numeric_format_normalizations: Dict[str, Any] = {}
    detected_units: Dict[str, Any] = {}
    mixed_unit_columns: Dict[str, Any] = {}
    numeric_cols: List[str] = []

    for col in list(df.columns):
        if col in qc_flag_cols:
            continue
        target_type = type_casts.get(col)
        if target_type in ("float", "int", "numeric"):
            num, n_ok, n_fail, norm_stats = try_numeric_series(df[col])
            if any(norm_stats.values()):
                numeric_format_normalizations[col] = norm_stats
            if n_fail > 0:
                bad_mask = df[col].notna() & num.isna()
                bad_vals = df.loc[bad_mask, col].astype(str).head(10).tolist()
                type_cast_issues[col] = {"target": target_type, "n_coercion_failed": n_fail, "sample_bad_values": bad_vals}
            df[col] = num.round().astype("Int64") if target_type == "int" else num
            numeric_cols.append(col)
        elif target_type == "datetime":
            dt = pd.to_datetime(df[col], errors="coerce")
            n_fail = int((df[col].notna() & dt.isna()).sum())
            if n_fail > 0:
                type_cast_issues[col] = {"target": "datetime", "n_coercion_failed": n_fail}
            df[col] = dt.dt.strftime("%Y-%m-%dT%H:%M:%S")
        elif target_type == "str":
            df[col] = df[col].astype("string")
        elif col in no_coerce_cols:
            # Keep protected group/ID/dedup-key columns as clean strings
            continue
        else:
            # Auto-convert cleanly numeric columns without destroying mixed text or mixed units
            num, n_ok, n_fail, norm_stats = try_numeric_series(df[col])
            if n_ok > 0 and n_fail == 0:
                df[col] = num
                numeric_cols.append(col)
                if any(norm_stats.values()):
                    numeric_format_normalizations[col] = norm_stats
            else:
                unit_info = detect_embedded_units(df[col])
                if unit_info is not None:
                    unit_col = f"{col}__unit"
                    df[unit_col] = unit_info["parsed_units"]
                    qc_flag_cols.append(unit_col)
                    if unit_info["strictly_mixed_units"] or (len(unit_info["distinct_units"]) == 1 and unit_info["n_plain_numeric"] > 0):
                        # NEVER silently strip mixed units or mix unitless+unit-bearing rows
                        mixed_unit_columns[col] = {
                            "unit_counts": unit_info["unit_counts"],
                            "n_plain_numeric_without_unit": unit_info["n_plain_numeric"],
                            "unit_column": unit_col,
                            "action": "preserved_raw_and_extracted_unit_column",
                            "note": "Mixed or partially missing units detected; harmonize units explicitly before inference. Excluded from automatic outlier flagging.",
                        }
                        warnings.append(
                            f"MIXED_UNITS_DETECTED in column '{col}': units={unit_info['unit_counts']}; "
                            f"preserved per-row units in '{unit_col}' without mixing magnitudes."
                        )
                    else:
                        single_unit = unit_info["distinct_units"][0]
                        if unit_info["n_unparsed"] > 0:
                            bad_mask = df[col].notna() & unit_info["parsed_numeric"].isna()
                            bad_vals = df.loc[bad_mask, col].astype(str).head(10).tolist()
                            type_cast_issues[col] = {
                                "target": f"single_unit_numeric({single_unit})",
                                "n_coercion_failed": unit_info["n_unparsed"],
                                "sample_bad_values": bad_vals,
                            }
                            warnings.append(
                                f"Column '{col}' parsed with single unit '{single_unit}'; "
                                f"{unit_info['n_unparsed']} non-matching token(s) coerced to NA."
                            )
                        df[col] = unit_info["parsed_numeric"]
                        numeric_cols.append(col)
                        detected_units[col] = {
                            "unit": single_unit,
                            "n_parsed": unit_info["n_with_unit"],
                            "n_unparsed": unit_info["n_unparsed"],
                            "unit_column": unit_col,
                        }
                elif n_ok > 0 and n_fail > 0:
                    type_cast_issues[col] = {
                        "target": "auto_kept_as_text",
                        "n_numeric_like": n_ok,
                        "n_non_numeric": n_fail,
                        "note": "Mixed numeric/text column preserved as text; specify type_casts if coercion is intended.",
                    }

    # Record true zero counts on numeric columns (distinct from missing/censored!)
    for col in numeric_cols:
        n_zero = int((df[col] == 0).sum())
        missing_summary[col]["n_true_zero"] = n_zero

    # 4. Reversible unit conversions
    unit_conversions_applied: List[Dict[str, Any]] = []
    for conv in rules.get("unit_conversions") or []:
        col = applied_renames.get(conv.get("column"), conv.get("column"))
        if col not in df.columns:
            warnings.append(f"Unit conversion skipped; column '{col}' not found.")
            continue
        factor = float(conv.get("factor", 1.0))
        offset = float(conv.get("offset", 0.0))
        new_col = conv.get("new_column") or col
        s_num, _, _, _ = try_numeric_series(df[col])
        if new_col == col:
            raw_backup = f"{col}__raw_orig_unit"
            df[raw_backup] = df[col]
            if raw_backup not in qc_flag_cols:
                qc_flag_cols.append(raw_backup)
        df[new_col] = s_num * factor + offset
        if new_col not in numeric_cols:
            numeric_cols.append(new_col)
        unit_conversions_applied.append(
            {
                "source_column": col,
                "target_column": new_col,
                "from_unit": conv.get("from_unit", "unspecified"),
                "to_unit": conv.get("to_unit", "unspecified"),
                "formula": f"x * {factor} + {offset}",
                "n_converted": int(df[new_col].notna().sum()),
            }
        )

    def _safe_impute_col(col_name: str, strat_name: str) -> Optional[Dict[str, Any]]:
        n_na = int(df[col_name].isna().sum())
        if n_na <= 0:
            return None
        fill_raw = df[col_name].median() if strat_name == "impute_median" else df[col_name].mean()
        if pd.isna(fill_raw):
            warnings.append(f"Skipped {strat_name} for all-NA column '{col_name}'.")
            return None
        fill_val = float(fill_raw)
        imp_flag = f"{col_name}__imputed_flag"
        df[imp_flag] = df[col_name].isna()
        if imp_flag not in qc_flag_cols:
            qc_flag_cols.append(imp_flag)
        cast_note = False
        if str(df[col_name].dtype) == "Int64" and not fill_val.is_integer():
            df[col_name] = df[col_name].astype("float64")
            cast_note = True
            warnings.append(f"Cast Int64 column '{col_name}' to float64 for non-integer {strat_name} fill ({fill_val:.4f}).")
            df[col_name] = df[col_name].fillna(fill_val)
        elif str(df[col_name].dtype) == "Int64":
            df[col_name] = df[col_name].fillna(int(round(fill_val)))
        else:
            df[col_name] = df[col_name].fillna(fill_val)
        rec = {"column": col_name, "strategy": strat_name, "fill_value": fill_val, "n_imputed": n_na}
        if cast_note:
            rec["cast_from_int64_to_float64"] = True
        return rec

    # 5. Missing value handling strategy (default: flag_only — safest & transparent)
    missing_strategy = rules.get("missing_strategy", "flag_only")
    missing_actions: List[Dict[str, Any]] = []
    if isinstance(missing_strategy, str):
        if missing_strategy == "drop_rows":
            before_n = len(df)
            qc_set = set(qc_flag_cols)
            data_cols = [c for c in df.columns if c not in qc_set]
            df = df.dropna(subset=data_cols).reset_index(drop=True)
            missing_actions.append({"scope": "all_columns", "strategy": "drop_rows", "rows_dropped": before_n - len(df)})
        elif missing_strategy in ("impute_median", "impute_mean"):
            for col in numeric_cols:
                rec = _safe_impute_col(col, missing_strategy)
                if rec:
                    missing_actions.append(rec)
        else:
            missing_actions.append({"scope": "all_columns", "strategy": "flag_only", "note": "Preserved NA explicitly without imputation or zero-fill."})
    elif isinstance(missing_strategy, dict):
        for raw_col, strat in missing_strategy.items():
            col = applied_renames.get(raw_col, raw_col)
            if col not in df.columns:
                continue
            n_na = int(df[col].isna().sum())
            if strat == "drop_rows" and n_na > 0:
                before_n = len(df)
                df = df.dropna(subset=[col]).reset_index(drop=True)
                missing_actions.append({"column": col, "strategy": "drop_rows", "rows_dropped": before_n - len(df)})
            elif strat in ("impute_median", "impute_mean") and n_na > 0 and col in numeric_cols:
                rec = _safe_impute_col(col, strat)
                if rec:
                    missing_actions.append(rec)

    # 6. Duplicate detection (conservative default: flag_only; drop ONLY when dedup_keep is explicitly "first"/"last")
    dedup_keep = rules.get("dedup_keep", "flag_only")  # "flag_only" (safe default), "first", or "last"
    dedup_norm = bool(rules.get("dedup_normalize_text", True))
    valid_keys = [k for k in dedup_key_list if k in df.columns]
    if dedup_key_list and len(valid_keys) != len(dedup_key_list):
        warnings.append(f"Some dedup_keys missing from columns: {sorted(set(dedup_key_list) - set(valid_keys))}")

    qc_set = set(qc_flag_cols)
    all_non_qc_cols = [c for c in df.columns if c not in qc_set]
    data_cols_for_dedup = valid_keys if valid_keys else all_non_qc_cols
    key_frame = df[data_cols_for_dedup].copy()
    full_frame = df[all_non_qc_cols].copy()
    if dedup_norm:
        for frame in (key_frame, full_frame):
            for c in frame.columns:
                if not pd.api.types.is_numeric_dtype(frame[c]):
                    frame[c] = frame[c].fillna("").astype(str).str.strip().str.lower().str.replace(r"\s+", " ", regex=True)

    keep_arg = "first" if dedup_keep != "last" else "last"
    dup_mask_keep = key_frame.duplicated(keep=keep_arg)
    exact_dup_mask = full_frame.duplicated(keep=keep_arg)
    n_dup_rows = int(dup_mask_keep.sum())
    n_exact_dups = int(exact_dup_mask.sum())
    n_conflicting_id_dups = int((dup_mask_keep & (~exact_dup_mask)).sum()) if valid_keys else 0
    if n_conflicting_id_dups > 0:
        warnings.append(
            f"Detected {n_conflicting_id_dups} duplicate key row(s) on {valid_keys} with conflicting non-key values."
        )
    dup_indices = df.index[dup_mask_keep].tolist()
    if n_dup_rows > 0 and dedup_keep in ("first", "last"):
        df = df.loc[~dup_mask_keep].reset_index(drop=True)
        dedup_action = f"dropped_{dedup_keep}_kept"
    else:
        if n_dup_rows > 0:
            df["__duplicate_flag"] = dup_mask_keep
            if "__duplicate_flag" not in qc_flag_cols:
                qc_flag_cols.append("__duplicate_flag")
        dedup_action = "flagged_only" if n_dup_rows > 0 else "no_duplicates_found"

    duplicate_summary = {
        "keys_used": valid_keys if valid_keys else "all_data_columns",
        "text_normalized": dedup_norm,
        "n_duplicate_rows_detected": n_dup_rows,
        "n_exact_duplicates": n_exact_dups,
        "n_conflicting_id_duplicates": n_conflicting_id_dups,
        "duplicate_row_indices_sample": dup_indices[:25],
        "action": dedup_action,
    }

    # 7. Outlier detection (IQR / MAD / explicit physical bounds; default action = flag, never blind drop)
    outlier_cfg = rules.get("outlier_rules") or {}
    out_method = outlier_cfg.get("method", "iqr")
    out_k = float(outlier_cfg.get("k", 1.5 if out_method == "iqr" else 3.5))
    out_action = outlier_cfg.get("action", "flag")  # "flag", "winsorize", "drop"
    explicit_bounds = outlier_cfg.get("bounds") or {}
    target_outlier_cols = outlier_cfg.get("columns") or [
        c for c in numeric_cols if (not c.endswith("__raw_orig_unit")) and (c not in mixed_unit_columns)
    ]

    outlier_summary: Dict[str, Any] = {}
    drop_mask_all = pd.Series(False, index=df.index)
    for col in target_outlier_cols:
        if col not in df.columns or not pd.api.types.is_numeric_dtype(df[col]):
            continue
        s = df[col].astype(float)
        if col in explicit_bounds:
            lo, hi = explicit_bounds[col]
            mask = pd.Series(False, index=df.index)
            if lo is not None:
                mask = mask | (s < float(lo))
            if hi is not None:
                mask = mask | (s > float(hi))
            meta = {"method": "physical_bounds", "lower": lo, "upper": hi}
        elif out_method == "mad":
            mask, meta = compute_mad_outliers(s, k=out_k)
        else:
            mask, meta = compute_iqr_outliers(s, k=out_k)

        n_out = int(mask.sum())
        out_idx = df.index[mask].tolist()
        out_vals = [float(x) for x in s.loc[mask].head(10).tolist()]
        if n_out > 0:
            if out_action == "winsorize" and "lower" in meta and "upper" in meta:
                df[f"{col}__outlier_flag"] = mask
                df[col] = s.clip(lower=meta["lower"], upper=meta["upper"])
            elif out_action == "drop":
                drop_mask_all = drop_mask_all | mask
            else:
                df[f"{col}__outlier_flag"] = mask
        outlier_summary[col] = {
            **meta,
            "n_outliers": n_out,
            "action": out_action if n_out > 0 else "none",
            "sample_indices": out_idx[:15],
            "sample_values": out_vals,
        }

    if out_action == "drop" and int(drop_mask_all.sum()) > 0:
        df = df.loc[~drop_mask_all].reset_index(drop=True)

    # Write cleaned CSV
    df.to_csv(out_data, index=False, encoding="utf-8")
    cleaned_sha = sha256_file(out_data)

    audit = {
        "status": "ok",
        "source": source_meta,
        "output_data_path": str(out_data),
        "cleaned_sha256": cleaned_sha,
        "raw_shape": raw_shape,
        "cleaned_shape": [int(df.shape[0]), int(df.shape[1])],
        "rows_removed_total": int(raw_shape[0] - df.shape[0]),
        "renames_applied": applied_renames,
        "missing_summary": missing_summary,
        "missing_actions": missing_actions,
        "numeric_format_normalizations": numeric_format_normalizations,
        "detected_units": detected_units,
        "mixed_unit_columns": mixed_unit_columns,
        "protected_label_columns": sorted(protected_label_cols),
        "type_cast_issues": type_cast_issues,
        "unit_conversions_applied": unit_conversions_applied,
        "duplicate_summary": duplicate_summary,
        "outlier_summary": outlier_summary,
        "rules_applied": rules or {"mode": "conservative_default_flag_only"},
        "warnings": warnings,
    }
    out_audit.write_text(json.dumps(sanitize_json(audit), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")

    total_outliers = sum(v.get("n_outliers", 0) for v in outlier_summary.values())
    if mixed_unit_columns:
        print(f"[clean_and_audit] MIXED_UNITS_DETECTED: {list(mixed_unit_columns.keys())}")
    print(
        f"[clean_and_audit] rows: {raw_shape[0]} -> {df.shape[0]} (removed={raw_shape[0]-df.shape[0]}), "
        f"cols: {raw_shape[1]} -> {df.shape[1]}, dups={n_dup_rows}({dedup_action}), outliers_flagged={total_outliers}"
    )
    print(f"[clean_and_audit] wrote {out_data} (sha256={cleaned_sha[:12]}) and {out_audit}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
