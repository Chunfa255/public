#!/usr/bin/env python3
"""Inspect case contract, tabular/SQLite datasets, data dictionaries, and plotting environment."""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import math
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

SCRIPT_DIR = Path(__file__).resolve().parent
RULES_PATH = SCRIPT_DIR.parent / "resources" / "viz_rules.json"

TABULAR_EXTS = {".csv", ".tsv", ".json", ".jsonl", ".xlsx", ".xls", ".parquet"}
SQLITE_EXTS = {".db", ".sqlite", ".sqlite3"}
DOC_EXTS = {".md", ".txt", ".yaml", ".yml"}
CJK_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
UNIT_PARENS_RE = re.compile(r"[\(\[（【]\s*([^()\[\]（）【】]{1,28})\s*[\)\]）】]")


def load_rules() -> Dict[str, Any]:
    if RULES_PATH.exists():
        return json.loads(RULES_PATH.read_text(encoding="utf-8"))
    return {
        "missing_sentinels": {
            "text_tokens": ["", "na", "n/a", "nan", "null", "none", "missing"],
            "lod_tokens": ["nd", "n.d.", "<lod", "<loq", "bdl"],
            "numeric_sentinels": [-999, -9999, -999.0, -9999.0, 9999],
        },
        "cjk_font_candidates": ["Noto Sans CJK SC", "WenQuanYi Micro Hei", "Microsoft YaHei", "SimHei"],
    }


def has_cjk(text: str) -> bool:
    return bool(text and CJK_RE.search(text))


def extract_unit_hint(col_name: str) -> Optional[str]:
    m = UNIT_PARENS_RE.search(str(col_name))
    if m:
        candidate = m.group(1).strip()
        if candidate and not candidate.isdigit():
            return candidate
    lower = str(col_name).lower()
    suffix_units = [
        ("_mpa", "MPa"), ("_gpa", "GPa"), ("_kpa", "kPa"), ("_pa", "Pa"),
        ("_mg_l", "mg/L"), ("_ug_ml", "ug/mL"), ("_kg_m3", "kg/m^3"),
        ("_g_l", "g/L"), ("_mol_l", "mol/L"), ("_mmol", "mmol"),
        ("_cm", "cm"), ("_mm", "mm"), ("_um", "um"), ("_nm", "nm"),
        ("_kg", "kg"), ("_days", "days"), ("_day", "day"), ("_hr", "h"),
        ("_min", "min"), ("_sec", "s"), ("_pct", "%"), ("_percent", "%"),
        ("_degc", "degC"), ("_kelvin", "K"),
    ]
    for suf, unit in suffix_units:
        if lower.endswith(suf):
            return unit
    return None


def safe_float(val: Any) -> Optional[float]:
    try:
        f = float(val)
        return None if (math.isnan(f) or math.isinf(f)) else round(f, 6)
    except Exception:
        return None


def read_tabular_file(path: Path, max_rows: int) -> Tuple[Optional[pd.DataFrame], Dict[str, Any]]:
    meta: Dict[str, Any] = {"encoding": None, "delimiter": None, "warning": None}
    ext = path.suffix.lower()
    try:
        if ext in {".csv", ".tsv"}:
            encodings = ["utf-8-sig", "utf-8", "gb18030", "latin1"]
            raw_sample = ""
            used_enc = "utf-8"
            for enc in encodings:
                try:
                    with path.open("r", encoding=enc) as fh:
                        raw_sample = fh.read(8192)
                    used_enc = enc
                    break
                except UnicodeDecodeError:
                    continue
            delim = "\t" if ext == ".tsv" else ","
            if ext == ".csv" and raw_sample:
                try:
                    dialect = csv.Sniffer().sniff(raw_sample, delimiters=",;\t|")
                    delim = dialect.delimiter
                except Exception:
                    delim = ","
            meta["encoding"] = used_enc
            meta["delimiter"] = delim
            df = pd.read_csv(
                path,
                sep=delim,
                encoding=used_enc,
                keep_default_na=False,
                nrows=max_rows,
                low_memory=False,
            )
            return df, meta
        if ext == ".jsonl":
            records = []
            with path.open("r", encoding="utf-8", errors="replace") as fh:
                for i, line in enumerate(fh):
                    if i >= max_rows:
                        break
                    line = line.strip()
                    if line:
                        records.append(json.loads(line))
            return pd.DataFrame(records), meta
        if ext == ".json":
            obj = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(obj, list) and obj and isinstance(obj[0], dict):
                return pd.DataFrame(obj[:max_rows]), meta
            if isinstance(obj, dict):
                for key in ("data", "rows", "records", "items"):
                    if isinstance(obj.get(key), list) and obj[key] and isinstance(obj[key][0], dict):
                        meta["json_root_key"] = key
                        return pd.DataFrame(obj[key][:max_rows]), meta
            meta["warning"] = "json_not_tabular_records"
            return None, meta
        if ext in {".xlsx", ".xls"}:
            df = pd.read_excel(path, nrows=max_rows)
            return df, meta
        if ext == ".parquet":
            df = pd.read_parquet(path)
            if len(df) > max_rows:
                df = df.head(max_rows)
            return df, meta
    except Exception as exc:
        meta["warning"] = f"read_error: {type(exc).__name__}: {exc}"
    return None, meta


