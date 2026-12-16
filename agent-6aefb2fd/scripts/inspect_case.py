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
import math
import os
import platform
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

sys.dont_write_bytecode = True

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
UNIT_VALUE_RE = re.compile(
    r"^\s*([-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?)\s*([A-Za-z%°µμΩ/][A-Za-z0-9%°µμΩ/^._-]{0,14})\s*$"
)
UNICODE_MINUS_TRANS = str.maketrans({"\u2212": "-", "\u2013": "-", "\u2014": "-", "\uff0d": "-"})


def sanitize_json(obj: Any) -> Any:
    """Recursively replace NaN/Inf/bytes with RFC 8259 JSON-safe values."""
    if isinstance(obj, dict):
        return {str(k): sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_json(v) for v in obj]
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, (bytes, bytearray, memoryview)):
        return f"<BLOB:{len(obj)} bytes>"
    if isinstance(obj, str) and len(obj) > 200:
        return obj[:197] + "..."
    return obj


def read_text_with_fallback(path: Path) -> Tuple[str, str]:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "cp1252", "latin1"):
        try:
            return enc, raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return "latin1", raw.decode("latin1", errors="replace")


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
    with path.open("rb") as f:
        raw = f.read(max_bytes + 1)
    truncated = len(raw) > max_bytes
    if truncated:
        raw = raw[:max_bytes]
        # Avoid splitting a multi-byte UTF-8/GB18030 character at the truncation boundary
        last_nl = raw.rfind(b"\n")
        if last_nl > 0:
            raw = raw[: last_nl + 1]
        else:
            # Trim up to 3 trailing UTF-8 continuation bytes + incomplete lead byte
            while raw and (raw[-1] & 0xC0) == 0x80:
                raw = raw[:-1]
            if raw and (raw[-1] & 0x80) != 0:
                raw = raw[:-1]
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


def parse_finite_float(val: str) -> Optional[float]:
    s = val.strip().translate(UNICODE_MINUS_TRANS)
    if not s:
        return None
    # Handle standard thousands separator like 1,234.56 (requires nonzero lead digit so 0,125 isn't corrupted 1000x)
    if re.match(r"^[-+]?[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?$", s):
        s = s.replace(",", "")
    try:
        fv = float(s)
        return fv if math.isfinite(fv) else None
    except ValueError:
        return None


