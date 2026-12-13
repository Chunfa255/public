#!/usr/bin/env python3
"""Inspect case contract, input files, tabular schemas, SQLite databases, and Python environment.

Produces a compact, machine-readable brief (/app/work/case_brief.json) with minimal stdout
to preserve agent context and step budget inside Harbor sandboxes.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import importlib
import json
import os
import platform
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SENTINEL_MISSING = {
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
CENSORED_PREFIXES = ("<", "≤", "<=", "nd", "n.d.", "blq", "bdl", "lod", "loq")
MAX_PROFILE_BYTES = 50 * 1024 * 1024


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def probe_environment() -> Dict[str, Any]:
    pkgs = ["numpy", "pandas", "scipy", "matplotlib", "statsmodels", "sklearn", "openpyxl", "pyarrow"]
    versions: Dict[str, Optional[str]] = {}
    for pkg in pkgs:
        try:
            mod = importlib.import_module(pkg)
            versions[pkg] = getattr(mod, "__version__", "installed")
        except Exception:
            versions[pkg] = None
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "sqlite3_version": sqlite3.sqlite_version,
        "packages": versions,
    }


def detect_encoding_and_read_lines(path: Path, max_bytes: int = 131072) -> Tuple[str, str]:
    raw = path.read_bytes()[:max_bytes]
    for enc in ("utf-8-sig", "utf-8", "gb18030", "cp1252", "latin1"):
        try:
            return enc, raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return "latin1", raw.decode("latin1", errors="replace")


def detect_delimiter(sample: str, suffix: str) -> str:
    if suffix.lower() == ".tsv":
        return "\t"
    lines = [ln for ln in sample.splitlines() if ln.strip()][:20]
    if not lines:
        return ","
    try:
        dialect = csv.Sniffer().sniff("\n".join(lines), delimiters=",\t;|")
        return dialect.delimiter
    except Exception:
        first = lines[0]
        counts = {d: first.count(d) for d in (",", "\t", ";", "|")}
        best = max(counts, key=counts.get)
        return best if counts[best] > 0 else ","


def is_float(val: str) -> bool:
    try:
        float(val)
        return True
    except ValueError:
        return False


def profile_delimited(path: Path) -> Dict[str, Any]:
    size = path.stat().st_size
    info: Dict[str, Any] = {
        "kind": "tabular_delimited",
        "path": str(path),
        "size_bytes": size,
        "sha256": sha256_file(path),
    }
    if size == 0:
        info["status"] = "empty_file"
        info["row_count"] = 0
        info["columns"] = []
        return info
    if size > MAX_PROFILE_BYTES:
        info["status"] = "too_large_for_full_scan"
        return info

    enc, sample = detect_encoding_and_read_lines(path)
    delim = detect_delimiter(sample, path.suffix)
    info["encoding"] = enc
    info["delimiter"] = delim

    rows: List[List[str]] = []
    with path.open("r", encoding=enc, errors="replace", newline="") as f:
        reader = csv.reader(f, delimiter=delim)
        for row in reader:
            rows.append(row)

    if not rows:
        info["status"] = "empty_table"
        info["row_count"] = 0
        info["columns"] = []
        return info

    header = [h.strip() for h in rows[0]]
    data_rows = rows[1:]
    n_rows = len(data_rows)
    n_cols = len(header)
    ragged_rows = sum(1 for r in data_rows if len(r) != n_cols)

    row_tuples = [tuple(c.strip() for c in r) for r in data_rows]
    exact_duplicates = n_rows - len(set(row_tuples))

    col_profiles: List[Dict[str, Any]] = []
    for idx, col in enumerate(header):
        vals = [r[idx].strip() if idx < len(r) else "" for r in data_rows]
        sentinel_counts: Dict[str, int] = {}
        censored_count = 0
        numeric_vals: List[float] = []
        non_empty_non_sentinel: List[str] = []

        for v in vals:
            low = v.lower()
            if low in SENTINEL_MISSING:
                key = "<EMPTY>" if v == "" else v
                sentinel_counts[key] = sentinel_counts.get(key, 0) + 1
                continue
            if low.startswith(CENSORED_PREFIXES) and not is_float(v):
                censored_count += 1
                continue
            non_empty_non_sentinel.append(v)
            if is_float(v):
                fv = float(v)
                if fv == fv:  # not NaN
                    numeric_vals.append(fv)

        n_valid = len(non_empty_non_sentinel)
        n_num = len(numeric_vals)
        n_unique = len(set(non_empty_non_sentinel))
        if n_valid == 0:
            inferred_type = "all_missing"
        elif n_num == n_valid:
            inferred_type = "numeric"
        elif n_num > 0:
            inferred_type = "mixed_numeric_text"
        else:
            inferred_type = "categorical_or_text"

        cp: Dict[str, Any] = {
            "name": col,
            "inferred_type": inferred_type,
            "n_valid": n_valid,
            "n_missing_or_sentinel": sum(sentinel_counts.values()),
            "sentinel_breakdown": sentinel_counts,
            "n_censored_or_lod": censored_count,
            "n_unique": n_unique,
            "candidate_key": bool(n_rows > 0 and n_unique == n_rows and sum(sentinel_counts.values()) == 0),
        }
        if n_num > 0:
            s_nums = sorted(numeric_vals)
            cp["numeric_min"] = s_nums[0]
            cp["numeric_max"] = s_nums[-1]
            cp["numeric_median"] = s_nums[n_num // 2]
            cp["n_zeros"] = sum(1 for x in numeric_vals if x == 0.0)
            if n_num < n_valid:
                bad_samples = [v for v in non_empty_non_sentinel if not is_float(v)][:5]
                cp["non_numeric_samples"] = bad_samples
        else:
            cp["sample_values"] = list(dict.fromkeys(non_empty_non_sentinel))[:5]
        col_profiles.append(cp)

    info.update(
        {
            "status": "ok",
            "row_count": n_rows,
            "col_count": n_cols,
            "ragged_rows": ragged_rows,
            "exact_duplicate_rows": exact_duplicates,
            "columns": col_profiles,
            "sample_rows": [dict(zip(header, r)) for r in data_rows[:3]],
        }
    )
    return info


def profile_sqlite(path: Path) -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "kind": "sqlite_database",
        "path": str(path),
        "size_bytes": path.stat().st_size,
        "sha256": sha256_file(path),
        "tables": [],
    }
    uri = f"file:{path.resolve().as_posix()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except Exception as exc:
        info["status"] = "open_error"
        info["error"] = str(exc)
        return info

    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT type, name, sql FROM sqlite_master "
            "WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY type, name"
        )
        objs = cur.fetchall()
        for obj_type, name, ddl in objs:
            qname = '"' + name.replace('"', '""') + '"'
            try:
                cur.execute(f"PRAGMA table_info({qname})")
                cols_meta = cur.fetchall()
                cur.execute(f"SELECT COUNT(*) FROM {qname}")
                row_count = cur.fetchone()[0]
                col_names = [c[1] for c in cols_meta]
                col_info = []
                for cid, cname, ctype, notnull, dflt, pk in cols_meta:
                    qc = '"' + cname.replace('"', '""') + '"'
                    cur.execute(f"SELECT COUNT(*) FROM {qname} WHERE {qc} IS NULL OR TRIM(CAST({qc} AS TEXT)) = ''")
                    n_null = cur.fetchone()[0]
                    col_info.append(
                        {
                            "name": cname,
                            "declared_type": ctype or "",
                            "primary_key": bool(pk),
                            "n_null_or_blank": n_null,
                        }
                    )
                cur.execute(f"SELECT * FROM {qname} LIMIT 3")
                samples = [dict(zip(col_names, r)) for r in cur.fetchall()]
                info["tables"].append(
                    {
                        "object_type": obj_type,
                        "name": name,
                        "row_count": row_count,
                        "columns": col_info,
                        "ddl": ddl,
                        "sample_rows": samples,
                    }
                )
            except Exception as exc:
                info["tables"].append({"object_type": obj_type, "name": name, "error": str(exc)})
        info["status"] = "ok"
    finally:
        conn.close()
    return info


def profile_json_file(path: Path) -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "kind": "json",
        "path": str(path),
        "size_bytes": path.stat().st_size,
        "sha256": sha256_file(path),
    }
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        if isinstance(data, dict):
            info["top_level_type"] = "object"
            info["top_level_keys"] = list(data.keys())[:30]
        elif isinstance(data, list):
            info["top_level_type"] = "array"
            info["length"] = len(data)
            if data and isinstance(data[0], dict):
                info["item_keys"] = list(data[0].keys())[:30]
        else:
            info["top_level_type"] = type(data).__name__
        info["status"] = "ok"
    except Exception as exc:
        info["status"] = "parse_error"
        info["error"] = str(exc)
    return info


def profile_excel(path: Path) -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "kind": "excel",
        "path": str(path),
        "size_bytes": path.stat().st_size,
        "sha256": sha256_file(path),
    }
    try:
        import pandas as pd  # type: ignore

        xl = pd.ExcelFile(path)
        sheets = []
        for sname in xl.sheet_names:
            df = xl.parse(sname)
            sheets.append(
                {
                    "sheet": sname,
                    "row_count": int(len(df)),
                    "col_count": int(len(df.columns)),
                    "columns": [str(c) for c in df.columns],
                    "null_counts": {str(c): int(df[c].isna().sum()) for c in df.columns},
                }
            )
        info["status"] = "ok"
        info["sheets"] = sheets
    except Exception as exc:
        info["status"] = "excel_read_error"
        info["error"] = str(exc)
    return info


def extract_contract(case_obj: Dict[str, Any]) -> Dict[str, Any]:
    contract = case_obj.get("output_contract") or case_obj.get("expected_output") or {}
    return {
        "case_id": case_obj.get("case_id") or case_obj.get("id") or "unknown",
        "title": case_obj.get("title") or case_obj.get("name") or "",
        "output_contract": contract,
        "case_keys": list(case_obj.keys()),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Profile Harbor case inputs, tabular files, and SQLite DBs.")
    parser.add_argument("--case", default="/input/case.json", help="Path to case.json")
    parser.add_argument("--task", default="/input/task.md", help="Path to task.md")
    parser.add_argument("--input-dir", default="/input", help="Input root directory to scan")
    parser.add_argument("--out", default="/app/work/case_brief.json", help="Output brief JSON path")
    args = parser.parse_args()

    case_path = Path(args.case)
    task_path = Path(args.task)
    input_dir = Path(args.input_dir)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    case_obj: Dict[str, Any] = {}
    warnings: List[str] = []
    if case_path.exists():
        try:
            case_obj = json.loads(case_path.read_text(encoding="utf-8", errors="replace"))
        except Exception as exc:
            warnings.append(f"Failed to parse {case_path}: {exc}")
    else:
        warnings.append(f"Case file not found: {case_path}")

    task_preview = ""
    if task_path.exists():
        text = task_path.read_text(encoding="utf-8", errors="replace")
        task_preview = text[:2000]
    else:
        warnings.append(f"Task markdown not found: {task_path}")

    discovered: List[Dict[str, Any]] = []
    if input_dir.exists():
        for p in sorted(input_dir.rglob("*")):
            if not p.is_file():
                continue
            rel = str(p.relative_to(input_dir)).replace("\\", "/")
            suf = p.suffix.lower()
            if suf in (".csv", ".tsv", ".dat"):
                prof = profile_delimited(p)
            elif suf in (".sqlite", ".sqlite3", ".db"):
                prof = profile_sqlite(p)
            elif suf in (".xlsx", ".xls"):
                prof = profile_excel(p)
            elif suf == ".json":
                prof = profile_json_file(p)
            else:
                prof = {
                    "kind": "text_or_other",
                    "path": str(p),
                    "size_bytes": p.stat().st_size,
                    "sha256": sha256_file(p) if p.stat().st_size <= MAX_PROFILE_BYTES else None,
                    "status": "listed",
                }
            prof["relative_path"] = rel
            discovered.append(prof)
    else:
        warnings.append(f"Input directory not found: {input_dir}")

    brief = {
        "contract": extract_contract(case_obj),
        "environment": probe_environment(),
        "task_preview": task_preview,
        "input_files": discovered,
        "warnings": warnings,
    }
    out_path.write_text(json.dumps(brief, ensure_ascii=False, indent=2), encoding="utf-8")

    # Concise stdout summary (trajectory-budget friendly)
    tabular_n = sum(1 for f in discovered if f.get("kind") in ("tabular_delimited", "excel"))
    sqlite_n = sum(1 for f in discovered if f.get("kind") == "sqlite_database")
    print(f"[inspect_case] case_id={brief['contract']['case_id']} files={len(discovered)} tabular={tabular_n} sqlite={sqlite_n}")
    for f in discovered:
        if f.get("kind") == "tabular_delimited":
            print(
                f"  - CSV/TSV {f['relative_path']}: rows={f.get('row_count')} cols={f.get('col_count')} "
                f"dups={f.get('exact_duplicate_rows')} enc={f.get('encoding')}"
            )
        elif f.get("kind") == "sqlite_database":
            tnames = [f"{t['name']}({t.get('row_count', '?')})" for t in f.get("tables", [])]
            print(f"  - SQLite {f['relative_path']}: tables=[{', '.join(tnames)}]")
    print(f"[inspect_case] wrote {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
