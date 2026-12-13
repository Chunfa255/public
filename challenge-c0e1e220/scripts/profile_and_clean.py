#!/usr/bin/env python3
"""Step 2: Profile & non-destructively clean tabular/SQLite data with full audit logs and sensitivity views."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sqlite3
from pathlib import Path
from typing import Any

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
}
SUSPECT_NUMERIC_SENTINELS = {-999.0, -9999.0, -99999.0, 9999.0, 99999.0}
ID_COL_PATTERNS = re.compile(r"(^id$|_id$|^record_?id$|^sample_?id$|^subject_?id$|^patient_?id$|^row_?id$|^uid$)", re.I)
UNIT_VALUE_RE = re.compile(r"^\s*([<>≤≥]=?)?\s*([-+]?\d+(?:,\d{3})*(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*([a-zA-Z%µμ°/²³^0-9\-\(\)]*)\s*$")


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
        df = pd.read_csv(input_path, dtype=object, keep_default_na=False)
    elif ext == ".tsv":
        df = pd.read_csv(input_path, sep="\t", dtype=object, keep_default_na=False)
    elif ext == ".json":
        raw = json.loads(input_path.read_text(encoding="utf-8"))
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


def parse_column_values(
    series: pd.Series, col_name: str, extra_missing: set[str], treat_numeric_sentinels: bool
) -> tuple[pd.Series, dict[str, Any]]:
    """Inspect and coerce a raw column without silent corruption."""
    missing_tokens = DEFAULT_MISSING_STRINGS | {m.lower() for m in extra_missing}
    n_total = len(series)
    sentinel_counts: dict[str, int] = {}
    parsed_nums: list[float | None] = []
    unit_counts: dict[str, int] = {}
    censored_examples: list[dict[str, Any]] = []
    non_numeric_tokens: dict[str, int] = {}
    clean_strings: list[Any] = []

    n_valid_raw = 0
    n_numeric_ok = 0

    for idx, val in enumerate(series.tolist()):
        if val is None or (isinstance(val, float) and math.isnan(val)):
            sentinel_counts["<null>"] = sentinel_counts.get("<null>", 0) + 1
            parsed_nums.append(np.nan)
            clean_strings.append(np.nan)
            continue

        if isinstance(val, (int, float, np.integer, np.floating)) and not isinstance(val, bool):
            fval = float(val)
            if treat_numeric_sentinels and fval in SUSPECT_NUMERIC_SENTINELS:
                key = str(int(fval)) if fval.is_integer() else str(fval)
                sentinel_counts[key] = sentinel_counts.get(key, 0) + 1
                parsed_nums.append(np.nan)
                clean_strings.append(np.nan)
                continue
            n_valid_raw += 1
            n_numeric_ok += 1
            parsed_nums.append(fval)
            clean_strings.append(fval)
            continue

        s = str(val).strip()
        if s.lower() in missing_tokens:
            key = s if s else "<empty>"
            sentinel_counts[key] = sentinel_counts.get(key, 0) + 1
            parsed_nums.append(np.nan)
            clean_strings.append(np.nan)
            continue

        n_valid_raw += 1
        m = UNIT_VALUE_RE.match(s)
        if m:
            comp, num_txt, unit_txt = m.group(1), m.group(2), m.group(3)
            fval = float(num_txt.replace(",", ""))
            if treat_numeric_sentinels and not comp and not unit_txt and fval in SUSPECT_NUMERIC_SENTINELS:
                sentinel_counts[s] = sentinel_counts.get(s, 0) + 1
                parsed_nums.append(np.nan)
                clean_strings.append(np.nan)
                continue
            if comp:
                censored_examples.append({"row": idx, "raw": s})
                non_numeric_tokens[s] = non_numeric_tokens.get(s, 0) + 1
                parsed_nums.append(np.nan)
                clean_strings.append(s)
            else:
                n_numeric_ok += 1
                if unit_txt:
                    unit_counts[unit_txt] = unit_counts.get(unit_txt, 0) + 1
                parsed_nums.append(fval)
                clean_strings.append(s)
        else:
            non_numeric_tokens[s] = non_numeric_tokens.get(s, 0) + 1
            parsed_nums.append(np.nan)
            clean_strings.append(s)

    numeric_ratio = (n_numeric_ok / n_valid_raw) if n_valid_raw > 0 else 0.0
    inferred_kind = "numeric" if (n_numeric_ok > 0 and numeric_ratio >= 0.8) else "categorical_or_text"

    issues: list[str] = []
    if inferred_kind == "numeric":
        out_series = pd.Series(parsed_nums, index=series.index, dtype="float64")
        if len(unit_counts) > 1:
            issues.append(
                f"MIXED_UNITS_DETECTED in column '{col_name}': {unit_counts} — numeric values extracted without silent unit conversion; verify and harmonize units before inference!"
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

    # Detect numeric sentinels present in raw numeric column even if not yet converted
    n_missing_final = int(out_series.isna().sum())
    missing_rate = (n_missing_final / n_total) if n_total > 0 else 0.0
    if missing_rate >= 0.2:
        issues.append(f"High missingness in '{col_name}': {n_missing_final}/{n_total} ({missing_rate:.1%})")

    col_report: dict[str, Any] = {
        "column": col_name,
        "inferred_kind": inferred_kind,
        "n_total": n_total,
        "n_valid": n_total - n_missing_final,
        "n_missing": n_missing_final,
        "missing_rate": round(missing_rate, 6),
        "missing_sentinels_detected": sentinel_counts,
        "embedded_units_detected": unit_counts,
        "non_numeric_tokens_in_numeric_col": dict(list(non_numeric_tokens.items())[:10]) if inferred_kind == "numeric" else {},
        "censored_count": len(censored_examples),
        "issues": issues,
    }
    if inferred_kind == "numeric":
        valid = out_series.dropna()
        if len(valid) > 0:
            std_val = float(valid.std(ddof=1)) if len(valid) > 1 else 0.0
            col_report["summary_raw_numeric"] = {
                "min": float(valid.min()),
                "median": float(valid.median()),
                "max": float(valid.max()),
                "mean": float(valid.mean()),
                "sd": std_val,
                "zero_variance": bool(len(valid) > 1 and std_val == 0.0),
                "n_unique": int(valid.nunique()),
            }
            if len(valid) < 3:
                col_report["issues"].append(f"Insufficient sample size in '{col_name}': n_valid={len(valid)} < 3")
            elif std_val == 0.0:
                col_report["issues"].append(f"Zero variance in '{col_name}': all valid values equal {float(valid.iloc[0])}")
    else:
        valid = out_series.dropna()
        vc = valid.value_counts()
        col_report["n_unique"] = int(vc.shape[0])
        col_report["top_values"] = {str(k): int(v) for k, v in vc.head(10).items()}

    return out_series, col_report


def detect_outliers_series(s: pd.Series) -> dict[str, Any]:
    valid = s.dropna()
    if len(valid) < 4:
        return {"status": "skipped_n_lt_4", "iqr_1_5_indices": [], "iqr_3_0_indices": [], "mad_3_5_indices": []}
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
    return {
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Profile and non-destructively clean data with audit trail.")
    parser.add_argument("--input", required=True, help="Path to CSV/TSV/JSON/Excel/Parquet or SQLite DB")
    parser.add_argument("--table", default=None, help="SQLite table name")
    parser.add_argument("--sql", default=None, help="Optional SQLite query")
    parser.add_argument("--sheet", default=None, help="Optional Excel sheet name")
    parser.add_argument("--id-cols", default="", help="Comma-separated unique ID column names (if any)")
    parser.add_argument("--group-cols", default="", help="Comma-separated grouping column names")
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

    raw_df, source_meta = load_source(input_path, args.table, args.sql, args.sheet)
    raw_df = raw_df.reset_index(drop=True)
    raw_df.columns = [str(c).strip() for c in raw_df.columns]

    extra_missing = {x.strip() for x in args.extra_missing.split(",") if x.strip()}
    explicit_id_cols = [x.strip() for x in args.id_cols.split(",") if x.strip() and x.strip() in raw_df.columns]
    inferred_id_cols = [c for c in raw_df.columns if ID_COL_PATTERNS.search(c)]
    id_cols = explicit_id_cols or inferred_id_cols
    group_cols = [x.strip() for x in args.group_cols.split(",") if x.strip() and x.strip() in raw_df.columns]

    # Step A: Parse columns without silent distortion
    parsed_df = pd.DataFrame(index=raw_df.index)
    col_reports = []
    cleaning_rules: list[dict[str, Any]] = []
    global_warnings: list[str] = []

    for col in raw_df.columns:
        parsed_s, rep = parse_column_values(
            raw_df[col],
            col_name=col,
            extra_missing=extra_missing,
            treat_numeric_sentinels=not args.no_numeric_sentinels,
        )
        parsed_df[col] = parsed_s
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

    # Step B: Duplicate diagnostics (full-row vs ID-based)
    exact_dup_mask = parsed_df.duplicated(keep="first")
    exact_dup_indices = parsed_df.index[exact_dup_mask].tolist()
    id_dup_indices: list[int] = []
    if id_cols:
        id_valid_mask = parsed_df[id_cols].notna().all(axis=1)
        id_dup_mask = id_valid_mask & parsed_df.duplicated(subset=id_cols, keep="first")
        id_dup_indices = parsed_df.index[id_dup_mask].tolist()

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
        if id_dup_indices:
            clean_df = parsed_df.drop(index=id_dup_indices).reset_index(drop=True)
            dup_action = f"auto_dropped_id_duplicates_on_{id_cols}"
            dropped_dup_indices = id_dup_indices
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
                "dropped_original_row_indices": dropped_dup_indices[:50],
            }
        )

    # Save exact-dedup sensitivity dataset whenever exact duplicates exist
    dedup_df = parsed_df.drop(index=exact_dup_indices).reset_index(drop=True) if exact_dup_indices else clean_df.copy()

    # Step C: Outlier diagnostics (never silently dropped in primary clean_df)
    numeric_cols = [r["column"] for r in col_reports if r["inferred_kind"] == "numeric" and r["column"] not in id_cols]
    outlier_report: dict[str, Any] = {"overall": {}, "by_group": {}}
    any_outlier_rows: set[int] = set()
    for ncol in numeric_cols:
        od = detect_outliers_series(clean_df[ncol])
        outlier_report["overall"][ncol] = od
        any_outlier_rows.update(od.get("union_indices", []))
        if group_cols:
            gcol = group_cols[0]
            per_g = {}
            for gval, gdf in clean_df.groupby(gcol, dropna=True):
                per_g[str(gval)] = detect_outliers_series(gdf[ncol])
            outlier_report["by_group"][f"{ncol}_by_{gcol}"] = per_g

    no_outliers_df = clean_df.drop(index=sorted(any_outlier_rows)).reset_index(drop=True) if any_outlier_rows else clean_df.copy()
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

    profile_path.write_text(json.dumps(json_safe(profile), ensure_ascii=False, indent=2), encoding="utf-8")
    rules_path.write_text(json.dumps(json_safe(cleaning_rules), ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        f"[profile_and_clean] raw={raw_df.shape[0]}x{raw_df.shape[1]} -> clean={clean_df.shape[0]}x{clean_df.shape[1]} "
        f"| exact_dups={len(exact_dup_indices)} | id_dups={len(id_dup_indices)} | outlier_rows={len(any_outlier_rows)}"
    )
    if global_warnings:
        print(f"[profile_and_clean] warnings ({len(global_warnings)}): {global_warnings[:3]}")
    print(f"[profile_and_clean] wrote {profile_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
