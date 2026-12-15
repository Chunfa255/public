#!/usr/bin/env python3
"""Step 2: Profile & non-destructively clean tabular/SQLite data with full audit logs and sensitivity views."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

import numpy as np
import pandas as pd


DEFAULT_MISSING_STRINGS = {
    "",
    "na",
    "n/a",
    "nan",
    "null",
    "none",
    "nil",
    "missing",
    "unknown",
    "unk",
    "?",
    "-",
    "--",
    ".",
    "#n/a",
    "#na",
    "nd",
    "n.d.",
    "n.a.",
    "n/d",
}
NEGATIVE_NUMERIC_SENTINELS = {-999.0, -9999.0, -99999.0}
POSITIVE_NUMERIC_SENTINELS = {9999.0, 99999.0}
ID_COL_PATTERNS = re.compile(r"(^id$|^record_?id$|^sample_?id$|^row_?id$|^uid$|^uuid$|^obs_?id$|^entry_?id$)", re.I)
NON_UNIQUE_FK_PATTERNS = re.compile(
    r"(group|class|species|cultivar|treatment|batch|site|cluster|category|type|arm|strata|cohort|visit|time|subject|patient)_?id$",
    re.I,
)
# Unit MUST start with a letter or unit symbol (never '-', '/', or a digit, which prevents ISO dates/ranges being parsed as numbers!)
UNIT_VALUE_RE = re.compile(
    r"^\s*([<>≤≥]=?)?\s*([-+]?\d+(?:,\d{3})*(?:\.\d+)?(?:[eE][-+]?\d+)?)(?:\s*([a-zA-Z%µμ°][a-zA-Z%µμ°/²³^0-9\-\(\)\._]*))?\s*$"
)
DATE_LIKE_RE = re.compile(
    r"^\s*(\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?|\d{1,2}[-/]\d{1,2}[-/]\d{2,4})\s*$"
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def json_safe(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [json_safe(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        v = float(obj)
        if math.isnan(v) or math.isinf(v):
            return None
        if v != 0.0 and abs(v) < 1e-4:
            return float(f"{v:.6g}")
        return round(v, 8)
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    return obj


def load_source(input_path: Path, table: str | None, sql: str | None, sheet: str | None) -> tuple[pd.DataFrame, dict[str, Any]]:
    ext = input_path.suffix.lower()
    meta: dict[str, Any] = {
        "source_path": str(input_path),
        "source_sha256": sha256_file(input_path),
        "source_type": ext.lstrip("."),
    }
    if ext in {".db", ".sqlite", ".sqlite3"}:
        try:
            conn = sqlite3.connect(f"file:{input_path.as_posix()}?mode=ro", uri=True)
        except Exception:
            conn = sqlite3.connect(str(input_path))
        try:
            if sql:
                df = pd.read_sql_query(sql, conn)
                meta["sql_query"] = sql
            else:
                if not table:
                    tables = [
                        r[0]
                        for r in conn.execute(
                            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
                        ).fetchall()
                    ]
                    if not tables:
                        raise RuntimeError("SQLite database contains no user tables.")
                    table = tables[0]
                quoted = '"' + table.replace('"', '""') + '"'
                df = pd.read_sql_query(f"SELECT * FROM {quoted}", conn)
                meta["sqlite_table"] = table
                pragma = conn.execute(f"PRAGMA table_info({quoted})").fetchall()
                meta["sqlite_declared_schema"] = [
                    {"name": r[1], "type": r[2], "not_null": bool(r[3]), "pk": bool(r[5])} for r in pragma
                ]
        finally:
            conn.close()
    elif ext == ".csv":
        enc_used = "utf-8-sig"
        delim = ","
        for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
            try:
                sample = input_path.read_text(encoding=enc)[:8192]
                enc_used = enc
                try:
                    cand = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
                    lines = [ln for ln in sample.splitlines() if ln.strip()][:2]
                    if len(lines) >= 2 and lines[0].count(cand) >= 1 and lines[0].count(cand) == lines[1].count(cand):
                        delim = cand
                except Exception:
                    delim = ","
                break
            except UnicodeDecodeError:
                continue
        df = pd.read_csv(input_path, sep=delim, encoding=enc_used, dtype=object, keep_default_na=False)
        meta["encoding"] = enc_used
        meta["delimiter"] = delim
    elif ext == ".tsv":
        enc_used = "utf-8-sig"
        for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
            try:
                input_path.read_text(encoding=enc)[:4096]
                enc_used = enc
                break
            except UnicodeDecodeError:
                continue
        df = pd.read_csv(input_path, sep="\t", encoding=enc_used, dtype=object, keep_default_na=False)
        meta["encoding"] = enc_used
    elif ext == ".json":
        raw = json.loads(input_path.read_text(encoding="utf-8-sig"))
        if isinstance(raw, list):
            df = pd.DataFrame(raw)
        elif isinstance(raw, dict):
            for k in ("data", "records", "rows", "items"):
                if isinstance(raw.get(k), list):
                    df = pd.DataFrame(raw[k])
                    meta["json_key"] = k
                    break
            else:
                df = pd.DataFrame([raw])
        else:
            raise ValueError("Unsupported JSON root structure.")
    elif ext == ".jsonl":
        df = pd.read_json(input_path, lines=True)
    elif ext in {".xlsx", ".xls"}:
        df = pd.read_excel(input_path, sheet_name=sheet or 0, dtype=object, keep_default_na=False)
        meta["excel_sheet"] = sheet or 0
    elif ext == ".parquet":
        df = pd.read_parquet(input_path)
    else:
        raise ValueError(f"Unsupported input format: {ext}")
    return df, meta


def _is_scalar_na(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, (float, np.floating)):
        return bool(math.isnan(float(val)))
    try:
        res = pd.isna(val)
        return bool(res) if isinstance(res, (bool, np.bool_)) else False
    except Exception:
        return False


def parse_column_values(
    series: pd.Series,
    col_name: str,
    extra_missing: set[str],
    treat_numeric_sentinels: bool,
    is_protected_col: bool = False,
    blank_protected_missing: bool = False,
) -> tuple[pd.Series, dict[str, Any], pd.Series | None]:
    """Inspect and coerce a raw column without silent corruption."""
    missing_tokens = DEFAULT_MISSING_STRINGS | {m.lower() for m in extra_missing}
    n_total = len(series)
    sentinel_counts: dict[str, int] = {}
    preserved_literal_tokens: dict[str, int] = {}
    parsed_nums: list[float | None] = []
    parsed_units: list[str | None] = []
    unit_counts: dict[str, int] = {}
    censored_examples: list[dict[str, Any]] = []
    non_numeric_tokens: dict[str, int] = {}
    clean_strings: list[Any] = []

    n_valid_raw = 0
    n_numeric_ok = 0
    n_date_like = 0

    # Protected ID/group columns: never apply unit-stripping or numeric-sentinel coercion (prevents '1A','1B' -> 1.0),
    # and by default preserve literal labels like 'None'/'NA'/'ND' (only blanking actual nulls or empty strings).
    if is_protected_col:
        for val in series.tolist():
            if _is_scalar_na(val):
                sentinel_counts["<null>"] = sentinel_counts.get("<null>", 0) + 1
                clean_strings.append(np.nan)
                continue
            s = str(val).strip()
            if s == "":
                sentinel_counts["<empty>"] = sentinel_counts.get("<empty>", 0) + 1
                clean_strings.append(np.nan)
                continue
            if s.lower() in missing_tokens:
                if blank_protected_missing:
                    sentinel_counts[s] = sentinel_counts.get(s, 0) + 1
                    clean_strings.append(np.nan)
                    continue
                preserved_literal_tokens[s] = preserved_literal_tokens.get(s, 0) + 1
            clean_strings.append(s)

        out_series = pd.Series(clean_strings, index=series.index, dtype="object")
        n_missing_final = int(out_series.isna().sum())
        missing_rate = (n_missing_final / n_total) if n_total > 0 else 0.0
        issues: list[str] = []
        if preserved_literal_tokens:
            issues.append(
                f"PROTECTED_GROUP_OR_ID_TOKENS in '{col_name}': preserved literal label(s) {preserved_literal_tokens} "
                "(not blanked to NaN; pass --blank-group-missing-tokens if these truly mean missing)."
            )
        if missing_rate >= 0.2:
            issues.append(f"High missingness in '{col_name}': {n_missing_final}/{n_total} ({missing_rate:.1%})")
        valid = out_series.dropna()
        vc = valid.value_counts()
        col_report: dict[str, Any] = {
            "column": col_name,
            "inferred_kind": "categorical_or_text",
            "protected_id_or_group": True,
            "n_total": n_total,
            "n_valid": n_total - n_missing_final,
            "n_missing": n_missing_final,
            "missing_rate": round(missing_rate, 6),
            "missing_sentinels_detected": sentinel_counts,
            "preserved_literal_tokens": preserved_literal_tokens,
            "embedded_units_detected": {},
            "mixed_units_detected": False,
            "non_numeric_tokens_in_numeric_col": {},
            "censored_count": 0,
            "issues": issues,
            "n_unique": int(vc.shape[0]),
            "top_values": {str(k): int(v) for k, v in vc.head(10).items()},
        }
        return out_series, col_report, None

    # Pre-scan numeric values to avoid falsely treating legitimate positive values (e.g., 9999 in [5000,15000]) as sentinels
    raw_floats_no_pos_sent: list[float] = []
    if treat_numeric_sentinels:
        for val in series.tolist():
            if _is_scalar_na(val):
                continue
            if isinstance(val, (int, float, np.integer, np.floating)) and not isinstance(val, bool):
                fv = float(val)
                if not math.isnan(fv) and fv not in NEGATIVE_NUMERIC_SENTINELS and fv not in POSITIVE_NUMERIC_SENTINELS:
                    raw_floats_no_pos_sent.append(fv)
            elif isinstance(val, str):
                s0 = val.strip()
                if s0.lower() not in missing_tokens:
                    m0 = UNIT_VALUE_RE.match(s0)
                    if m0 and not m0.group(1) and not m0.group(3):
                        fv = float(m0.group(2).replace(",", ""))
                        if fv not in NEGATIVE_NUMERIC_SENTINELS and fv not in POSITIVE_NUMERIC_SENTINELS:
                            raw_floats_no_pos_sent.append(fv)
    active_pos_sentinels: set[float] = set()
    if treat_numeric_sentinels and raw_floats_no_pos_sent:
        max_non_sent = max(raw_floats_no_pos_sent)
        for ps in POSITIVE_NUMERIC_SENTINELS:
            if max_non_sent < 0.5 * ps:
                active_pos_sentinels.add(ps)
    elif treat_numeric_sentinels:
        active_pos_sentinels = set(POSITIVE_NUMERIC_SENTINELS)
    active_sentinels = (NEGATIVE_NUMERIC_SENTINELS | active_pos_sentinels) if treat_numeric_sentinels else set()

    for idx, val in enumerate(series.tolist()):
        if _is_scalar_na(val):
            sentinel_counts["<null>"] = sentinel_counts.get("<null>", 0) + 1
            parsed_nums.append(np.nan)
            parsed_units.append(None)
            clean_strings.append(np.nan)
            continue

        if isinstance(val, (int, float, np.integer, np.floating)) and not isinstance(val, bool):
            fval = float(val)
            if fval in active_sentinels:
                key = str(int(fval)) if fval.is_integer() else str(fval)
                sentinel_counts[key] = sentinel_counts.get(key, 0) + 1
                parsed_nums.append(np.nan)
                parsed_units.append(None)
                clean_strings.append(np.nan)
                continue
            n_valid_raw += 1
            n_numeric_ok += 1
            parsed_nums.append(fval)
            parsed_units.append(None)
            clean_strings.append(fval)
            continue

        s = str(val).strip()
        if s.lower() in missing_tokens:
            key = s if s else "<empty>"
            sentinel_counts[key] = sentinel_counts.get(key, 0) + 1
            parsed_nums.append(np.nan)
            parsed_units.append(None)
            clean_strings.append(np.nan)
            continue

        n_valid_raw += 1
        if DATE_LIKE_RE.match(s):
            n_date_like += 1
            non_numeric_tokens[s] = non_numeric_tokens.get(s, 0) + 1
            parsed_nums.append(np.nan)
            parsed_units.append(None)
            clean_strings.append(s)
            continue

        m = UNIT_VALUE_RE.match(s)
        if m:
            comp, num_txt, unit_txt = m.group(1), m.group(2), m.group(3) or ""
            fval = float(num_txt.replace(",", ""))
            if not comp and not unit_txt and fval in active_sentinels:
                sentinel_counts[s] = sentinel_counts.get(s, 0) + 1
                parsed_nums.append(np.nan)
                parsed_units.append(None)
                clean_strings.append(np.nan)
                continue
            if comp:
                censored_examples.append({"row": idx, "raw": s})
                non_numeric_tokens[s] = non_numeric_tokens.get(s, 0) + 1
                parsed_nums.append(np.nan)
                parsed_units.append(unit_txt or None)
                clean_strings.append(s)
            else:
                n_numeric_ok += 1
                if unit_txt:
                    unit_counts[unit_txt] = unit_counts.get(unit_txt, 0) + 1
                parsed_nums.append(fval)
                parsed_units.append(unit_txt or None)
                clean_strings.append(s)
        else:
            non_numeric_tokens[s] = non_numeric_tokens.get(s, 0) + 1
            parsed_nums.append(np.nan)
            parsed_units.append(None)
            clean_strings.append(s)

    numeric_ratio = (n_numeric_ok / n_valid_raw) if n_valid_raw > 0 else 0.0
    date_ratio = (n_date_like / n_valid_raw) if n_valid_raw > 0 else 0.0
    if n_date_like > 0 and date_ratio >= 0.8:
        inferred_kind = "datetime"
    elif n_numeric_ok > 0 and numeric_ratio >= 0.8:
        inferred_kind = "numeric"
    else:
        inferred_kind = "categorical_or_text"

    issues = []
    unit_series: pd.Series | None = None
    mixed_units = False
    if inferred_kind == "numeric":
        out_series = pd.Series(parsed_nums, index=series.index, dtype="float64")
        if len(unit_counts) > 1:
            mixed_units = True
            unit_series = pd.Series(parsed_units, index=series.index, dtype="object")
            issues.append(
                f"MIXED_UNITS_DETECTED in column '{col_name}': {unit_counts} — preserved per-row units in '{col_name}__unit' "
                "and skipped outlier flagging; harmonize units from that column or raw_snapshot before inference!"
            )
        elif len(unit_counts) == 1:
            issues.append(f"Embedded unit token stripped from numeric strings in '{col_name}': {unit_counts}")
        if non_numeric_tokens:
            sample_bad = dict(list(non_numeric_tokens.items())[:8])
            issues.append(f"Non-numeric tokens coerced to NaN in numeric column '{col_name}': {sample_bad}")
        if censored_examples:
            issues.append(f"Censored/LOD values detected in '{col_name}' (count={len(censored_examples)}): {censored_examples[:5]}")
    else:
        out_series = pd.Series(clean_strings, index=series.index, dtype="object")
        semantic_blanked = {k: v for k, v in sentinel_counts.items() if k not in {"<null>", "<empty>"}}
        if semantic_blanked:
            issues.append(
                f"CATEGORICAL_MISSING_TOKEN_BLANKED in '{col_name}': converted {semantic_blanked} to NaN; "
                f"if these are valid control/category labels (e.g. 'None'/'NA'/'ND'), re-run with --group-cols {col_name} or --preserve-tokens-cols {col_name}!"
            )

    n_missing_final = int(out_series.isna().sum())
    missing_rate = (n_missing_final / n_total) if n_total > 0 else 0.0
    if missing_rate >= 0.2:
        issues.append(f"High missingness in '{col_name}': {n_missing_final}/{n_total} ({missing_rate:.1%})")

    col_report = {
        "column": col_name,
        "inferred_kind": inferred_kind,
        "protected_id_or_group": False,
        "n_total": n_total,
        "n_valid": n_total - n_missing_final,
        "n_missing": n_missing_final,
        "missing_rate": round(missing_rate, 6),
        "missing_sentinels_detected": sentinel_counts,
        "embedded_units_detected": unit_counts if inferred_kind == "numeric" else {},
        "mixed_units_detected": mixed_units,
        "unit_companion_column": f"{col_name}__unit" if mixed_units else None,
        "non_numeric_tokens_in_numeric_col": dict(list(non_numeric_tokens.items())[:10]) if inferred_kind == "numeric" else {},
        "censored_count": len(censored_examples) if inferred_kind == "numeric" else 0,
        "issues": issues,
    }
    if inferred_kind == "numeric":
        valid = out_series.dropna()
        if len(valid) > 0:
            std_val: float | None = float(valid.std(ddof=1)) if len(valid) > 1 else None
            zero_var: bool | None = bool(std_val == 0.0) if std_val is not None else None
            col_report["summary_raw_numeric"] = {
                "min": float(valid.min()),
                "median": float(valid.median()),
                "max": float(valid.max()),
                "mean": float(valid.mean()),
                "sd": std_val,
                "zero_variance": zero_var,
                "n_unique": int(valid.nunique()),
            }
            if len(valid) < 3:
                col_report["issues"].append(f"Insufficient sample size in '{col_name}': n_valid={len(valid)} < 3")
            elif zero_var:
                col_report["issues"].append(f"Zero variance in '{col_name}': all valid values equal {float(valid.iloc[0])}")
    elif inferred_kind == "datetime":
        valid_dt = pd.to_datetime(out_series.dropna(), errors="coerce").dropna()
        col_report["datetime_summary"] = {
            "n_parsed": int(len(valid_dt)),
            "min_date": str(valid_dt.min()) if len(valid_dt) > 0 else None,
            "max_date": str(valid_dt.max()) if len(valid_dt) > 0 else None,
        }
    else:
        valid = out_series.dropna()
        vc = valid.value_counts()
        col_report["n_unique"] = int(vc.shape[0])
        col_report["top_values"] = {str(k): int(v) for k, v in vc.head(10).items()}

    return out_series, col_report, unit_series


def detect_outliers_series(s: pd.Series) -> tuple[dict[str, Any], list[int]]:
    valid = s.dropna()
    if len(valid) < 4:
        return (
            {"status": "skipped_n_lt_4", "iqr_1_5_indices": [], "iqr_3_0_indices": [], "mad_3_5_indices": [], "union_count": 0},
            [],
        )
    q1 = float(valid.quantile(0.25))
    q3 = float(valid.quantile(0.75))
    iqr = q3 - q1
    med = float(valid.median())
    mad = float(np.median(np.abs(valid.to_numpy(dtype=float) - med)))

    if iqr > 0:
        low_15, high_15 = q1 - 1.5 * iqr, q3 + 1.5 * iqr
        low_30, high_30 = q1 - 3.0 * iqr, q3 + 3.0 * iqr
        idx_15 = valid[(valid < low_15) | (valid > high_15)].index.tolist()
        idx_30 = valid[(valid < low_30) | (valid > high_30)].index.tolist()
    else:
        low_15 = high_15 = low_30 = high_30 = med
        idx_15, idx_30 = [], []

    if mad > 0:
        mod_z = 0.6745 * (valid - med) / mad
        idx_mad = valid[mod_z.abs() > 3.5].index.tolist()
    else:
        idx_mad = []

    flagged = sorted(set(idx_15) | set(idx_mad))
    report = {
        "status": "ok",
        "q1": q1,
        "q3": q3,
        "iqr": iqr,
        "median": med,
        "mad": mad,
        "iqr_1_5_bounds": [low_15, high_15],
        "iqr_3_0_bounds": [low_30, high_30],
        "iqr_1_5_count": len(idx_15),
        "iqr_3_0_count": len(idx_30),
        "mad_3_5_count": len(idx_mad),
        "iqr_1_5_indices": idx_15[:50],
        "iqr_3_0_indices": idx_30[:50],
        "mad_3_5_indices": idx_mad[:50],
        "union_count": len(flagged),
        "union_indices": flagged[:50],
        "union_values_sample": [{"row": int(i), "value": float(s.loc[i])} for i in flagged[:15]],
    }
    return report, flagged


def main() -> int:
    parser = argparse.ArgumentParser(description="Profile and non-destructively clean data with audit trail.")
    parser.add_argument("--input", required=True, help="Path to CSV/TSV/JSON/Excel/Parquet or SQLite DB")
    parser.add_argument("--table", default=None, help="SQLite table name")
    parser.add_argument("--sql", default=None, help="Optional SQLite query")
    parser.add_argument("--sheet", default=None, help="Optional Excel sheet name")
    parser.add_argument("--id-cols", default="", help="Comma-separated unique ID column names (if any)")
    parser.add_argument("--group-cols", default="", help="Comma-separated grouping column names")
    parser.add_argument(
        "--preserve-tokens-cols",
        default="",
        help="Comma-separated columns where literal labels like 'None'/'NA'/'ND' and alphanumeric codes must not be coerced",
    )
    parser.add_argument(
        "--blank-group-missing-tokens",
        action="store_true",
        help="Opt-in: treat missing tokens like 'NA'/'None' inside --group-cols/--id-cols as NaN instead of preserving literal labels",
    )
    parser.add_argument("--extra-missing", default="", help="Comma-separated extra missing tokens")
    parser.add_argument(
        "--no-numeric-sentinels",
        action="store_true",
        help="Disable treating -999/-9999/9999 as missing sentinels",
    )
    parser.add_argument(
        "--dedup",
        choices=["none", "id", "exact", "auto"],
        default="auto",
        help="Deduplication policy: none, id, exact, or auto (dedup by ID if ID col exists; otherwise flag exact duplicates without silent deletion)",
    )
    parser.add_argument("--out-dir", default="/app/work/cleaned", help="Output directory")
    parser.add_argument("--prefix", default="dataset", help="Output filename prefix")
    args = parser.parse_args()

    input_path = Path(args.input)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        raw_df, source_meta = load_source(input_path, args.table, args.sql, args.sheet)
    except Exception as exc:
        err_report = {"status": "load_error", "input": str(input_path), "error": str(exc)}
        (out_dir / f"{args.prefix}_profile.json").write_text(
            json.dumps(err_report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"[profile_and_clean] ERROR loading {input_path}: {exc}")
        return 1
    raw_df = raw_df.reset_index(drop=True)
    raw_df.columns = [str(c).strip() for c in raw_df.columns]

    extra_missing = {x.strip() for x in args.extra_missing.split(",") if x.strip()}
    group_cols = [x.strip() for x in args.group_cols.split(",") if x.strip() and x.strip() in raw_df.columns]
    explicit_id_cols = [x.strip() for x in args.id_cols.split(",") if x.strip() and x.strip() in raw_df.columns]
    pk_cols = [
        c["name"]
        for c in source_meta.get("sqlite_declared_schema", [])
        if c.get("pk") and c["name"] in raw_df.columns and c["name"] not in group_cols
    ]
    inferred_id_cols: list[str] = []
    if not explicit_id_cols:
        for c in raw_df.columns:
            if c in group_cols or NON_UNIQUE_FK_PATTERNS.search(c):
                continue
            if c in pk_cols or ID_COL_PATTERNS.search(c):
                n_val = int(raw_df[c].notna().sum())
                uniq_ratio = (raw_df[c].nunique(dropna=True) / n_val) if n_val > 0 else 0.0
                if uniq_ratio >= 0.5:
                    inferred_id_cols.append(c)
    id_cols = explicit_id_cols or inferred_id_cols
    preserve_tokens_cols = [x.strip() for x in args.preserve_tokens_cols.split(",") if x.strip() and x.strip() in raw_df.columns]
    protected_cols = set(id_cols) | set(group_cols) | set(preserve_tokens_cols)

    # Step A: Parse columns without silent distortion
    parsed_df = pd.DataFrame(index=raw_df.index)
    col_reports = []
    cleaning_rules: list[dict[str, Any]] = []
    global_warnings: list[str] = []
    mixed_unit_cols: dict[str, dict[str, int]] = {}

    for col in raw_df.columns:
        parsed_s, rep, unit_s = parse_column_values(
            raw_df[col],
            col_name=col,
            extra_missing=extra_missing,
            treat_numeric_sentinels=not args.no_numeric_sentinels,
            is_protected_col=(col in protected_cols),
            blank_protected_missing=args.blank_group_missing_tokens,
        )
        parsed_df[col] = parsed_s
        if unit_s is not None:
            unit_col_name = f"{col}__unit"
            parsed_df[unit_col_name] = unit_s
            mixed_unit_cols[col] = rep["embedded_units_detected"]
            cleaning_rules.append(
                {
                    "rule": "preserve_mixed_unit_companion_column",
                    "column": col,
                    "unit_column": unit_col_name,
                    "units_detected": rep["embedded_units_detected"],
                    "note": "No silent unit conversion applied; harmonize explicitly using unit column or raw_snapshot.",
                }
            )
        col_reports.append(rep)
        if rep["missing_sentinels_detected"]:
            cleaning_rules.append(
                {
                    "rule": "standardize_missing_sentinels",
                    "column": col,
                    "tokens": rep["missing_sentinels_detected"],
                    "affected_rows": rep["n_missing"],
                }
            )
        for iss in rep["issues"]:
            global_warnings.append(iss)

    # Step B: Duplicate diagnostics (full-row vs ID-based, including conflicting ID values)
    exact_dup_mask = parsed_df.duplicated(keep="first")
    exact_dup_indices = parsed_df.index[exact_dup_mask].tolist()
    id_dup_indices: list[int] = []
    conflicting_id_dup_count = 0
    if id_cols:
        id_valid_mask = parsed_df[id_cols].notna().all(axis=1)
        id_dup_mask = id_valid_mask & parsed_df.duplicated(subset=id_cols, keep="first")
        id_dup_indices = parsed_df.index[id_dup_mask].tolist()
        if id_dup_indices:
            dup_id_all_mask = id_valid_mask & parsed_df.duplicated(subset=id_cols, keep=False)
            non_id_cols = [c for c in parsed_df.columns if c not in id_cols]
            if non_id_cols:
                for _, grp in parsed_df.loc[dup_id_all_mask].groupby(id_cols, dropna=True):
                    if grp[non_id_cols].drop_duplicates().shape[0] > 1:
                        conflicting_id_dup_count += 1
            if conflicting_id_dup_count > 0:
                global_warnings.append(
                    f"CONFLICTING_ID_DUPLICATES: {conflicting_id_dup_count} duplicated ID key(s) in {id_cols} have conflicting non-ID values; "
                    "verify whether these are repeated measures or entry errors before deduplicating!"
                )

    dup_action = "none"
    dropped_dup_indices: list[int] = []
    clean_df = parsed_df.copy()

    if args.dedup == "id" and id_dup_indices:
        clean_df = parsed_df.drop(index=id_dup_indices).reset_index(drop=True)
        dup_action = f"dropped_id_duplicates_on_{id_cols}"
        dropped_dup_indices = id_dup_indices
    elif args.dedup == "exact" and exact_dup_indices:
        clean_df = parsed_df.drop(index=exact_dup_indices).reset_index(drop=True)
        dup_action = "dropped_exact_full_row_duplicates"
        dropped_dup_indices = exact_dup_indices
    elif args.dedup == "auto":
        if id_dup_indices and conflicting_id_dup_count == 0:
            clean_df = parsed_df.drop(index=id_dup_indices).reset_index(drop=True)
            dup_action = f"auto_dropped_id_duplicates_on_{id_cols}"
            dropped_dup_indices = id_dup_indices
        elif id_dup_indices and conflicting_id_dup_count > 0 and explicit_id_cols:
            clean_df = parsed_df.drop(index=id_dup_indices).reset_index(drop=True)
            dup_action = f"auto_dropped_explicit_id_duplicates_with_conflicts_flagged_on_{id_cols}"
            dropped_dup_indices = id_dup_indices
        elif id_dup_indices and conflicting_id_dup_count > 0:
            dup_action = f"flagged_conflicting_inferred_id_duplicates_kept_in_primary_on_{id_cols}"
        elif exact_dup_indices:
            dup_action = "flagged_exact_duplicates_without_id_col_kept_in_primary"
            global_warnings.append(
                f"Found {len(exact_dup_indices)} exact full-row duplicate(s) with no explicit ID column. "
                "Kept in primary dataset (may be legitimate identical measurements) and saved deduplicated sensitivity view."
            )

    if dropped_dup_indices:
        cleaning_rules.append(
            {
                "rule": dup_action,
                "affected_rows": len(dropped_dup_indices),
                "conflicting_id_keys": conflicting_id_dup_count,
                "dropped_original_row_indices": dropped_dup_indices[:50],
            }
        )

    # Save exact-dedup sensitivity dataset whenever exact duplicates exist
    dedup_df = parsed_df.drop(index=exact_dup_indices).reset_index(drop=True) if exact_dup_indices else clean_df.copy()

    # Step C: Outlier diagnostics (never silently dropped in primary clean_df; skip mixed-unit columns!)
    numeric_cols = [r["column"] for r in col_reports if r["inferred_kind"] == "numeric" and r["column"] not in id_cols]
    outlier_report: dict[str, Any] = {"overall": {}, "by_group": {}}
    any_outlier_rows: set[int] = set()
    for ncol in numeric_cols:
        if ncol in mixed_unit_cols:
            outlier_report["overall"][ncol] = {
                "status": "skipped_mixed_units",
                "unit_counts": mixed_unit_cols[ncol],
                "unit_companion_column": f"{ncol}__unit",
                "union_count": 0,
                "note": "Outlier detection skipped on mixed-unit magnitudes; harmonize units first.",
            }
            continue
        od, full_flagged = detect_outliers_series(clean_df[ncol])
        outlier_report["overall"][ncol] = od
        any_outlier_rows.update(full_flagged)
        for gcol in group_cols:
            per_g = {}
            for gval, gdf in clean_df.groupby(gcol, dropna=True):
                od_g, _ = detect_outliers_series(gdf[ncol])
                per_g[str(gval)] = od_g
            outlier_report["by_group"][f"{ncol}_by_{gcol}"] = per_g

    no_outliers_df = clean_df.drop(index=sorted(any_outlier_rows)).reset_index(drop=True) if any_outlier_rows else clean_df.copy()
    if len(clean_df) > 0 and len(any_outlier_rows) / len(clean_df) > 0.2:
        global_warnings.append(
            f"Multi-column outlier union flags {len(any_outlier_rows)}/{len(clean_df)} ({len(any_outlier_rows)/len(clean_df):.1%}) rows; "
            "review per-column outliers rather than blindly dropping all flagged rows."
        )
    if any_outlier_rows:
        cleaning_rules.append(
            {
                "rule": "flag_outliers_retain_in_primary",
                "method": "Tukey 1.5xIQR union Modified-Z(|M|>3.5)",
                "flagged_rows_count": len(any_outlier_rows),
                "flagged_row_indices": sorted(any_outlier_rows)[:50],
                "sensitivity_file": f"{args.prefix}_no_outliers.csv",
            }
        )

    # Save outputs
    raw_snapshot_path = out_dir / f"{args.prefix}_raw_snapshot.csv"
    clean_path = out_dir / f"{args.prefix}_clean.csv"
    no_outliers_path = out_dir / f"{args.prefix}_no_outliers.csv"
    dedup_path = out_dir / f"{args.prefix}_dedup_exact.csv"
    profile_path = out_dir / f"{args.prefix}_profile.json"
    rules_path = out_dir / f"{args.prefix}_cleaning_rules.json"

    raw_df.to_csv(raw_snapshot_path, index=False, encoding="utf-8")
    clean_df.to_csv(clean_path, index=False, encoding="utf-8")
    no_outliers_df.to_csv(no_outliers_path, index=False, encoding="utf-8")
    dedup_df.to_csv(dedup_path, index=False, encoding="utf-8")

    profile = {
        "source": source_meta,
        "raw_shape": {"rows": int(raw_df.shape[0]), "cols": int(raw_df.shape[1])},
        "clean_shape": {"rows": int(clean_df.shape[0]), "cols": int(clean_df.shape[1])},
        "no_outliers_shape": {"rows": int(no_outliers_df.shape[0]), "cols": int(no_outliers_df.shape[1])},
        "dedup_exact_shape": {"rows": int(dedup_df.shape[0]), "cols": int(dedup_df.shape[1])},
        "detected_id_cols": id_cols,
        "numeric_cols": numeric_cols,
        "duplicates": {
            "exact_duplicate_count": len(exact_dup_indices),
            "exact_duplicate_indices": exact_dup_indices[:50],
            "id_duplicate_count": len(id_dup_indices),
            "id_duplicate_indices": id_dup_indices[:50],
            "conflicting_id_duplicate_keys": conflicting_id_dup_count,
            "action_taken": dup_action,
        },
        "columns": col_reports,
        "outliers": outlier_report,
        "cleaning_rules": cleaning_rules,
        "warnings_and_needs_confirmation": global_warnings,
        "artifacts": {
            "raw_snapshot_csv": str(raw_snapshot_path),
            "clean_csv": str(clean_path),
            "no_outliers_csv": str(no_outliers_path),
            "dedup_exact_csv": str(dedup_path),
            "profile_json": str(profile_path),
            "rules_json": str(rules_path),
        },
    }

    profile_path.write_text(json.dumps(json_safe(profile), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    rules_path.write_text(json.dumps(json_safe(cleaning_rules), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")

    print(
        f"[profile_and_clean] raw={raw_df.shape[0]}x{raw_df.shape[1]} -> clean={clean_df.shape[0]}x{clean_df.shape[1]} "
        f"| exact_dups={len(exact_dup_indices)} | id_dups={len(id_dup_indices)} | outlier_rows={len(any_outlier_rows)}"
    )
    if global_warnings:
        critical_prefixes = (
            "MIXED_UNITS_DETECTED",
            "CONFLICTING_ID_DUPLICATES",
            "PROTECTED_GROUP_OR_ID_TOKENS",
            "CATEGORICAL_MISSING_TOKEN_BLANKED",
        )
        critical = [w for w in global_warnings if w.startswith(critical_prefixes)]
        others = [w for w in global_warnings if not w.startswith(critical_prefixes)]
        shown = critical + others[: max(0, 3 - len(critical))]
        print(f"[profile_and_clean] warnings ({len(global_warnings)}): {shown}")
    print(f"[profile_and_clean] wrote {profile_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
