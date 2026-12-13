#!/usr/bin/env python3
"""Step 5: Advisory (non-blocking) auditor for /app/output/result.json contract, provenance, and statistical rigor."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any


ANTI_PATTERNS = [
    (re.compile(r"\bproves?\s+(efficacy|causation|no\s+difference|the\s+null)\b", re.I), "Overclaiming language ('proves efficacy/no difference')"),
    (re.compile(r"证明有效|证明无差异|个体取值范围", re.I), "Statistical misinterpretation phrase detected (e.g., 证明有效 / 个体取值范围)"),
    (re.compile(r"\b(TODO|TBD|FIXME|PLACEHOLDER)\b"), "Unresolved placeholder token detected"),
]


def walk_strings(obj: Any, path: str = "$") -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    if isinstance(obj, str):
        found.append((path, obj))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            found.extend(walk_strings(v, f"{path}.{k}"))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            found.extend(walk_strings(v, f"{path}[{i}]"))
    return found


def walk_numbers(obj: Any) -> list[float]:
    nums: list[float] = []
    if isinstance(obj, (int, float)) and not isinstance(obj, bool):
        nums.append(float(obj))
    elif isinstance(obj, dict):
        for v in obj.values():
            nums.extend(walk_numbers(v))
    elif isinstance(obj, list):
        for v in obj:
            nums.extend(walk_numbers(v))
    return nums


def main() -> int:
    parser = argparse.ArgumentParser(description="Advisory audit of /app/output/result.json.")
    parser.add_argument("--result", default="/app/output/result.json", help="Path to result.json")
    parser.add_argument("--case", default="/input/case.json", help="Path to /input/case.json")
    parser.add_argument("--stats", default="/app/work/stats_results.json", help="Optional stats_results.json")
    parser.add_argument("--out", default="/app/work/audit_report.json", help="Output audit report JSON")
    args = parser.parse_args()

    res_path = Path(args.result)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if not res_path.exists():
        report = {"passed": False, "fatal": f"Missing {res_path}", "errors": [f"Missing {res_path}"], "warnings": []}
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[audit_output] FATAL: {res_path} does not exist.")
        return 1

    try:
        res_obj = json.loads(res_path.read_text(encoding="utf-8"))
    except Exception as exc:
        report = {"passed": False, "fatal": f"Invalid JSON: {exc}", "errors": [str(exc)], "warnings": []}
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[audit_output] FATAL: Invalid JSON in {res_path}: {exc}")
        return 1

    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(res_obj, dict):
        errors.append("Root of result.json must be a JSON object.")
        res_obj = {}

    # 1. Check case_id & output_contract against /input/case.json
    case_path = Path(args.case)
    expected_case_id = None
    contract_fields: list[str] = []
    if case_path.exists():
        try:
            case_obj = json.loads(case_path.read_text(encoding="utf-8"))
            if isinstance(case_obj, dict):
                expected_case_id = case_obj.get("case_id") or case_obj.get("caseId") or case_obj.get("id")
                oc = case_obj.get("output_contract") or case_obj.get("outputContract")
                if isinstance(oc, dict):
                    contract_fields = list(oc.get("required_fields", [])) or list(oc.get("fields", [])) or list(oc.keys())
                elif isinstance(oc, list):
                    contract_fields = [str(x) for x in oc]
        except Exception as exc:
            warnings.append(f"Could not parse {case_path}: {exc}")

    if expected_case_id and str(res_obj.get("case_id", "")) != str(expected_case_id):
        errors.append(f"case_id mismatch: result has '{res_obj.get('case_id')}', expected '{expected_case_id}'.")
    elif not res_obj.get("case_id"):
        errors.append("Missing required root field 'case_id'.")

    for f in contract_fields:
        if f not in res_obj:
            errors.append(f"Missing output_contract root field '{f}'.")

    # 2. Provenance & honesty envelope
    valid_statuses = {"completed", "partial", "unanswerable", "failed"}
    if res_obj.get("status") not in valid_statuses:
        warnings.append(f"status='{res_obj.get('status')}' not in recommended set {sorted(valid_statuses)}.")

    for key in ("sources", "uncertainty", "change_records"):
        if key not in res_obj:
            warnings.append(f"Recommended provenance envelope key '{key}' is missing.")

    # 3. Scan strings for anti-patterns & NaN literals
    all_strs = walk_strings(res_obj)
    for path, txt in all_strs:
        for rx, msg in ANTI_PATTERNS:
            if rx.search(txt):
                warnings.append(f"{msg} at {path}")

    raw_text = res_path.read_text(encoding="utf-8")
    if re.search(r"\bNaN\b|\bInfinity\b", raw_text):
        errors.append("Found non-standard JSON literal NaN/Infinity in result.json.")

    # 4. Check figure paths mentioned in result.json
    for path, txt in all_strs:
        if txt.endswith(".png") or txt.endswith(".pdf"):
            p = Path(txt)
            if p.is_absolute() and not p.exists():
                warnings.append(f"Referenced artifact path does not exist: {txt} (at {path})")

    # 5. Cross-check reproducibility & stats alignment (advisory)
    stats_path = Path(args.stats)
    if stats_path.exists():
        try:
            st = json.loads(stats_path.read_text(encoding="utf-8"))
            res_nums = walk_numbers(res_obj)
            if not res_nums:
                warnings.append("result.json contains zero numeric values despite stats_results.json being present.")
            if st.get("seed") is not None and "seed" not in raw_text.lower():
                warnings.append("Random seed used in stats_results.json is not documented in result.json.")
        except Exception as exc:
            warnings.append(f"Could not read {stats_path}: {exc}")

    report = {
        "passed": len(errors) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "advice": "Fix any errors first, review warnings to strengthen scientific rigor, then finalize.",
    }
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[audit_output] passed={report['passed']} | errors={len(errors)} | warnings={len(warnings)}")
    for e in errors[:5]:
        print(f"  - ERROR: {e}")
    for w in warnings[:5]:
        print(f"  - WARN: {w}")
    # Advisory mode: always exit 0 for valid JSON so the agent is never trapped in a blocking loop
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