def profile_dataframe(
    df: pd.DataFrame,
    name: str,
    source_path: str,
    rules: Dict[str, Any],
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    sentinels = rules.get("missing_sentinels", {})
    text_tokens = {str(t).strip().lower() for t in sentinels.get("text_tokens", [])}
    lod_tokens = {str(t).strip().lower() for t in sentinels.get("lod_tokens", [])}
    num_sentinels = {float(v) for v in sentinels.get("numeric_sentinels", [])}

    n_rows, n_cols = int(df.shape[0]), int(df.shape[1])
    exact_dups = int(df.duplicated().sum()) if n_rows > 0 else 0

    cjk_detected = any(has_cjk(str(c)) for c in df.columns)
    columns_profile: List[Dict[str, Any]] = []
    numeric_cols: List[str] = []
    categorical_cols: List[str] = []
    datetime_cols: List[str] = []

    for col in df.columns:
        col_str = str(col)
        s_raw = df[col]
        is_na_native = s_raw.isna()
        s_str = s_raw.astype(str).str.strip()
        s_low = s_str.str.lower()

        if not cjk_detected and n_rows > 0:
            sample_vals = s_str.head(50).tolist()
            if any(has_cjk(v) for v in sample_vals):
                cjk_detected = True

        text_missing_mask = (~is_na_native) & s_low.isin(text_tokens)
        lod_mask = (~is_na_native) & s_low.isin(lod_tokens)
        valid_mask = ~(is_na_native | text_missing_mask | lod_mask)
        s_valid_str = s_str[valid_mask]

        # Numeric parsing check
        parsed_num = pd.to_numeric(s_valid_str, errors="coerce")
        valid_count = int(valid_mask.sum())
        num_count = int(parsed_num.notna().sum())
        num_ratio = (num_count / valid_count) if valid_count > 0 else 0.0

        num_sentinel_count = 0
        col_info: Dict[str, Any] = {
            "name": col_str,
            "unit_hint": extract_unit_hint(col_str),
            "n_total": n_rows,
            "n_null_native": int(is_na_native.sum()),
            "n_text_missing": int(text_missing_mask.sum()),
            "n_lod_tokens": int(lod_mask.sum()),
            "n_numeric_sentinels": 0,
            "n_unique": int(s_valid_str.nunique()) if valid_count > 0 else 0,
        }

        if valid_count == 0:
            col_info["inferred_type"] = "all_missing"
        elif num_ratio >= 0.90:
            num_vals = parsed_num.dropna()
            sent_mask = num_vals.isin(num_sentinels)
            num_sentinel_count = int(sent_mask.sum())
            col_info["n_numeric_sentinels"] = num_sentinel_count
            clean_num = num_vals[~sent_mask]
            col_info["n_non_numeric_dirty"] = int(valid_count - num_count)

            # Decide if numeric or categorical/ID
            n_uniq = int(clean_num.nunique())
            is_int_like = bool(len(clean_num) > 0 and np.all(np.isclose(clean_num % 1, 0)))
            if re.search(r"(^id$|_id$|^index$|sample_?id|subject_?id|编号|序号)", col_str, re.I) and n_uniq >= max(5, int(0.8 * len(clean_num))):
                col_info["inferred_type"] = "id_like"
            elif is_int_like and n_uniq <= 6 and re.search(r"(class|label|group|target|type|grade|cultivar|species|level|batch|组|类)", col_str, re.I):
                col_info["inferred_type"] = "categorical_coded"
                categorical_cols.append(col_str)
            else:
                col_info["inferred_type"] = "numeric" if num_ratio == 1.0 else "mixed_numeric_text"
                numeric_cols.append(col_str)

            if len(clean_num) > 0:
                q25 = float(clean_num.quantile(0.25))
                q50 = float(clean_num.quantile(0.50))
                q75 = float(clean_num.quantile(0.75))
                iqr = q75 - q25
                iqr_outliers = int(((clean_num < q25 - 1.5 * iqr) | (clean_num > q75 + 1.5 * iqr)).sum()) if iqr > 0 else 0
                skew = float(clean_num.skew()) if len(clean_num) >= 3 else 0.0
                min_v = float(clean_num.min())
                max_v = float(clean_num.max())
                col_info["stats"] = {
                    "n_clean": int(len(clean_num)),
                    "min": safe_float(min_v),
                    "q25": safe_float(q25),
                    "median": safe_float(q50),
                    "mean": safe_float(clean_num.mean()),
                    "std": safe_float(clean_num.std(ddof=1)) if len(clean_num) > 1 else 0.0,
                    "q75": safe_float(q75),
                    "max": safe_float(max_v),
                    "iqr_outliers": iqr_outliers,
                    "skewness": safe_float(skew),
                    "all_positive": bool(min_v > 0),
                    "dynamic_range_ratio": safe_float(max_v / min_v) if min_v > 0 else None,
                }
        else:
            # Check datetime vs categorical
            dt_ratio = 0.0
            if not re.search(r"(name|species|class|group|type|category|unit|note)", col_str, re.I):
                sample_dt = s_valid_str.head(100)
                if sample_dt.str.contains(r"\d{4}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}", regex=True).mean() >= 0.7:
                    parsed_dt = pd.to_datetime(sample_dt, errors="coerce")
                    dt_ratio = float(parsed_dt.notna().mean())
            if dt_ratio >= 0.85:
                col_info["inferred_type"] = "datetime"
                datetime_cols.append(col_str)
            else:
                col_info["inferred_type"] = "categorical"
                categorical_cols.append(col_str)
                vc = s_valid_str.value_counts().head(8)
                col_info["top_values"] = {str(k): int(v) for k, v in vc.items()}
                # Check near-duplicates via case/whitespace normalization
                norm_unique = int(s_valid_str.str.lower().str.replace(r"\s+", " ", regex=True).nunique())
                if norm_unique < int(s_valid_str.nunique()):
                    col_info["case_or_whitespace_variants"] = int(s_valid_str.nunique()) - norm_unique

        col_info["total_missing_or_sentinel"] = (
            col_info["n_null_native"]
            + col_info["n_text_missing"]
            + col_info["n_lod_tokens"]
            + num_sentinel_count
        )
        columns_profile.append(col_info)

    result: Dict[str, Any] = {
        "table_name": name,
        "source_path": source_path,
        "n_rows": n_rows,
        "n_cols": n_cols,
        "exact_duplicate_rows": exact_dups,
        "contains_cjk": cjk_detected,
        "numeric_columns": numeric_cols,
        "categorical_columns": categorical_cols,
        "datetime_columns": datetime_cols,
        "columns": columns_profile,
    }
    if extra:
        result.update(extra)
    return result


def inspect_sqlite(db_path: Path, rules: Dict[str, Any], max_rows: int) -> List[Dict[str, Any]]:
    tables_out: List[Dict[str, Any]] = []
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    except Exception:
        conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT name, type, sql FROM sqlite_master "
            "WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
        objs = cur.fetchall()
        for tbl_name, obj_type, create_sql in objs:
            try:
                cur.execute(f'SELECT COUNT(*) FROM "{tbl_name}"')
                total_rows = int(cur.fetchone()[0])
                df = pd.read_sql_query(f'SELECT * FROM "{tbl_name}" LIMIT {int(max_rows)}', conn)
                prof = profile_dataframe(
                    df,
                    name=f"{db_path.name}::{tbl_name}",
                    source_path=str(db_path),
                    rules=rules,
                    extra={
                        "storage": "sqlite",
                        "sqlite_table": tbl_name,
                        "sqlite_object_type": obj_type,
                        "sqlite_total_rows": total_rows,
                        "sqlite_create_sql": (create_sql or "")[:400],
                    },
                )
                tables_out.append(prof)
            except Exception as exc:
                tables_out.append({
                    "table_name": f"{db_path.name}::{tbl_name}",
                    "source_path": str(db_path),
                    "storage": "sqlite",
                    "error": f"{type(exc).__name__}: {exc}",
                })
    finally:
        conn.close()
    return tables_out


def probe_environment(rules: Dict[str, Any]) -> Dict[str, Any]:
    pkgs = ["matplotlib", "numpy", "pandas", "scipy", "seaborn", "statsmodels", "PIL", "openpyxl", "pyarrow"]
    versions: Dict[str, Optional[str]] = {}
    for p in pkgs:
        if importlib.util.find_spec(p) is None:
            versions[p] = None
            continue
        try:
            mod = __import__(p)
            versions[p] = getattr(mod, "__version__", "installed")
        except Exception:
            versions[p] = "error"

    cjk_fonts_found: List[str] = []
    sans_fonts_found: List[str] = []
    try:
        import matplotlib.font_manager as fm

        available = {f.name for f in fm.fontManager.ttflist}
        for cand in rules.get("cjk_font_candidates", []):
            if cand in available:
                cjk_fonts_found.append(cand)
        for cand in ["DejaVu Sans", "Arial", "Liberation Sans", "Helvetica", "Calibri"]:
            if cand in available:
                sans_fonts_found.append(cand)
    except Exception:
        pass

    return {
        "python": sys.version.split()[0],
        "packages": versions,
        "cjk_fonts_available": cjk_fonts_found,
        "sans_fonts_available": sans_fonts_found,
    }


def parse_case_files(case_path: Optional[Path], task_path: Optional[Path]) -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "case_id": None,
        "output_contract_keys": [],
        "output_contract_raw": None,
        "task_language": "en",
        "task_keywords": [],
        "task_excerpt": "",
    }
    if case_path and case_path.exists():
        try:
            case_obj = json.loads(case_path.read_text(encoding="utf-8", errors="replace"))
            info["case_id"] = case_obj.get("case_id") or case_obj.get("id")
            oc = case_obj.get("output_contract")
            info["output_contract_raw"] = oc
            if isinstance(oc, dict):
                if isinstance(oc.get("required_fields"), list):
                    info["output_contract_keys"] = [str(k) for k in oc["required_fields"]]
                elif isinstance(oc.get("fields"), dict):
                    info["output_contract_keys"] = list(oc["fields"].keys())
                elif isinstance(oc.get("properties"), dict):
                    info["output_contract_keys"] = list(oc["properties"].keys())
                else:
                    info["output_contract_keys"] = [str(k) for k in oc.keys()]
            elif isinstance(oc, list):
                info["output_contract_keys"] = [str(k) for k in oc]
        except Exception as exc:
            info["case_parse_error"] = str(exc)

    if task_path and task_path.exists():
        text = task_path.read_text(encoding="utf-8", errors="replace")
        info["task_excerpt"] = text[:1200]
        if has_cjk(text):
            info["task_language"] = "zh"
        kw_map = {
            "comparison": r"(compar|group|difference|anova|t-test|mann-whitney|kruskal|组间|差异|对比|分组)",
            "relationship": r"(correlat|regress|scatter|predict|relationship|相关|回归|散点)",
            "distribution": r"(distribut|histogram|density|skew|outlier|分布|偏态|异常)",
            "trend": r"(time series|trend|over time|longitudinal|epoch|时间序列|趋势|变化)",
            "multivariate": r"(multivariate|heatmap|pca|cluster|multi-panel|多变量|热图|多面板)",
            "publication": r"(nature|science|acs|ieee|journal|300\s*dpi|single[- ]column|double[- ]column|期刊|发表|单栏|双栏)",
            "colorblind": r"(colorblind|grayscale|greyscale|色盲|灰度)",
        }
        info["task_keywords"] = [k for k, pat in kw_map.items() if re.search(pat, text, re.I)]
    return info


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect scientific visualization case inputs and environment.")
    parser.add_argument("--case", type=Path, default=Path("/input/case.json"))
    parser.add_argument("--task", type=Path, default=Path("/input/task.md"))
    parser.add_argument("--input-dir", type=Path, default=Path("/input"))
    parser.add_argument("--out", type=Path, default=Path("/app/work/case_profile.json"))
    parser.add_argument("--max-rows-sample", type=int, default=50000)
    args = parser.parse_args()

    rules = load_rules()
    case_meta = parse_case_files(args.case, args.task)
    env_info = probe_environment(rules)

    tables: List[Dict[str, Any]] = []
    docs: List[Dict[str, Any]] = []
    discovered_files: List[str] = []

    if args.input_dir.exists():
        for p in sorted(args.input_dir.rglob("*")):
            if not p.is_file():
                continue
            rel = str(p.relative_to(args.input_dir))
            discovered_files.append(rel)
            ext = p.suffix.lower()
            if p.resolve() in {
                args.case.resolve() if args.case.exists() else None,
                args.task.resolve() if args.task.exists() else None,
            }:
                continue
            if ext in SQLITE_EXTS:
                tables.extend(inspect_sqlite(p, rules, args.max_rows_sample))
            elif ext in TABULAR_EXTS:
                df, read_meta = read_tabular_file(p, args.max_rows_sample)
                if df is not None:
                    tables.append(
                        profile_dataframe(
                            df,
                            name=rel,
                            source_path=str(p),
                            rules=rules,
                            extra={"storage": ext.lstrip("."), "read_meta": read_meta},
                        )
                    )
                else:
                    docs.append({"path": str(p), "rel_path": rel, "note": read_meta.get("warning", "non_tabular")})
            elif ext in DOC_EXTS:
                preview = p.read_text(encoding="utf-8", errors="replace")[:800]
                docs.append({"path": str(p), "rel_path": rel, "size_bytes": p.stat().st_size, "preview": preview})

    any_cjk = case_meta["task_language"] == "zh" or any(t.get("contains_cjk") for t in tables)
    profile = {
        "case": case_meta,
        "environment": env_info,
        "cjk_required": any_cjk,
        "discovered_files": discovered_files,
        "datasets": tables,
        "supporting_docs": docs,
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(profile, indent=2, ensure_ascii=False), encoding="utf-8")

    # Concise stdout summary to preserve DeepSeek context budget
    print(f"[inspect_case] case_id={case_meta['case_id']} datasets={len(tables)} docs={len(docs)} cjk_required={any_cjk}")
    if case_meta["output_contract_keys"]:
        print(f"[inspect_case] output_contract_keys={case_meta['output_contract_keys']}")
    print(f"[inspect_case] cjk_fonts={env_info['cjk_fonts_available'][:3]} sans_fonts={env_info['sans_fonts_available'][:3]}")
    for t in tables[:10]:
        if "error" in t:
            print(f"  - {t['table_name']}: ERROR {t['error']}")
            continue
        miss_cols = [c["name"] for c in t["columns"] if c.get("total_missing_or_sentinel", 0) > 0]
        print(
            f"  - {t['table_name']} ({t.get('storage')}): rows={t['n_rows']} cols={t['n_cols']} "
            f"dups={t['exact_duplicate_rows']} num={len(t['numeric_columns'])} cat={len(t['categorical_columns'])} "
            f"dt={len(t['datetime_columns'])} dirty_cols={miss_cols[:5]}"
        )
    print(f"[inspect_case] profile written -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
