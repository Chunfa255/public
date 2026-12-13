#!/usr/bin/env python3
"""Auditable, reversible scientific data cleaning and provenance logger.

Reads a CSV/TSV/Excel or read-only SQLite table/query, applies explicit declarative rules
(or conservative flag-only defaults), never mutates raw inputs, never silently zero-fills
missing/censored values, and writes cleaned data plus a field-level cleaning audit JSON.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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
        uri = f"file:{input_path.resolve().as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            if sql:
                stripped = sql.strip().lstrip("(").upper()
                if not (stripped.startswith("SELECT") or stripped.startswith("WITH")):
                    raise ValueError("Only read-only SELECT/WITH SQL queries are permitted.")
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
        df = pd.read_excel(input_path, sheet_name=sheet or 0, dtype=str)
        meta["excel_sheet"] = sheet or 0
        return df, meta

    if suf == ".json":
        df = pd.read_json(input_path)
        return df, meta

    # CSV / TSV
    raw_bytes = input_path.read_bytes()
    used_enc = "utf-8"
    for enc in ("utf-8-sig", "utf-8", "gb18030", "cp1252", "latin1"):
        try:
            raw_bytes.decode(enc)
            used_enc = enc
            break
        except UnicodeDecodeError:
            continue
    sep = delimiter or ("\t" if suf == ".tsv" else None)
    df = pd.read_csv(
        input_path,
        sep=sep,
        engine="python" if sep is None else "c",
        encoding=used_enc,
        dtype=str,
        keep_default_na=False,
    )
    meta["encoding"] = used_enc
    meta["delimiter"] = sep or "auto"
    return df, meta


def try_numeric_series(series: pd.Series) -> Tuple[pd.Series, int, int]:
    """Attempt numeric conversion on non-null values; return (numeric_series, n_ok, n_fail)."""
    non_null = series.dropna()
    if len(non_null) == 0:
        return pd.to_numeric(series, errors="coerce"), 0, 0
    num = pd.to_numeric(series, errors="coerce")
    n_ok = int(num.notna().sum())
    n_fail = int(len(non_null) - n_ok)
    return num, n_ok, n_fail


def compute_mad_outliers(s: pd.Series, k: float = 3.5) -> Tuple[pd.Series, Dict[str, Any]]:
    valid = s.dropna()
    if len(valid) < 4:
        return pd.Series(False, index=s.index), {"method": "mad", "k": k, "status": "insufficient_n"}
    med = float(np.median(valid))
    mad = float(np.median(np.abs(valid - med)))
    if mad == 0.0:
        return pd.Series(False, index=s.index), {"method": "mad", "k": k, "median": med, "mad": 0.0, "status": "zero_mad"}
    mod_z = 0.6745 * (s - med) / mad
    mask = mod_z.abs() > k
    return mask.fillna(False), {"method": "mad", "k": k, "median": med, "mad": mad}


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
    parser.add_argument("--input", required=True, help="Raw input file (CSV/TSV/Excel/SQLite)")
    parser.add_argument("--table", default=None, help="SQLite table name (optional)")
    parser.add_argument("--sql", default=None, help="Read-only SQLite SELECT query (optional)")
    parser.add_argument("--sheet", default=None, help="Excel sheet name (optional)")
    parser.add_argument("--delimiter", default=None, help="Explicit delimiter for delimited text")
    parser.add_argument("--rules", default=None, help="Optional JSON rules file")
    parser.add_argument("--out-data", default="/app/work/cleaned_data.csv", help="Cleaned CSV output path")
    parser.add_argument("--out-audit", default="/app/work/cleaning_audit.json", help="Cleaning audit JSON output path")
    args = parser.parse_args()

    in_path = Path(args.input)
    out_data = Path(args.out_data)
    out_audit = Path(args.out_audit)
    out_data.parent.mkdir(parents=True, exist_ok=True)
    out_audit.parent.mkdir(parents=True, exist_ok=True)

    rules: Dict[str, Any] = {}
    if args.rules:
        rules = json.loads(Path(args.rules).read_text(encoding="utf-8"))

    warnings: List[str] = []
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
        out_audit.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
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
        out_audit.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[clean_and_audit] empty input ({raw_shape}); wrote {out_audit}")
        return 0

    # Preserve original row index for traceability
    df = df.copy()
    df.columns = [str(c).strip() for c in df.columns]
    raw_columns = list(df.columns)

    # 1. Column rename (explicit mapping)
    rename_map = rules.get("column_rename") or {}
    applied_renames = {k: v for k, v in rename_map.items() if k in df.columns}
    if applied_renames:
        df = df.rename(columns=applied_renames)
    missing_rename_keys = [k for k in rename_map if k not in raw_columns]
    if missing_rename_keys:
        warnings.append(f"Rename keys not found in raw columns: {missing_rename_keys}")

    # 2. Missing value & censored/LOD classification (never silently coerce to 0)
    extra_missing = {str(x).strip().lower() for x in (rules.get("missing_tokens") or [])}
    missing_tokens = DEFAULT_MISSING_TOKENS | extra_missing
    missing_summary: Dict[str, Any] = {}
    qc_flag_cols: List[str] = []

    for col in list(df.columns):
        s_raw = df[col]
        # Convert to stripped string representation for token inspection
        s_str = s_raw.apply(lambda x: "" if pd.isna(x) else str(x).strip())
        n_true_null = int(s_raw.isna().sum())
        sentinel_hits: Dict[str, int] = {}
        censored_indices: List[int] = []
        censored_values: Dict[str, int] = {}
        cleaned_vals: List[Any] = []

        for idx, val in enumerate(s_str):
            low = val.lower()
            if pd.isna(s_raw.iloc[idx]):
                cleaned_vals.append(np.nan)
                continue
            if low in missing_tokens:
                tok = "<EMPTY>" if val == "" else val
                sentinel_hits[tok] = sentinel_hits.get(tok, 0) + 1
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
            qc_flag_cols.append(flag_col)

        missing_summary[col] = {
            "n_raw_null": n_true_null,
            "sentinel_converted_to_na": sentinel_hits,
            "n_censored_below_lod": len(censored_indices),
            "censored_tokens": censored_values,
            "total_na_after_classification": int(df[col].isna().sum()),
            "missing_rate": round(float(df[col].isna().mean()), 6),
        }

    # 3. Type inference & explicit type casts
    type_casts = rules.get("type_casts") or {}
    type_cast_issues: Dict[str, Any] = {}
    numeric_cols: List[str] = []

    for col in list(df.columns):
        if col in qc_flag_cols:
            continue
        target_type = type_casts.get(col)
        if target_type in ("float", "int", "numeric"):
            num, n_ok, n_fail = try_numeric_series(df[col])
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
        else:
            # Auto-convert cleanly numeric columns without destroying mixed text
            num, n_ok, n_fail = try_numeric_series(df[col])
            if n_ok > 0 and n_fail == 0:
                df[col] = num
                numeric_cols.append(col)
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
        col = conv.get("column")
        if col not in df.columns:
            warnings.append(f"Unit conversion skipped; column '{col}' not found.")
            continue
        factor = float(conv.get("factor", 1.0))
        offset = float(conv.get("offset", 0.0))
        new_col = conv.get("new_column") or col
        s_num = pd.to_numeric(df[col], errors="coerce")
        if new_col == col:
            raw_backup = f"{col}__raw_orig_unit"
            df[raw_backup] = df[col]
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

    # 5. Missing value handling strategy (default: flag_only — safest & transparent)
    missing_strategy = rules.get("missing_strategy", "flag_only")
    missing_actions: List[Dict[str, Any]] = []
    if isinstance(missing_strategy, str):
        if missing_strategy == "drop_rows":
            before_n = len(df)
            data_cols = [c for c in df.columns if c not in qc_flag_cols]
            df = df.dropna(subset=data_cols).reset_index(drop=True)
            missing_actions.append({"scope": "all_columns", "strategy": "drop_rows", "rows_dropped": before_n - len(df)})
        elif missing_strategy in ("impute_median", "impute_mean"):
            for col in numeric_cols:
                n_na = int(df[col].isna().sum())
                if n_na > 0:
                    fill_val = float(df[col].median() if missing_strategy == "impute_median" else df[col].mean())
                    df[f"{col}__imputed_flag"] = df[col].isna()
                    df[col] = df[col].fillna(fill_val)
                    missing_actions.append({"column": col, "strategy": missing_strategy, "fill_value": fill_val, "n_imputed": n_na})
        else:
            missing_actions.append({"scope": "all_columns", "strategy": "flag_only", "note": "Preserved NA explicitly without imputation or zero-fill."})
    elif isinstance(missing_strategy, dict):
        for col, strat in missing_strategy.items():
            if col not in df.columns:
                continue
            n_na = int(df[col].isna().sum())
            if strat == "drop_rows" and n_na > 0:
                before_n = len(df)
                df = df.dropna(subset=[col]).reset_index(drop=True)
                missing_actions.append({"column": col, "strategy": "drop_rows", "rows_dropped": before_n - len(df)})
            elif strat in ("impute_median", "impute_mean") and n_na > 0 and col in numeric_cols:
                fill_val = float(df[col].median() if strat == "impute_median" else df[col].mean())
                df[f"{col}__imputed_flag"] = df[col].isna()
                df[col] = df[col].fillna(fill_val)
                missing_actions.append({"column": col, "strategy": strat, "fill_value": fill_val, "n_imputed": n_na})

    # 6. Duplicate detection (exact + key-based normalized near-duplicates)
    dedup_keys = rules.get("dedup_keys") or []
    dedup_keep = rules.get("dedup_keep", "first")  # "first", "last", or "flag_only"
    dedup_norm = bool(rules.get("dedup_normalize_text", True))
    valid_keys = [k for k in dedup_keys if k in df.columns]
    if dedup_keys and len(valid_keys) != len(dedup_keys):
        warnings.append(f"Some dedup_keys missing from columns: {set(dedup_keys) - set(valid_keys)}")

    data_cols_for_dedup = valid_keys if valid_keys else [c for c in df.columns if not c.endswith("__censored_raw")]
    key_frame = df[data_cols_for_dedup].copy()
    if dedup_norm:
        for c in key_frame.columns:
            if not pd.api.types.is_numeric_dtype(key_frame[c]):
                key_frame[c] = key_frame[c].astype(str).str.strip().str.lower().str.replace(r"\s+", " ", regex=True)

    dup_mask_keep = key_frame.duplicated(keep="first" if dedup_keep != "last" else "last")
    n_dup_rows = int(dup_mask_keep.sum())
    dup_indices = df.index[dup_mask_keep].tolist()
    if n_dup_rows > 0 and dedup_keep in ("first", "last"):
        df = df.loc[~dup_mask_keep].reset_index(drop=True)
        dedup_action = f"dropped_{dedup_keep}_kept"
    else:
        if n_dup_rows > 0:
            df["__duplicate_flag"] = dup_mask_keep
        dedup_action = "flagged_only" if n_dup_rows > 0 else "no_duplicates_found"

    duplicate_summary = {
        "keys_used": valid_keys if valid_keys else "all_data_columns",
        "text_normalized": dedup_norm,
        "n_duplicate_rows_detected": n_dup_rows,
        "duplicate_row_indices_sample": dup_indices[:25],
        "action": dedup_action,
    }

    # 7. Outlier detection (IQR / MAD / explicit physical bounds; default action = flag, never blind drop)
    outlier_cfg = rules.get("outlier_rules") or {}
    out_method = outlier_cfg.get("method", "iqr")
    out_k = float(outlier_cfg.get("k", 1.5 if out_method == "iqr" else 3.5))
    out_action = outlier_cfg.get("action", "flag")  # "flag", "winsorize", "drop"
    explicit_bounds = outlier_cfg.get("bounds") or {}
    target_outlier_cols = outlier_cfg.get("columns") or [c for c in numeric_cols if not c.endswith("__raw_orig_unit")]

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
        "type_cast_issues": type_cast_issues,
        "unit_conversions_applied": unit_conversions_applied,
        "duplicate_summary": duplicate_summary,
        "outlier_summary": outlier_summary,
        "rules_applied": rules or {"mode": "conservative_default_flag_only"},
        "warnings": warnings,
    }
    out_audit.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")

    total_outliers = sum(v.get("n_outliers", 0) for v in outlier_summary.values())
    print(
        f"[clean_and_audit] rows: {raw_shape[0]} -> {df.shape[0]} (removed={raw_shape[0]-df.shape[0]}), "
        f"cols: {raw_shape[1]} -> {df.shape[1]}, dups={n_dup_rows}({dedup_action}), outliers_flagged={total_outliers}"
    )
    print(f"[clean_and_audit] wrote {out_data} (sha256={cleaned_sha[:12]}) and {out_audit}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
