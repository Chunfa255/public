#!/usr/bin/env python3
"""Inspect /input/ files, create read-only SHA-256 snapshots, and diagnose faults."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import importlib.util
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from common import (  # noqa: E402
    AMBIGUOUS_DOMAIN_TOKENS,
    DEFAULT_MISSING_TOKENS,
    atomic_write_json,
    detect_encoding,
    detect_mojibake,
    load_table,
    normalize_cell_text,
    parse_censored_value,
    parse_number_and_unit,
    parse_output_contract,
    read_json_safe,
    sha256_file,
)


TABLE_EXTS = {".csv", ".tsv", ".xlsx", ".xlsm"}
BINARY_EXTS = {
    ".xlsx", ".xlsm", ".xls", ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp",
    ".zip", ".gz", ".tar", ".docx", ".pptx", ".parquet", ".sqlite", ".db",
}
MAX_DICT_KEYS = 20
MAX_RAGGED_SHOWN = 20
MAX_EXCEL_SHEETS = 10
DECIMAL_COMMA_RE = re.compile(r"^[+-]?(?:[1-9]\d{0,2}(?:\.\d{3})+|\d+),\d{1,4}(?:\s*[A-Za-zμµ%°/·\-]+)?$")
EN_THOUSANDS_INT_RE = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\s*[A-Za-zμµ%°/·\-]+)?$")


def classify_input_file(path: Path) -> str:
    name = path.name.lower()
    ext = path.suffix.lower()
    if name == "case.json":
        return "case_meta"
    if name == "task.md":
        return "task_prompt"
    if any(k in name for k in ("dict", "schema", "glossary", "field", "字典")):
        return "dictionary" if ext not in TABLE_EXTS else "data_table_or_dictionary"
    if any(k in name for k in ("rule", "qc", "unit", "workorder", "order", "规则", "工单")):
        return "rules_or_workorder" if ext not in TABLE_EXTS else "data_table_or_rules"
    if ext in TABLE_EXTS:
        return "data_table"
    if ext == ".json":
        return "json_asset"
    if ext in BINARY_EXTS:
        return "binary_asset"
    return "other_doc"


def _cap_counter(counts: Dict[str, int], limit: int = MAX_DICT_KEYS) -> Dict[str, int]:
    if len(counts) <= limit:
        return counts
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    capped = dict(ordered[:limit])
    capped["__other_unique_keys__"] = len(ordered) - limit
    return capped


def discover_resources_yaml(extra_roots: List[Path]) -> List[Dict[str, Any]]:
    candidates: List[Path] = [
        Path("environment/resources.yaml"),
        Path("environment/resources.yml"),
        Path("/app/environment/resources.yaml"),
        Path("/app/environment/resources.yml"),
        Path("/input/environment/resources.yaml"),
        Path("/environment/resources.yaml"),
    ]
    for root in extra_roots:
        candidates.append(root / "environment" / "resources.yaml")
        candidates.append(root / "resources.yaml")
    found: List[Dict[str, Any]] = []
    seen = set()
    for cand in candidates:
        try:
            if cand.exists() and cand.is_file():
                key = str(cand.resolve())
                if key in seen:
                    continue
                seen.add(key)
                _, text, _ = detect_encoding(cand.read_bytes())
                found.append({"path": str(cand), "bytes": cand.stat().st_size, "preview": text[:2000]})
        except Exception:
            continue
    return found


def probe_runtime_capabilities() -> Dict[str, Any]:
    mods = ["openpyxl", "pandas", "numpy", "scipy", "xlrd", "yaml", "chardet"]
    return {
        "python_version": sys.version.split()[0],
        "python_modules": {m: (importlib.util.find_spec(m) is not None) for m in mods},
    }


def _profile_loaded_table(path: Path, info: Dict[str, Any], sheet_name: Optional[str] = None) -> Dict[str, Any]:
    headers = info["headers"]
    rows = info["rows"]
    col_profiles: List[Dict[str, Any]] = []

    seen_rows = set()
    exact_dup_count = 0
    for r in rows:
        key = tuple(normalize_cell_text(c) for c in r)
        if key in seen_rows:
            exact_dup_count += 1
        else:
            seen_rows.add(key)

    for col_idx, h in enumerate(headers):
        non_empty = 0
        zero_count = 0
        numeric_count = 0
        below_lod_count = 0
        above_uloq_count = 0
        missing_token_hits: Dict[str, int] = {}
        inline_units: Dict[str, int] = {}
        sample_values: List[str] = []
        invisible_char_hits = 0
        unicode_minus_hits = 0
        mojibake_hits = 0
        decimal_comma_hits = 0
        ambiguous_hits: Dict[str, int] = {}

        for row in rows:
            raw = row[col_idx] if col_idx < len(row) else ""
            if any(ch in raw for ch in ("\ufeff", "\u200b", "\u200c", "\u200d", "\u00a0", "\u3000", "\x00")):
                invisible_char_hits += 1
            if "\u2212" in raw or "\u2013" in raw:
                unicode_minus_hits += 1
            if detect_mojibake(raw):
                mojibake_hits += 1

            norm = normalize_cell_text(raw)
            low = norm.lower()
            if len(sample_values) < 5 and norm and norm not in sample_values:
                sample_values.append(norm[:80])
            if norm in AMBIGUOUS_DOMAIN_TOKENS:
                ambiguous_hits[norm] = ambiguous_hits.get(norm, 0) + 1
            if not norm:
                missing_token_hits["<blank>"] = missing_token_hits.get("<blank>", 0) + 1
                continue
            non_empty += 1
            if low in DEFAULT_MISSING_TOKENS:
                missing_token_hits[norm] = missing_token_hits.get(norm, 0) + 1
                continue
            cens = parse_censored_value(norm, decimal_comma=False)
            if cens is not None:
                if cens[0] == "below_lod":
                    below_lod_count += 1
                    missing_token_hits["<LOD_pattern>"] = missing_token_hits.get("<LOD_pattern>", 0) + 1
                else:
                    above_uloq_count += 1
                    missing_token_hits[">ULOQ_pattern>"] = missing_token_hits.get(">ULOQ_pattern>", 0) + 1
                continue
            if DECIMAL_COMMA_RE.match(norm) and not EN_THOUSANDS_INT_RE.match(norm):
                decimal_comma_hits += 1
            dec, unit, _ = parse_number_and_unit(norm, require_known_unit=True)
            if dec is not None:
                numeric_count += 1
                if dec == 0:
                    zero_count += 1
                if unit:
                    inline_units[unit] = inline_units.get(unit, 0) + 1

        col_entry: Dict[str, Any] = {
            "column": h,
            "total_rows": len(rows),
            "non_empty": non_empty,
            "numeric_parseable": numeric_count,
            "literal_zero_count": zero_count,
            "below_lod_count": below_lod_count,
            "above_uloq_count": above_uloq_count,
            "missing_token_hits": _cap_counter(missing_token_hits),
            "inline_units": _cap_counter(inline_units),
            "invisible_char_hits": invisible_char_hits,
            "samples": sample_values,
        }
        if unicode_minus_hits:
            col_entry["unicode_minus_hits"] = unicode_minus_hits
        if mojibake_hits:
            col_entry["mojibake_hits"] = mojibake_hits
        if decimal_comma_hits:
            col_entry["decimal_comma_candidates"] = decimal_comma_hits
        if ambiguous_hits:
            col_entry["ambiguous_domain_tokens"] = _cap_counter(ambiguous_hits)
        col_profiles.append(col_entry)

    result: Dict[str, Any] = {
        "file": path.name,
        "encoding": info["encoding"],
        "delimiter": info["delimiter"],
        "row_count": len(rows),
        "col_count": len(headers),
        "headers": headers,
        "exact_duplicate_row_count": exact_dup_count,
        "ragged_row_total": len(info["ragged_rows"]),
        "ragged_rows": info["ragged_rows"][:MAX_RAGGED_SHOWN],
        "warnings": info["warnings"][:30],
        "columns": col_profiles,
    }
    if sheet_name:
        result["sheet_name"] = sheet_name
    if info.get("sheet_names"):
        result["sheet_names"] = info["sheet_names"]
    if info.get("skipped_preamble_rows"):
        result["skipped_preamble_rows"] = info["skipped_preamble_rows"]
    return result


def profile_table_file(path: Path) -> List[Dict[str, Any]]:
    suffix = path.suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        first = load_table(path)
        sheets = first.get("sheet_names") or []
        results = [_profile_loaded_table(path, first, sheet_name=(sheets[0] if sheets else None))]
        for sname in sheets[1:MAX_EXCEL_SHEETS]:
            info = load_table(path, sheet_name=sname)
            results.append(_profile_loaded_table(path, info, sheet_name=sname))
        return results
    info = load_table(path)
    return [_profile_loaded_table(path, info)]


def _looks_like_delimited_table(text: str) -> bool:
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")][:10]
    if len(lines) < 2:
        return False
    for delim in ("\t", ",", ";", "|"):
        counts = [ln.count(delim) for ln in lines]
        if counts[0] >= 1 and sum(1 for c in counts if c == counts[0]) >= max(2, len(counts) - 1):
            return True
    return False


def _read_text_snippet(path: Path, max_chars: int) -> Dict[str, Any]:
    enc, text, warns = detect_encoding(path.read_bytes())
    truncated = len(text) > max_chars
    return {
        "encoding": enc,
        "total_chars": len(text),
        "truncated": truncated,
        "warnings": warns,
        "text": text[:max_chars] + ("\n...[truncated; read full file directly]" if truncated else ""),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Inspect /input/ files and create immutable snapshots.")
    ap.add_argument("--input-dir", default="/input", help="Input directory path")
    ap.add_argument("--work-dir", default="/app/work", help="Working directory path")
    ap.add_argument("--case", default="", help="Optional explicit path to case.json")
    ap.add_argument("--task", default="", help="Optional explicit path to task.md")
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
    unreadable_files: List[Dict[str, str]] = []
    tables: List[Dict[str, Any]] = []
    meta_snippets: Dict[str, Any] = {}
    case_id = "UNKNOWN_CASE"
    case_data: Dict[str, Any] = {}
    output_contract: Dict[str, Any] = {}
    output_root = "/app/output"

    if args.case and Path(args.case).exists():
        try:
            case_data = read_json_safe(Path(args.case))
            case_id = str(case_data.get("case_id") or case_data.get("id") or case_id)
            output_contract = parse_output_contract(case_data)
            output_root = str(case_data.get("output_root") or output_root)
            meta_snippets["case_json"] = case_data
        except Exception as exc:
            meta_snippets["case_json_error"] = str(exc)

    if args.task and Path(args.task).exists():
        try:
            meta_snippets["task_md"] = _read_text_snippet(Path(args.task), max_chars=8000)
        except Exception as exc:
            meta_snippets["task_md_error"] = str(exc)

    for p in all_files:
        rel = p.relative_to(input_dir)
        rel_str = str(rel).replace("\\", "/")
        ext = p.suffix.lower()
        kind = classify_input_file(p)
        dst = snap_dir / rel

        # Guard snapshot copy & hashing per file so one unreadable/permission-denied file never aborts inspection
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
            fbytes = p.stat().st_size
            fsha = sha256_file(p)
            snapshots.append({
                "relpath": rel_str,
                "snapshot_path": str(dst),
                "bytes": fbytes,
                "sha256": fsha,
                "kind": kind,
            })
        except OSError as exc:
            unreadable_files.append({"relpath": rel_str, "kind": kind, "error": f"os_error:{exc}"})
            snapshots.append({
                "relpath": rel_str,
                "snapshot_path": None,
                "bytes": None,
                "sha256": None,
                "kind": kind,
                "error": f"os_error:{exc}",
            })
            continue

        # Always profile tabular formats regardless of filename keywords (e.g. data_dictionary.xlsx, field_measurements.csv)
        if ext in TABLE_EXTS:
            try:
                tables.extend(profile_table_file(p))
            except Exception as exc:
                tables.append({"file": p.name, "relpath": rel_str, "error": str(exc)})
            # Also note text preview only for non-binary tabular dictionary/rules files (CSV/TSV)
            if kind in ("data_table_or_dictionary", "data_table_or_rules") and ext not in BINARY_EXTS:
                try:
                    meta_snippets[rel_str] = _read_text_snippet(p, max_chars=4000)
                except Exception as exc:
                    meta_snippets[f"{rel_str}_error"] = str(exc)
            continue

        # Never feed binary files (.pdf, .xls, .png, etc.) to the text snippet reader
        if ext in BINARY_EXTS:
            meta_snippets[rel_str] = {
                "kind": kind,
                "binary_asset": True,
                "bytes": fbytes,
                "note": "Binary file snapshotted; not previewed as UTF-8 text.",
            }
            continue

        if p.name.lower() == "case.json" and "case_json" not in meta_snippets:
            try:
                case_data = read_json_safe(p)
                case_id = str(case_data.get("case_id") or case_data.get("id") or case_id)
                output_contract = parse_output_contract(case_data)
                output_root = str(case_data.get("output_root") or output_root)
                meta_snippets["case_json"] = case_data
            except Exception as exc:
                meta_snippets["case_json_error"] = str(exc)
        elif p.name.lower() == "task.md" and "task_md" not in meta_snippets:
            try:
                meta_snippets["task_md"] = _read_text_snippet(p, max_chars=8000)
            except Exception as exc:
                meta_snippets["task_md_error"] = str(exc)
        elif kind in ("dictionary", "rules_or_workorder", "json_asset"):
            try:
                if ext == ".json":
                    obj = read_json_safe(p)
                    is_tabular_json = False
                    if isinstance(obj, list) and obj and isinstance(obj[0], dict):
                        is_tabular_json = True
                    elif isinstance(obj, dict):
                        for key in ("rows", "records", "data", "items", "table"):
                            val = obj.get(key)
                            if isinstance(val, list) and val and isinstance(val[0], dict):
                                is_tabular_json = True
                                break
                    if is_tabular_json and kind == "json_asset":
                        tables.extend(profile_table_file(p))
                    else:
                        meta_snippets[rel_str] = obj
                else:
                    meta_snippets[rel_str] = _read_text_snippet(p, max_chars=6000)
            except Exception as exc:
                meta_snippets[f"{rel_str}_error"] = str(exc)
        elif kind == "other_doc" and ext in (".txt", ".dat", ".md", ".yaml", ".yml"):
            try:
                _, text, _ = detect_encoding(p.read_bytes())
                if ext in (".txt", ".dat") and _looks_like_delimited_table(text):
                    tables.extend(profile_table_file(p))
                else:
                    meta_snippets[rel_str] = _read_text_snippet(p, max_chars=4000)
            except Exception as exc:
                meta_snippets[f"{rel_str}_error"] = str(exc)

    resources_yaml = discover_resources_yaml([input_dir, Path.cwd()])
    runtime_caps = probe_runtime_capabilities()

    profile = {
        "case_id": case_id,
        "input_dir": str(input_dir),
        "work_dir": str(work_dir),
        "output_root": output_root,
        "output_contract": output_contract,
        "file_count": len(snapshots),
        "snapshots": snapshots,
        "unreadable_files": unreadable_files,
        "tables": tables,
        "docs_and_meta": meta_snippets,
        "resources_yaml_found": resources_yaml,
        "runtime_capabilities": runtime_caps,
        "policy_reminder": "NEVER impute missing/invalid source values or infer population statistics. Verify ambiguous tokens (e.g. 'Na', 'None', '-999') against the data dictionary before blanking.",
    }
    atomic_write_json(work_dir / "case_profile.json", profile)

    contract_keys = list(output_contract.keys())
    print(f"case_id={case_id} | files={len(snapshots)} | tables={len(tables)} | unreadable={len(unreadable_files)} | output_contract={contract_keys}")
    for u in unreadable_files:
        print(f"  UNREADABLE {u['relpath']}: {u['error']}")
    for t in tables:
        if "error" in t:
            print(f"  TABLE_ERR {t['file']}: {t['error']}")
        else:
            sheet_tag = f"[{t['sheet_name']}]" if t.get("sheet_name") else ""
            ambig_cols = [
                f"{c['column']}({list(c['ambiguous_domain_tokens'].keys())})"
                for c in t["columns"]
                if c.get("ambiguous_domain_tokens")
            ]
            ambig_note = f" | verify_tokens={ambig_cols[:4]}" if ambig_cols else ""
            print(
                f"  TABLE {t['file']}{sheet_tag}: rows={t['row_count']} cols={t['col_count']} "
                f"enc={t['encoding']} delim={t['delimiter']!r} exact_dups={t['exact_duplicate_row_count']} "
                f"warn={t['warnings'][:5]}{ambig_note}"
            )
    print(f"Wrote {work_dir / 'case_profile.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