def is_float(val: str) -> bool:
    return parse_finite_float(val) is not None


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
    try:
        with path.open("r", encoding=enc, errors="replace", newline="") as f:
            reader = csv.reader(f, delimiter=delim)
            for row in reader:
                rows.append(row)
    except Exception as exc:
        info["status"] = "csv_parse_error"
        info["error"] = str(exc)
        return info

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
        unit_suffix_counts: Dict[str, int] = {}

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
            fv = parse_finite_float(v)
            if fv is not None:
                numeric_vals.append(fv)
            else:
                norm_v = v.translate(UNICODE_MINUS_TRANS)
                um = UNIT_VALUE_RE.match(norm_v)
                if um:
                    u_tok = um.group(2).strip()
                    unit_suffix_counts[u_tok] = unit_suffix_counts.get(u_tok, 0) + 1

        n_valid = len(non_empty_non_sentinel)
        n_num = len(numeric_vals)
        n_unique = len(set(non_empty_non_sentinel))
        if n_valid == 0:
            inferred_type = "all_missing"
        elif n_num == n_valid:
            inferred_type = "numeric"
        elif unit_suffix_counts and (n_num + sum(unit_suffix_counts.values())) >= max(1, int(0.8 * n_valid)):
            inferred_type = "numeric_with_units"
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
        if unit_suffix_counts:
            cp["detected_unit_suffixes"] = unit_suffix_counts
            if len(unit_suffix_counts) > 1:
                cp["mixed_units_suspected"] = True
        if n_num > 0:
            s_nums = sorted(numeric_vals)
            cp["numeric_min"] = s_nums[0]
            cp["numeric_max"] = s_nums[-1]
            mid = n_num // 2
            cp["numeric_median"] = (s_nums[mid - 1] + s_nums[mid]) / 2.0 if n_num % 2 == 0 else s_nums[mid]
            cp["n_zeros"] = sum(1 for x in numeric_vals if x == 0.0)
            if n_num < n_valid:
                bad_samples = [v[:120] for v in non_empty_non_sentinel if not is_float(v)][:5]
                cp["non_numeric_samples"] = bad_samples
        else:
            cp["sample_values"] = [v[:120] for v in list(dict.fromkeys(non_empty_non_sentinel))[:5]]
        col_profiles.append(cp)

    info.update(
        {
            "status": "ok",
            "row_count": n_rows,
            "col_count": n_cols,
            "ragged_rows": ragged_rows,
            "exact_duplicate_rows": exact_duplicates,
            "columns": col_profiles,
            "sample_rows": [{k: (v[:120] if isinstance(v, str) else v) for k, v in zip(header, r)} for r in data_rows[:3]],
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
    if path.stat().st_size == 0:
        info["status"] = "empty_file"
        info["error"] = "SQLite file is 0 bytes."
        return info

    encoded_path = quote(path.resolve().as_posix(), safe="/:")
    conn = None
    last_exc: Optional[Exception] = None
    for uri in (f"file:{encoded_path}?mode=ro", f"file:{encoded_path}?mode=ro&immutable=1"):
        try:
            cand = sqlite3.connect(uri, uri=True)
            cand.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
            conn = cand
            if "immutable=1" in uri:
                info["read_mode"] = "ro_immutable_fallback"
            break
        except Exception as exc:
            last_exc = exc
            try:
                cand.close()  # type: ignore[name-defined]
            except Exception:
                pass
    if conn is None:
        info["status"] = "corrupt_or_unreadable_db" if isinstance(last_exc, sqlite3.DatabaseError) else "open_error"
        info["error"] = str(last_exc)
        return info

    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT type, name, sql FROM sqlite_master "
            "WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY type, name"
        )
        objs = cur.fetchall()
        if not objs:
            info["status"] = "empty_database"
            info["warning"] = "SQLite database opened read-only but contains 0 user tables or views."
            return info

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
                    cur.execute(f"SELECT typeof({qc}), COUNT(*) FROM {qname} GROUP BY typeof({qc})")
                    type_counts = {str(t): int(cnt) for t, cnt in cur.fetchall()}
                    non_null_types = {t for t in type_counts if t != "null"}
                    mixed_storage = bool(
                        ("text" in non_null_types) and bool(non_null_types & {"integer", "real"})
                    )
                    col_rec: Dict[str, Any] = {
                        "name": cname,
                        "declared_type": ctype or "",
                        "primary_key": bool(pk),
                        "n_null_or_blank": n_null,
                        "sqlite_storage_types": type_counts,
                    }
                    if mixed_storage:
                        col_rec["mixed_storage_types"] = True
                    col_info.append(col_rec)
                cur.execute(f"SELECT * FROM {qname} LIMIT 3")
                samples = [sanitize_json(dict(zip(col_names, r))) for r in cur.fetchall()]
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
    except Exception as exc:
        info["status"] = "corrupt_or_unreadable_db"
        info["error"] = str(exc)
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
        _, raw_txt = read_text_with_fallback(path)
        data = json.loads(raw_txt)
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


def profile_jsonl_file(path: Path) -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "kind": "jsonl",
        "path": str(path),
        "size_bytes": path.stat().st_size,
        "sha256": sha256_file(path),
    }
    if path.stat().st_size == 0:
        info["status"] = "empty_file"
        info["row_count"] = 0
        return info
    try:
        enc, raw_txt = read_text_with_fallback(path)
        info["encoding"] = enc
        records: List[Dict[str, Any]] = []
        parse_errors = 0
        all_keys: List[str] = []
        seen_keys = set()
        for line in raw_txt.splitlines():
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
                if isinstance(obj, dict):
                    records.append(obj)
                    for k in obj.keys():
                        if k not in seen_keys:
                            seen_keys.add(k)
                            all_keys.append(str(k))
                else:
                    parse_errors += 1
            except Exception:
                parse_errors += 1
        info.update(
            {
                "status": "ok",
                "row_count": len(records),
                "parse_errors": parse_errors,
                "columns": all_keys[:40],
                "sample_rows": [sanitize_json(r) for r in records[:3]],
            }
        )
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
            df = xl.parse(sname, dtype=str, keep_default_na=False, na_values=[""])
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


FILE_PATH_LIKE_RE = re.compile(
    r"(?:^/|[/\\]|\.(?:json|jsonl|ndjson|md|csv|tsv|png|jpg|jpeg|pdf|svg|txt|py|sql|html|xlsx|xls|sqlite|db)$)",
    re.I,
)


def _looks_like_file_path(s: str) -> bool:
    st = s.strip()
    if not st or " " in st:
        return False
    return bool(FILE_PATH_LIKE_RE.search(st))


