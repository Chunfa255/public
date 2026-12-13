#!/usr/bin/env python3
"""Inspect /input/ files, create read-only SHA-256 snapshots, and diagnose faults."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List

SCRIPT_DIR = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(SCRIPT_DIR))

from common import (  # noqa: E402
    BELOW_LOD_PATTERN,
    DEFAULT_MISSING_TOKENS,
    atomic_write_json,
    load_table,
    normalize_cell_text,
    parse_number_and_unit,
    read_json_safe,
    sha256_file,
)


TABLE_EXTS = {".csv", ".tsv", ".xlsx", ".xlsm"}
DOC_EXTS = {".json", ".md", ".txt", ".yaml", ".yml"}


def classify_input_file(path: Path) -> str:
    name = path.name.lower()
    if name == "case.json":
        return "case_meta"
    if name == "task.md":
        return "task_prompt"
    if any(k in name for k in ("dict", "schema", "glossary", "field", "字典")):
        return "dictionary"
    if any(k in name for k in ("rule", "qc", "unit", "workorder", "order", "规则", "工单")):
        return "rules_or_workorder"
    if path.suffix.lower() in TABLE_EXTS:
        return "data_table"
    if path.suffix.lower() == ".json":
        return "json_asset"
    return "other_doc"


def profile_table(path: Path) -> Dict[str, Any]:
    info = load_table(path)
    headers = info["headers"]
    rows = info["rows"]
    col_profiles: List[Dict[str, Any]] = []

    for col_idx, h in enumerate(headers):
        non_empty = 0
        zero_count = 0
        numeric_count = 0
        missing_token_hits: Dict[str, int] = {}
        inline_units: Dict[str, int] = {}
        sample_values: List[str] = []
        invisible_char_hits = 0

        for row in rows:
            raw = row[col_idx] if col_idx < len(row) else ""
            if any(ch in raw for ch in ("\ufeff", "\u200b", "\u00a0")):
                invisible_char_hits += 1
            norm = normalize_cell_text(raw)
            low = norm.lower()
            if len(sample_values) < 4 and norm and norm not in sample_values:
                sample_values.append(norm)
            if not norm:
                missing_token_hits["<blank>"] = missing_token_hits.get("<blank>", 0) + 1
                continue
            non_empty += 1
            if low in DEFAULT_MISSING_TOKENS:
                missing_token_hits[norm] = missing_token_hits.get(norm, 0) + 1
                continue
            if BELOW_LOD_PATTERN.match(norm):
                missing_token_hits["<LOD_pattern>"] = missing_token_hits.get("<LOD_pattern>", 0) + 1
                continue
            dec, unit, _ = parse_number_and_unit(norm)
            if dec is not None:
                numeric_count += 1
                if dec == 0:
                    zero_count += 1
                if unit:
                    inline_units[unit] = inline_units.get(unit, 0) + 1

        col_profiles.append({
            "column": h,
            "total_rows": len(rows),
            "non_empty": non_empty,
            "numeric_parseable": numeric_count,
            "literal_zero_count": zero_count,
            "missing_token_hits": missing_token_hits,
            "inline_units": inline_units,
            "invisible_char_hits": invisible_char_hits,
            "samples": sample_values,
        })

    return {
        "file": path.name,
        "encoding": info["encoding"],
        "delimiter": info["delimiter"],
        "row_count": len(rows),
        "col_count": len(headers),
        "headers": headers,
        "ragged_rows": info["ragged_rows"][:10],
        "warnings": info["warnings"],
        "columns": col_profiles,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Inspect /input/ files and create immutable snapshots.")
    ap.add_argument("--input-dir", default="/input", help="Input directory path")
    ap.add_argument("--work-dir", default="/app/work", help="Working directory path")
    args = ap.parse_args()

    input_dir = Path(args.input_dir)
    work_dir = Path(args.work_dir)
    snap_dir = work_dir / "snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)

    if not input_dir.exists():
        atomic_write_json(work_dir / "case_profile.json", {"status": "error", "error": f"missing_input_dir:{input_dir}"})
        print(f"ERROR: input directory not found: {input_dir}")
        return 1

    all_files = sorted([p for p in input_dir.rglob("*") if p.is_file()])
    snapshots: List[Dict[str, Any]] = []
    tables: List[Dict[str, Any]] = []
    meta_snippets: Dict[str, Any] = {}
    case_id = "UNKNOWN_CASE"

    for p in all_files:
        rel = p.relative_to(input_dir)
        dst = snap_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dst)
        kind = classify_input_file(p)
        snapshots.append({
            "relpath": str(rel).replace("\\", "/"),
            "snapshot_path": str(dst),
            "bytes": p.stat().st_size,
            "sha256": sha256_file(p),
            "kind": kind,
        })

        if p.name.lower() == "case.json":
            try:
                cjson = read_json_safe(p)
                case_id = str(cjson.get("case_id") or cjson.get("id") or case_id)
                meta_snippets["case_json"] = cjson
            except Exception as exc:
                meta_snippets["case_json_error"] = str(exc)
        elif p.name.lower() == "task.md":
            meta_snippets["task_md_head"] = p.read_text(encoding="utf-8", errors="replace")[:1500]
        elif kind in ("dictionary", "rules_or_workorder", "json_asset"):
            try:
                if p.suffix.lower() == ".json":
                    obj = read_json_safe(p)
                    # Check if a JSON file is actually tabular records
                    if isinstance(obj, list) and obj and isinstance(obj[0], dict):
                        tables.append(profile_table(p))
                    else:
                        meta_snippets[str(rel)] = obj
                else:
                    meta_snippets[str(rel)] = p.read_text(encoding="utf-8", errors="replace")[:2000]
            except Exception as exc:
                meta_snippets[f"{rel}_error"] = str(exc)

        if kind == "data_table":
            try:
                tables.append(profile_table(p))
            except Exception as exc:
                tables.append({"file": p.name, "error": str(exc)})

    profile = {
        "case_id": case_id,
        "input_dir": str(input_dir),
        "work_dir": str(work_dir),
        "file_count": len(snapshots),
        "snapshots": snapshots,
        "tables": tables,
        "docs_and_meta": meta_snippets,
        "policy_reminder": "NEVER impute missing/invalid source values or infer population statistics.",
    }
    atomic_write_json(work_dir / "case_profile.json", profile)

    # Compact console output for DeepSeek context efficiency
    print(f"case_id={case_id} | files={len(snapshots)} | tables={len(tables)}")
    for t in tables:
        if "error" in t:
            print(f"  TABLE_ERR {t['file']}: {t['error']}")
        else:
            print(
                f"  TABLE {t['file']}: rows={t['row_count']} cols={t['col_count']} "
                f"enc={t['encoding']} delim={t['delimiter']!r} warn={t['warnings']}"
            )
    print(f"Wrote {work_dir / 'case_profile.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
