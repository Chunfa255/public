#!/usr/bin/env python3
"""Step 1: Inspect /input/case.json, /input/task.md, data files, SQLite schemas, and environment."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import platform
import sqlite3
import sys
from pathlib import Path
from typing import Any


DATA_EXTS = {".csv", ".tsv", ".json", ".jsonl", ".xlsx", ".xls", ".parquet"}
SQLITE_EXTS = {".db", ".sqlite", ".sqlite3"}
DOC_EXTS = {".md", ".txt", ".yaml", ".yml"}
META_HINTS = ("dict", "dictionary", "schema", "meta", "unit", "codebook", "readme", "contract")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def safe_json_load(path: Path) -> tuple[Any, str | None]:
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except Exception as exc:
        return None, str(exc)


def collect_env_versions() -> dict[str, str]:
    versions: dict[str, str] = {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "sqlite3_runtime": sqlite3.sqlite_version,
    }
    for pkg in ("numpy", "scipy", "pandas", "statsmodels", "matplotlib", "seaborn", "sklearn", "openpyxl"):
        try:
            mod = __import__(pkg)
            versions[pkg] = str(getattr(mod, "__version__", "installed"))
        except Exception:
            versions[pkg] = "not_installed"
    return versions


def inspect_sqlite(path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {
        "path": str(path),
        "size_bytes": path.stat().st_size,
        "sha256": sha256_file(path),
        "status": "ok",
        "tables": [],
        "views": [],
        "metadata_table_previews": {},
        "issues": [],
    }
    conn = None
    try:
        try:
            conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        except Exception:
            conn = sqlite3.connect(str(path))
        cur = conn.cursor()
        rows = cur.execute(
            "SELECT type, name, sql FROM sqlite_master "
            "WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY type, name"
        ).fetchall()
        for obj_type, name, create_sql in rows:
            quoted = '"' + name.replace('"', '""') + '"'
            if obj_type == "view":
                info["views"].append({"name": name, "sql": create_sql})
                continue
            try:
                row_count = int(cur.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0])
            except Exception as exc:
                row_count = -1
                info["issues"].append(f"table {name}: count failed ({exc})")

            cols = []
            try:
                pragma_rows = cur.execute(f"PRAGMA table_info({quoted})").fetchall()
                for cid, cname, ctype, notnull, dflt, pk in pragma_rows:
                    qcol = '"' + cname.replace('"', '""') + '"'
                    typeof_dist: dict[str, int] = {}
                    try:
                        for tname, cnt in cur.execute(
                            f"SELECT typeof({qcol}), COUNT(*) FROM {quoted} GROUP BY typeof({qcol})"
                        ).fetchall():
                            typeof_dist[str(tname)] = int(cnt)
                    except Exception:
                        pass
                    non_null_types = [k for k in typeof_dist if k != "null"]
                    mixed_type = len(non_null_types) > 1
                    numeric_as_text = False
                    if non_null_types == ["text"]:
                        try:
                            sample_vals = [
                                str(r[0]).strip()
                                for r in cur.execute(
                                    f"SELECT {qcol} FROM {quoted} WHERE {qcol} IS NOT NULL LIMIT 30"
                                ).fetchall()
                            ]
                            if sample_vals:
                                num_hits = 0
                                for sv in sample_vals:
                                    try:
                                        float(sv)
                                        num_hits += 1
                                    except Exception:
                                        pass
                                if num_hits / len(sample_vals) >= 0.7:
                                    numeric_as_text = True
                        except Exception:
                            pass
                    col_entry = {
                        "name": cname,
                        "declared_type": ctype or "",
                        "not_null": bool(notnull),
                        "primary_key": bool(pk),
                        "typeof_distribution": typeof_dist,
                        "mixed_storage_types": mixed_type,
                        "numeric_stored_as_text": numeric_as_text,
                    }
                    if mixed_type:
                        info["issues"].append(
                            f"sqlite:{path.name}:{name}.{cname} has mixed SQLite storage types {typeof_dist}"
                        )
                    elif numeric_as_text:
                        info["issues"].append(
                            f"sqlite:{path.name}:{name}.{cname} stores numeric-like values as TEXT {typeof_dist}"
                        )
                    cols.append(col_entry)
            except Exception as exc:
                info["issues"].append(f"table {name}: PRAGMA table_info failed ({exc})")

            fks = []
            try:
                for fk in cur.execute(f"PRAGMA foreign_key_list({quoted})").fetchall():
                    fks.append({"from": fk[3], "to_table": fk[2], "to_col": fk[4]})
            except Exception:
                pass

            sample_rows = []
            try:
                col_names = [c["name"] for c in cols]
                for r in cur.execute(f"SELECT * FROM {quoted} LIMIT 3").fetchall():
                    sample_rows.append(dict(zip(col_names, [str(v) if isinstance(v, bytes) else v for v in r])))
            except Exception:
                pass

            info["tables"].append(
                {
                    "name": name,
                    "row_count": row_count,
                    "columns": cols,
                    "foreign_keys": fks,
                    "sample_rows": sample_rows,
                }
            )
            if any(h in name.lower() for h in META_HINTS) and 0 < row_count <= 80:
                try:
                    col_names = [c["name"] for c in cols]
                    meta_rows = [
                        dict(zip(col_names, [str(v) if isinstance(v, bytes) else v for v in r]))
                        for r in cur.execute(f"SELECT * FROM {quoted} LIMIT 80").fetchall()
                    ]
                    info["metadata_table_previews"][name] = meta_rows
                except Exception:
                    pass
    except Exception as exc:
        info["status"] = "db_error"
        info["error"] = str(exc)
        info["issues"].append(f"Failed to open SQLite database {path.name}: {exc}")
    finally:
        if conn is not None:
            conn.close()
    return info


def inspect_tabular_file(path: Path) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "path": str(path),
        "ext": path.suffix.lower(),
        "size_bytes": path.stat().st_size,
        "sha256": sha256_file(path),
        "status": "ok",
    }
    ext = path.suffix.lower()
    try:
        if ext in {".csv", ".tsv"}:
            delim = "\t" if ext == ".tsv" else ","
            with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as f:
                sample_text = f.read(8192)
                f.seek(0)
                if ext == ".csv":
                    try:
                        dialect = csv.Sniffer().sniff(sample_text, delimiters=",;\t|")
                        delim = dialect.delimiter
                    except Exception:
                        delim = ","
                reader = csv.reader(f, delimiter=delim)
                header = next(reader, [])
                rows = []
                total_rows = 0
                for row in reader:
                    total_rows += 1
                    if len(rows) < 3:
                        rows.append(dict(zip(header, row)))
            entry.update(
                {
                    "delimiter": delim,
                    "row_count": total_rows,
                    "columns": header,
                    "column_count": len(header),
                    "sample_rows": rows,
                }
            )
        elif ext == ".json":
            obj, err = safe_json_load(path)
            if err:
                entry["status"] = "parse_error"
                entry["error"] = err
            elif isinstance(obj, list):
                entry["structure"] = "json_records"
                entry["row_count"] = len(obj)
                if obj and isinstance(obj[0], dict):
                    entry["columns"] = list(obj[0].keys())
                    entry["sample_rows"] = obj[:3]
            elif isinstance(obj, dict):
                entry["structure"] = "json_object"
                entry["top_keys"] = list(obj.keys())[:30]
        elif ext == ".jsonl":
            rows = []
            total_rows = 0
            with path.open("r", encoding="utf-8-sig", errors="replace") as f:
                for line in f:
                    s = line.strip()
                    if not s:
                        continue
                    total_rows += 1
                    if len(rows) < 3:
                        try:
                            rows.append(json.loads(s))
                        except Exception:
                            rows.append({"raw": s[:200]})
            entry["row_count"] = total_rows
            if rows and isinstance(rows[0], dict):
                entry["columns"] = list(rows[0].keys())
            entry["sample_rows"] = rows
        elif ext in {".xlsx", ".xls", ".parquet"}:
            import pandas as pd  # type: ignore

            if ext == ".parquet":
                df = pd.read_parquet(path)
                entry["row_count"] = int(len(df))
                entry["columns"] = [str(c) for c in df.columns]
                entry["sample_rows"] = df.head(3).to_dict(orient="records")
            else:
                xl = pd.ExcelFile(path)
                sheets = {}
                for sh in xl.sheet_names:
                    df = xl.parse(sh)
                    sheets[sh] = {
                        "row_count": int(len(df)),
                        "columns": [str(c) for c in df.columns],
                        "sample_rows": df.head(2).to_dict(orient="records"),
                    }
                entry["sheets"] = sheets
    except Exception as exc:
        entry["status"] = "inspect_error"
        entry["error"] = str(exc)
    return entry


def extract_output_contract(case_obj: Any) -> dict[str, Any]:
    if not isinstance(case_obj, dict):
        return {"present": False, "fields": []}
    for key in ("output_contract", "outputContract", "expected_output", "result_schema"):
        val = case_obj.get(key)
        if isinstance(val, dict):
            fields = list(val.get("required_fields", [])) or list(val.get("fields", [])) or list(val.keys())
            return {"present": True, "source_key": key, "fields": fields, "raw": val}
        if isinstance(val, list):
            return {"present": True, "source_key": key, "fields": val, "raw": val}
    return {"present": False, "fields": []}


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect case contract, data files, SQLite DBs, and environment.")
    parser.add_argument("--case", default="/input/case.json", help="Path to case.json")
    parser.add_argument("--task", default="/input/task.md", help="Path to task.md")
    parser.add_argument("--input-dir", default="/input", help="Root input directory to scan")
    parser.add_argument("--out", default="/app/work/case_brief.json", help="Output JSON path")
    args = parser.parse_args()

    case_path = Path(args.case)
    task_path = Path(args.task)
    input_dir = Path(args.input_dir)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    case_obj: Any = None
    case_error = None
    if case_path.exists():
        case_obj, case_error = safe_json_load(case_path)
    else:
        case_error = f"Missing {case_path}"

    case_id = None
    if isinstance(case_obj, dict):
        for k in ("case_id", "caseId", "id"):
            if case_obj.get(k):
                case_id = str(case_obj[k])
                break

    task_text = ""
    if task_path.exists():
        task_text = task_path.read_text(encoding="utf-8", errors="replace")

    sqlite_files = []
    tabular_files = []
    doc_files = []
    other_files = []

    if input_dir.exists():
        for root, dirs, files in os.walk(input_dir):
            dirs.sort()
            for fname in sorted(files):
                fpath = Path(root) / fname
                rel = fpath.relative_to(input_dir).as_posix()
                ext = fpath.suffix.lower()
                if ext in SQLITE_EXTS:
                    sqlite_files.append(inspect_sqlite(fpath))
                elif ext in DATA_EXTS and fpath.resolve() != case_path.resolve():
                    tabular_files.append(inspect_tabular_file(fpath))
                elif ext in DOC_EXTS:
                    is_meta = any(h in fname.lower() for h in META_HINTS)
                    doc_entry: dict[str, Any] = {
                        "path": str(fpath),
                        "rel_path": rel,
                        "size_bytes": fpath.stat().st_size,
                        "is_metadata_hint": is_meta,
                    }
                    if is_meta and fpath.stat().st_size <= 20000:
                        doc_entry["preview"] = fpath.read_text(encoding="utf-8", errors="replace")[:4000]
                    doc_files.append(doc_entry)
                else:
                    other_files.append({"path": str(fpath), "rel_path": rel, "size_bytes": fpath.stat().st_size})

    brief = {
        "case_id": case_id,
        "case_json_path": str(case_path),
        "case_json_error": case_error,
        "case_top_keys": list(case_obj.keys()) if isinstance(case_obj, dict) else [],
        "output_contract": extract_output_contract(case_obj),
        "task_md_path": str(task_path),
        "task_md_chars": len(task_text),
        "task_md_preview": task_text[:1500],
        "environment": collect_env_versions(),
        "sqlite_databases": sqlite_files,
        "tabular_files": tabular_files,
        "doc_files": doc_files,
        "other_files": other_files,
    }

    out_path.write_text(json.dumps(brief, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    # Concise stdout summary for token efficiency
    print(f"[inspect_case] case_id={case_id} | output_contract_fields={brief['output_contract']['fields']}")
    print(f"[inspect_case] sqlite_dbs={len(sqlite_files)} | tabular_files={len(tabular_files)} | docs={len(doc_files)}")
    for db in sqlite_files:
        tnames = [f"{t['name']}({t['row_count']})" for t in db.get("tables", [])]
        print(f"  - SQLite {Path(db['path']).name}: status={db['status']} tables={tnames} issues={len(db.get('issues', []))}")
    for tf in tabular_files:
        print(f"  - Table {Path(tf['path']).name}: status={tf['status']} rows={tf.get('row_count')} cols={tf.get('column_count')}")
    print(f"[inspect_case] wrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
