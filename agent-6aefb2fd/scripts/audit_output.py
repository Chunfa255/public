#!/usr/bin/env python3
"""Non-blocking advisory auditor for Harbor multistep scientific data analysis deliverables.

Checks output_contract coverage, case_id consistency, honesty/uncertainty fields,
placeholder text leakage, figure/artifact presence, visual plot warnings, and numeric
back-fill consistency between computed facts and written reports.

ALWAYS exits 0 (advisory mode) so the executing Agent is never trapped in blocking loops.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.dont_write_bytecode = True

PLACEHOLDER_PATTERNS = [
    r"\bTODO\b",
    r"\bTBD\b",
    r"\bFIXME\b",
    r"lorem ipsum",
    r"\[insert\s+.*?\]",
    r"<fill\s+in.*?>",
    r"(?<![\\_^])\{\{\s*[A-Za-z_][A-Za-z0-9_.\- ]*\s*\}\}",
    r"\bPLACEHOLDER_[A-Z0-9_]+\b",
]
EXACT_PLACEHOLDER_VALUES = {"placeholder", "todo", "tbd", "fixme", "...", "n/a_placeholder"}
UNICODE_MINUS_TRANS = str.maketrans({"\u2212": "-", "\u2013": "-", "\u2014": "-", "\uff0d": "-"})
NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_])([-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][-+]?\d+)?)(\\%|%)?(?![0-9_])"
)
PURE_FILE_PATH_RE = re.compile(
    r"^(?:[A-Za-z]:[/\\]|/)?[^\s\"'<>|?*]+\.(?:md|csv|tsv|json|jsonl|ndjson|png|jpg|jpeg|pdf|svg|txt|py|sql|html|xlsx)$",
    re.I,
)
FILE_PATH_LIKE_RE = re.compile(
    r"(?:^/|[/\\]|\.(?:json|jsonl|ndjson|md|csv|tsv|png|jpg|jpeg|pdf|svg|txt|py|sql|html|xlsx|xls|sqlite|db)$)",
    re.I,
)
SKIP_FILE_REF_KEYS = {"sources", "provenance", "data_sources", "evidence", "input_files", "source_path", "db_path"}


def _looks_like_file_path(s: str) -> bool:
    st = s.strip()
    if not st or " " in st:
        return False
    return bool(FILE_PATH_LIKE_RE.search(st))


def sanitize_json(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_json(v) for v in obj]
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    return obj


def strict_json_loads(raw_text: str) -> Any:
    """Parse JSON while rejecting non-standard NaN/Infinity constants."""
    def _reject_constant(token: str) -> Any:
        raise ValueError(f"Non-standard JSON constant not allowed: {token}")
    return json.loads(raw_text, parse_constant=_reject_constant)


def extract_contract_requirements(contract: Any) -> Tuple[List[str], List[str]]:
    """Extract required_fields and required_files across dict/list/JSON-Schema contract formats."""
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
        sub_f, sub_files = extract_contract_requirements(contract["schema"])
        req_fields.extend(sub_f)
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


def resolve_contract_file(spec_path: str, out_dir: Path, work_dir: Optional[Path] = None) -> Path:
    """Resolve required file path whether relative, output/..., /app/output/..., or /app/work/..."""
    norm = spec_path.replace("\\", "/").strip()
    if norm.startswith("/app/output/"):
        return out_dir / norm[len("/app/output/"):]
    if norm.startswith("/app/work/") and work_dir is not None:
        return work_dir / norm[len("/app/work/"):]
    if norm.startswith("output/"):
        cand = out_dir / norm[len("output/"):]
        if cand.exists() or not (out_dir / norm).exists():
            return cand
    p = Path(spec_path)
    if p.is_absolute() or norm.startswith("/"):
        if p.exists():
            return p
        return out_dir / Path(norm).name
    return out_dir / norm


def collect_file_refs_recursive(obj: Any, out_dir: Path, work_dir: Path, broken: List[str], parent_key: str = "") -> None:
    if parent_key in SKIP_FILE_REF_KEYS:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            collect_file_refs_recursive(v, out_dir, work_dir, broken, parent_key=str(k))
    elif isinstance(obj, list):
        for item in obj:
            collect_file_refs_recursive(item, out_dir, work_dir, broken, parent_key=parent_key)
    elif isinstance(obj, str):
        st = obj.strip()
        if not PURE_FILE_PATH_RE.match(st):
            return
        if st.startswith(("http://", "https://", "/input/", "/app/work/")):
            return
        resolved = resolve_contract_file(st, out_dir, work_dir)
        if not resolved.exists():
            broken.append(st)


def scan_exact_placeholder_values(obj: Any, path: str = "") -> List[str]:
    """Detect leaf JSON string values that are literally 'placeholder', 'TBD', etc. without flagging prose."""
    hits: List[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            hits.extend(scan_exact_placeholder_values(v, f"{path}.{k}" if path else str(k)))
    elif isinstance(obj, list):
        for idx, v in enumerate(obj):
            hits.extend(scan_exact_placeholder_values(v, f"{path}[{idx}]"))
    elif isinstance(obj, str):
        if obj.strip().lower() in EXACT_PLACEHOLDER_VALUES:
            hits.append(f"{path}='{obj.strip()}'")
    return hits[:10]


def collect_text_numbers(text: str) -> List[float]:
    norm = text.translate(UNICODE_MINUS_TRANS)
    nums: List[float] = []
    for m in NUMBER_RE.finditer(norm):
        raw_num = m.group(1).replace(",", "")
        has_pct = bool(m.group(2))
        try:
            v = float(raw_num)
            if math.isfinite(v):
                nums.append(v)
                if has_pct:
                    nums.append(v / 100.0)
        except ValueError:
            continue
    return nums


def value_matches_any(target: float, candidates: List[float], unit: str = "") -> bool:
    for c in candidates:
        if target == 0.0:
            if abs(c) < 1e-6:
                return True
            if unit == "p" and 0.0 < c <= 0.001:
                return True
        elif unit == "p":
            if abs(target) < 0.001 and (abs(c - 0.001) < 1e-9 or abs(c - 1e-4) < 1e-9 or abs(c) <= 0.001 and c > 0.0):
                return True
            tol = max(abs(target) * 0.05, 1e-4) if abs(target) < 0.05 else max(abs(target) * 0.015, 0.005)
            if abs(c - target) <= tol:
                return True
        elif abs(target) < 0.05:
            if abs(c - target) <= max(abs(target) * 0.02, 5e-4):
                return True
        else:
            # Accept rounded representations up to 1.5% relative or 0.005 absolute tolerance
            if abs(c - target) <= max(abs(target) * 0.015, 0.005):
                return True
    return False


def scan_placeholders(text: str) -> List[str]:
    hits: List[str] = []
    for pat in PLACEHOLDER_PATTERNS:
        for m in re.finditer(pat, text, flags=re.IGNORECASE):
            hits.append(m.group(0))
            if len(hits) >= 10:
                return hits
    return hits


def main() -> int:
    parser = argparse.ArgumentParser(description="Advisory audit of /app/output deliverables.")
    parser.add_argument("--case-brief", default="/app/work/case_brief.json", help="Path to case_brief.json")
    parser.add_argument("--case", default=None, help="Optional direct path to /input/case.json (fallback if case_brief absent)")
    parser.add_argument("--stats", default=None, help="Optional explicit analysis_results.json path for backfill reconciliation")
    parser.add_argument("--output-dir", default="/app/output", help="Final output directory")
    parser.add_argument("--work-dir", default="/app/work", help="Working directory with intermediate audits")
    parser.add_argument("--out", default="/app/work/output_audit.json", help="Audit report JSON path")
    args = parser.parse_args()

    brief_path = Path(args.case_brief)
    out_dir = Path(args.output_dir)
    work_dir = Path(args.work_dir)
    audit_path = Path(args.out)
    audit_path.parent.mkdir(parents=True, exist_ok=True)

    advisories: List[Dict[str, str]] = []
    checks: Dict[str, Any] = {}

    def add_adv(severity: str, area: str, message: str) -> None:
        advisories.append({"severity": severity, "area": area, "message": message})

    # 1. Load case brief (or direct --case fallback)
    expected_case_id = None
    required_fields: List[str] = []
    required_files: List[str] = []
    if brief_path.exists():
        try:
            brief = json.loads(brief_path.read_text(encoding="utf-8-sig"))
            if isinstance(brief, dict):
                contract_block = brief.get("contract") if isinstance(brief.get("contract"), dict) else {}
                expected_case_id = contract_block.get("case_id")
                required_fields, required_files = extract_contract_requirements(contract_block.get("output_contract"))
            else:
                add_adv("warn", "case_brief", f"case_brief.json root is not an object ({type(brief).__name__}).")
        except Exception as exc:
            add_adv("warn", "case_brief", f"Could not read case_brief.json: {exc}")
    elif args.case and Path(args.case).exists():
        try:
            cobj = json.loads(Path(args.case).read_text(encoding="utf-8-sig"))
            if isinstance(cobj, dict):
                expected_case_id = cobj.get("case_id") or cobj.get("id")
                raw_contract = cobj.get("output_contract")
                if raw_contract is None:
                    raw_contract = cobj.get("expected_output")
                required_fields, required_files = extract_contract_requirements(raw_contract)
            else:
                add_adv("warn", "case_json", f"--case root is not an object ({type(cobj).__name__}).")
        except Exception as exc:
            add_adv("warn", "case_json", f"Could not read --case file: {exc}")

    # 2. Check result.json (strict RFC 8259 JSON: reject NaN/Infinity)
    result_path = out_dir / "result.json"
    result_obj: Dict[str, Any] = {}
    if not result_path.exists():
        add_adv("high", "result_json", "Missing /app/output/result.json.")
        checks["result_json_exists"] = False
    else:
        checks["result_json_exists"] = True
        try:
            raw_res = result_path.read_text(encoding="utf-8-sig")
            parsed_res = strict_json_loads(raw_res)
            if not isinstance(parsed_res, dict):
                checks["result_json_valid"] = False
                add_adv("high", "result_json", f"result.json must be a JSON object, got {type(parsed_res).__name__}.")
            else:
                result_obj = parsed_res
                checks["result_json_valid"] = True
        except Exception as exc:
            checks["result_json_valid"] = False
            add_adv("high", "result_json", f"Invalid or non-standard JSON in result.json: {exc}")

    if checks.get("result_json_valid"):
        # case_id check
        got_cid = result_obj.get("case_id")
        if expected_case_id and expected_case_id != "unknown" and got_cid != expected_case_id:
            add_adv("high", "contract", f"case_id mismatch: expected '{expected_case_id}', got '{got_cid}'.")
        elif got_cid in (None, ""):
            add_adv("high", "contract", "Missing 'case_id' field in result.json.")

        # output_contract fields (preserve valid 0 / 0.0 / False; allow [] for explicit uncertainty/change_records)
        allow_empty_list_fields = {"uncertainty", "limitations", "anomalies", "exceptions", "change_records"}
        missing_contract = [
            f
            for f in required_fields
            if (f not in result_obj)
            or (result_obj[f] is None)
            or (result_obj[f] in ("", {}))
            or (result_obj[f] == [] and f not in allow_empty_list_fields)
        ]
        checks["required_contract_fields"] = required_fields
        checks["missing_or_empty_contract_fields"] = missing_contract
        if missing_contract:
            add_adv("high", "contract", f"Missing/empty output_contract fields in result.json: {missing_contract}")

        # Honesty & provenance fields
        for expected_meta, aliases, allow_empty_list in [
            ("status", ("status",), False),
            ("sources", ("sources", "provenance", "data_sources", "evidence"), False),
            ("uncertainty", ("uncertainty", "limitations", "anomalies", "exceptions"), True),
            ("change_records", ("change_records", "cleaning_rules", "cleaning_audit", "reproducibility"), True),
        ]:
            present = False
            for a in aliases:
                if a not in result_obj:
                    continue
                val = result_obj[a]
                if val is None or val == "":
                    continue
                if (not allow_empty_list) and (val == [] or val == {}):
                    continue
                present = True
                break
            if not present:
                add_adv("medium", "honesty", f"Recommend populating '{expected_meta}' (or equivalent) in result.json.")

        # Placeholder scan (avoid prose false positives on ordinary word 'placeholder' and LaTeX math)
        res_text = json.dumps(result_obj, ensure_ascii=False)
        ph_hits = scan_placeholders(res_text) + scan_exact_placeholder_values(result_obj)
        if ph_hits:
            add_adv("high", "placeholder", f"Placeholder-like tokens found in result.json: {ph_hits[:5]}")

        # Recursively verify output file references inside result.json (ignoring prose sentences and input/work paths)
        broken_refs: List[str] = []
        collect_file_refs_recursive(result_obj, out_dir, work_dir, broken_refs)
        broken_refs = list(dict.fromkeys(broken_refs))
        checks["broken_file_references"] = broken_refs
        if broken_refs:
            add_adv("medium", "artifacts", f"File path(s) referenced in result.json not found in output dir: {broken_refs[:5]}")

    # Check required_files from output_contract
    missing_req_files: List[str] = []
    for rf in required_files:
        resolved = resolve_contract_file(rf, out_dir, work_dir)
        if not resolved.exists() or resolved.stat().st_size == 0:
            missing_req_files.append(rf)
    checks["required_contract_files"] = required_files
    checks["missing_contract_files"] = missing_req_files
    if missing_req_files:
        add_adv("high", "contract", f"Missing/empty required_files from output_contract: {missing_req_files}")

    # 3. Collect report text & numeric back-fill reconciliation
    report_texts: List[str] = []
    report_files: List[str] = []
    if out_dir.exists():
        for p in sorted(out_dir.rglob("*.md")):
            txt = p.read_text(encoding="utf-8-sig", errors="replace")
            report_texts.append(txt)
            report_files.append(str(p))
            ph = scan_placeholders(txt)
            if ph:
                add_adv("high", "placeholder", f"Placeholder-like tokens found in {p.name}: {ph[:5]}")
    report_only_numbers = collect_text_numbers("\n".join(report_texts)) if report_texts else []
    combined_deliverable_text = "\n".join(report_texts) + "\n" + json.dumps(result_obj, ensure_ascii=False)
    deliverable_numbers = collect_text_numbers(combined_deliverable_text)

    # Load computed facts from explicit --stats and all *analysis*.json / *stats*.json in work_dir
    computed_facts: Dict[str, Any] = {}
    stats_candidates: List[Path] = []
    if args.stats and Path(args.stats).exists():
        stats_candidates.append(Path(args.stats))
    if work_dir.exists():
        stats_candidates.extend(sorted(work_dir.glob("*analysis*.json")))
        stats_candidates.extend(sorted(work_dir.glob("*stats*.json")))
    seen_paths = set()
    for af in stats_candidates:
        rp = str(af.resolve())
        if rp in seen_paths:
            continue
        seen_paths.add(rp)
        try:
            obj = json.loads(af.read_text(encoding="utf-8-sig"))
            if isinstance(obj, dict) and isinstance(obj.get("facts"), dict):
                for fk, fv in obj["facts"].items():
                    if fk not in computed_facts:
                        computed_facts[fk] = fv
                    else:
                        computed_facts[f"{af.stem}.{fk}"] = fv
        except Exception:
            continue

    matched_facts: List[str] = []
    unmatched_facts: List[str] = []
    report_matched_facts: List[str] = []
    report_unmatched_facts: List[str] = []
    for fk, fmeta in computed_facts.items():
        val = fmeta.get("value") if isinstance(fmeta, dict) else fmeta
        unit = str(fmeta.get("unit", "")) if isinstance(fmeta, dict) else ""
        if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
            if value_matches_any(float(val), deliverable_numbers, unit=unit):
                matched_facts.append(fk)
            else:
                unmatched_facts.append(f"{fk}={val}")
            if report_texts:
                if value_matches_any(float(val), report_only_numbers, unit=unit):
                    report_matched_facts.append(fk)
                else:
                    report_unmatched_facts.append(f"{fk}={val}")

    n_total_facts = len(matched_facts) + len(unmatched_facts)
    combined_ratio = (len(matched_facts) / n_total_facts) if n_total_facts > 0 else 1.0
    report_ratio = (len(report_matched_facts) / n_total_facts) if (report_texts and n_total_facts > 0) else None
    checks["backfill_reconciliation"] = {
        "n_numeric_facts_checked": n_total_facts,
        "n_matched": len(matched_facts),
        "match_ratio": round(combined_ratio, 4),
        "unmatched_sample": unmatched_facts[:12],
        "report_md_n_matched": len(report_matched_facts) if report_texts else None,
        "report_md_match_ratio": round(report_ratio, 4) if report_ratio is not None else None,
        "report_md_unmatched_sample": report_unmatched_facts[:12] if report_texts else [],
    }
    if n_total_facts > 0 and combined_ratio < 0.5:
        add_adv(
            "medium",
            "backfill",
            f"Low numeric back-fill coverage in deliverables ({len(matched_facts)}/{n_total_facts} facts matched); verify report & result.json numbers.",
        )
    elif report_texts and n_total_facts > 0 and report_ratio is not None and report_ratio < 0.5:
        add_adv(
            "medium",
            "backfill",
            f"Low numeric back-fill coverage in markdown report(s) ({len(report_matched_facts)}/{n_total_facts} facts matched); verify report numeric back-fill.",
        )

    # 4. Artifacts, visual plot audits (*plot_audit*.json) & cleaning audits (*cleaning_audit*.json)
    output_files = [str(p.relative_to(out_dir)).replace("\\", "/") for p in sorted(out_dir.rglob("*")) if p.is_file()] if out_dir.exists() else []
    empty_files = [str(p.relative_to(out_dir)).replace("\\", "/") for p in sorted(out_dir.rglob("*")) if p.is_file() and p.stat().st_size == 0] if out_dir.exists() else []
    if empty_files:
        add_adv("high", "artifacts", f"Zero-byte files in /app/output: {empty_files}")

    if work_dir.exists():
        for pa_path in sorted(work_dir.glob("*plot_audit*.json")):
            try:
                pa = json.loads(pa_path.read_text(encoding="utf-8-sig"))
                if not isinstance(pa, dict):
                    continue
                if pa.get("status") in ("load_error", "spec_error"):
                    add_adv("medium", "visual", f"{pa_path.name}: {pa.get('status')} ({pa.get('error', '')})")
                for fig_item in pa.get("figures") or []:
                    for w in fig_item.get("warnings") or []:
                        add_adv("medium", "visual", f"{Path(fig_item.get('png_path', 'fig')).name}: {w}")
            except Exception:
                pass
        for ca_path in sorted(work_dir.glob("*cleaning_audit*.json")):
            try:
                ca = json.loads(ca_path.read_text(encoding="utf-8-sig"))
                if not isinstance(ca, dict):
                    continue
                if ca.get("status") in ("load_error", "rules_error"):
                    add_adv("high", "cleaning", f"{ca_path.name}: {ca.get('status')} ({ca.get('error', '')})")
                mixed_cols = ca.get("mixed_unit_columns") or {}
                if mixed_cols:
                    add_adv("medium", "cleaning", f"{ca_path.name}: MIXED_UNITS_DETECTED in {list(mixed_cols.keys())}; verify harmonization or uncertainty disclosure.")
            except Exception:
                pass

    checks["output_files"] = output_files
    checks["report_files"] = report_files

    report = {
        "mode": "advisory_non_blocking",
        "summary": {
            "n_high": sum(1 for a in advisories if a["severity"] == "high"),
            "n_medium": sum(1 for a in advisories if a["severity"] == "medium"),
            "n_warn": sum(1 for a in advisories if a["severity"] == "warn"),
            "n_output_files": len(output_files),
        },
        "checks": checks,
        "advisories": advisories,
    }
    audit_path.write_text(json.dumps(sanitize_json(report), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")

    s = report["summary"]
    print(
        f"[audit_output] files={s['n_output_files']} advisories(high={s['n_high']}, med={s['n_medium']}) "
        f"backfill={len(matched_facts)}/{len(matched_facts)+len(unmatched_facts)} -> {audit_path}"
    )
    for adv in advisories[:8]:
        print(f"  [{adv['severity'].upper()}] ({adv['area']}) {adv['message']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