def parse_contract_requirements(contract: Any) -> Tuple[List[str], List[str]]:
    """Extract normalized required_fields and required_files across common Harbor contract schemas."""
    req_fields: List[str] = []
    req_files: List[str] = []
    if isinstance(contract, list):
        for item in contract:
            if isinstance(item, str):
                if _looks_like_file_path(item):
                    req_files.append(item)
                else:
                    req_fields.append(item)
            elif isinstance(item, dict):
                if item.get("path") or item.get("file") or item.get("filename"):
                    req_files.append(str(item.get("path") or item.get("file") or item.get("filename")))
                elif item.get("name"):
                    nm = str(item["name"])
                    if _looks_like_file_path(nm):
                        req_files.append(nm)
                    else:
                        req_fields.append(nm)
        return list(dict.fromkeys(req_fields)), list(dict.fromkeys(req_files))
    if not isinstance(contract, dict):
        return [], []

    # File requirements
    for fkey in ("required_files", "files", "deliverables", "artifacts"):
        val = contract.get(fkey)
        if isinstance(val, list):
            for item in val:
                if isinstance(item, str):
                    req_files.append(item)
                elif isinstance(item, dict):
                    p = item.get("path") or item.get("file") or item.get("filename") or item.get("name")
                    if p:
                        req_files.append(str(p))
        elif isinstance(val, dict):
            for k, v in val.items():
                if isinstance(v, dict):
                    p = v.get("path") or v.get("file") or v.get("filename") or k
                    req_files.append(str(p))
                elif isinstance(v, str) and _looks_like_file_path(v):
                    req_files.append(v)
                else:
                    req_files.append(str(k))

    # Field requirements: required_fields, JSON Schema required/properties, fields dict/list
    if isinstance(contract.get("required_fields"), list):
        req_fields.extend(str(x) for x in contract["required_fields"])
    if isinstance(contract.get("required"), list):
        req_fields.extend(str(x) for x in contract["required"])
    if isinstance(contract.get("fields"), dict):
        req_fields.extend(str(k) for k in contract["fields"].keys())
    elif isinstance(contract.get("fields"), list):
        for item in contract["fields"]:
            if isinstance(item, str):
                req_fields.append(item)
            elif isinstance(item, dict) and item.get("name"):
                req_fields.append(str(item["name"]))
    if isinstance(contract.get("properties"), dict) and not req_fields:
        req_fields.extend(str(k) for k in contract["properties"].keys())
    if isinstance(contract.get("schema"), dict):
        sub_fields, sub_files = parse_contract_requirements(contract["schema"])
        req_fields.extend(sub_fields)
        req_files.extend(sub_files)

    if not req_fields:
        meta_keys = {
            "required_fields",
            "optional_fields",
            "required",
            "properties",
            "additionalProperties",
            "type",
            "$schema",
            "title",
            "fields",
            "files",
            "required_files",
            "deliverables",
            "artifacts",
            "description",
            "format",
            "schema",
        }
        for k in contract.keys():
            if k not in meta_keys:
                req_fields.append(str(k))

    return list(dict.fromkeys(req_fields)), list(dict.fromkeys(req_files))


def extract_contract(case_obj: Dict[str, Any]) -> Dict[str, Any]:
    contract = case_obj.get("output_contract")
    if contract is None:
        contract = case_obj.get("expected_output")
    if contract is None:
        contract = {}
    req_fields, req_files = parse_contract_requirements(contract)
    return {
        "case_id": case_obj.get("case_id") or case_obj.get("id") or "unknown",
        "title": case_obj.get("title") or case_obj.get("name") or "",
        "output_contract": contract,
        "required_fields": req_fields,
        "required_files": req_files,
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
            _, case_txt = read_text_with_fallback(case_path)
            parsed_case = json.loads(case_txt)
            if isinstance(parsed_case, dict):
                case_obj = parsed_case
            else:
                warnings.append(f"Expected JSON object in {case_path}, got {type(parsed_case).__name__}.")
        except Exception as exc:
            warnings.append(f"Failed to parse {case_path}: {exc}")
    else:
        warnings.append(f"Case file not found: {case_path}")

    task_preview = ""
    if task_path.exists():
        _, text = read_text_with_fallback(task_path)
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
            elif suf in (".jsonl", ".ndjson"):
                prof = profile_jsonl_file(p)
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
    out_path.write_text(json.dumps(sanitize_json(brief), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")

    # Concise stdout summary (trajectory-budget friendly, capped at 20 lines)
    tabular_n = sum(1 for f in discovered if f.get("kind") in ("tabular_delimited", "excel", "jsonl"))
    sqlite_n = sum(1 for f in discovered if f.get("kind") == "sqlite_database")
    print(f"[inspect_case] case_id={brief['contract']['case_id']} files={len(discovered)} tabular={tabular_n} sqlite={sqlite_n}")
    shown = 0
    for f in discovered:
        if shown >= 20:
            print(f"  ... ({len(discovered) - shown} more files omitted; see {out_path})")
            break
        kind = f.get("kind")
        if kind == "tabular_delimited":
            print(
                f"  - CSV/TSV {f['relative_path']}: rows={f.get('row_count')} cols={f.get('col_count')} "
                f"dups={f.get('exact_duplicate_rows')} enc={f.get('encoding')}"
            )
            shown += 1
        elif kind == "sqlite_database":
            tnames = [f"{t['name']}({t.get('row_count', '?')})" for t in f.get("tables", [])[:12]]
            extra = f", +{len(f.get('tables', [])) - 12} more" if len(f.get("tables", [])) > 12 else ""
            print(f"  - SQLite {f['relative_path']}: status={f.get('status')} tables=[{', '.join(tnames)}{extra}]")
            shown += 1
        elif kind == "excel":
            snames = [f"{s['sheet']}({s['row_count']}x{s['col_count']})" for s in f.get("sheets", [])[:8]]
            print(f"  - Excel {f['relative_path']}: status={f.get('status')} sheets=[{', '.join(snames)}]")
            shown += 1
        elif kind == "jsonl":
            print(f"  - JSONL {f['relative_path']}: rows={f.get('row_count')} cols={len(f.get('columns', []))}")
            shown += 1
        elif kind == "json" and f["relative_path"] != "case.json":
            print(f"  - JSON {f['relative_path']}: type={f.get('top_level_type')} status={f.get('status')}")
            shown += 1
    print(f"[inspect_case] wrote {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
