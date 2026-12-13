#!/usr/bin/env python3
"""Non-blocking advisory deliverable & output_contract auditor for /app/output."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Dict, List

PLACEHOLDER_PATTERNS = [
    re.compile(r"\b(TODO|TBD|FIXME|placeholder|lorem ipsum)\b", re.I),
    re.compile(r"(建议使用柱状图|待补充|占位符)"),
]


def extract_contract_keys(case_obj: Dict[str, Any]) -> List[str]:
    oc = case_obj.get("output_contract")
    if isinstance(oc, dict):
        if isinstance(oc.get("required_fields"), list):
            return [str(k) for k in oc["required_fields"]]
        if isinstance(oc.get("fields"), dict):
            return list(oc["fields"].keys())
        if isinstance(oc.get("properties"), dict):
            return list(oc["properties"].keys())
        return [str(k) for k in oc.keys()]
    if isinstance(oc, list):
        return [str(k) for k in oc]
    return []


def collect_paths(obj: Any) -> List[str]:
    found: List[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, str) and (k.endswith("_path") or k.endswith("_file") or v.startswith("/app/output/")):
                found.append(v)
            else:
                found.extend(collect_paths(v))
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, str) and item.startswith("/app/output/"):
                found.append(item)
            else:
                found.extend(collect_paths(item))
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description="Advisory contract and artifact completeness audit.")
    parser.add_argument("--result", type=Path, default=Path("/app/output/result.json"))
    parser.add_argument("--case", type=Path, default=Path("/input/case.json"))
    parser.add_argument("--output-dir", type=Path, default=Path("/app/output"))
    parser.add_argument("--out", type=Path, default=Path("/app/work/audit_report.json"))
    args = parser.parse_args()

    errors: List[str] = []
    warnings: List[str] = []

    case_obj: Dict[str, Any] = {}
    if args.case.exists():
        try:
            case_obj = json.loads(args.case.read_text(encoding="utf-8", errors="replace"))
        except Exception as exc:
            warnings.append(f"Could not parse case.json: {exc}")

    result_obj: Dict[str, Any] = {}
    if not args.result.exists():
        errors.append(f"Missing result.json at {args.result}")
    else:
        raw_text = args.result.read_text(encoding="utf-8", errors="replace")
        try:
            result_obj = json.loads(raw_text)
        except Exception as exc:
            errors.append(f"Invalid JSON in result.json: {exc}")
        for pat in PLACEHOLDER_PATTERNS:
            m = pat.search(raw_text)
            if m:
                warnings.append(f"Placeholder-like text detected in result.json: '{m.group(0)}'")

    # Contract & envelope checks
    if result_obj:
        expected_case_id = case_obj.get("case_id") or case_obj.get("id")
        if expected_case_id and result_obj.get("case_id") != expected_case_id:
            errors.append(f"case_id mismatch: got {result_obj.get('case_id')!r}, expected {expected_case_id!r}")

        for req_env in ("case_id", "status", "sources", "uncertainty", "change_records"):
            if req_env not in result_obj:
                warnings.append(f"Missing recommended envelope key: '{req_env}'")

        for ck in extract_contract_keys(case_obj):
            if ck not in result_obj:
                errors.append(f"Missing output_contract field: '{ck}'")
            elif result_obj[ck] in (None, "", []):
                warnings.append(f"output_contract field '{ck}' is empty; verify whether legitimately unreported.")

        # Verify referenced output paths exist
        for p_str in collect_paths(result_obj):
            p = Path(p_str)
            if not p.is_absolute():
                p = args.output_dir / p
            if not p.exists():
                errors.append(f"Referenced artifact does not exist: {p_str}")

    # Artifact inventory under output-dir
    pngs, vectors, scripts, manifests = [], [], [], []
    if args.output_dir.exists():
        for p in sorted(args.output_dir.rglob("*")):
            if not p.is_file():
                continue
            ext = p.suffix.lower()
            if ext == ".png":
                pngs.append(str(p))
                if p.stat().st_size < 1024:
                    warnings.append(f"PNG file unusually small (<1KB): {p.name}")
            elif ext in {".pdf", ".svg"}:
                vectors.append(str(p))
            elif ext == ".py":
                scripts.append(str(p))
            elif p.name.endswith("_manifest.json"):
                manifests.append(str(p))

    if not pngs:
        errors.append(f"No rendered PNG preview found under {args.output_dir}")
    if not vectors:
        warnings.append(f"No vector export (.pdf or .svg) found under {args.output_dir}")
    if not scripts:
        warnings.append(f"No reproducible plotting script (.py) saved under {args.output_dir}")

    passed = len(errors) == 0
    report = {
        "passed": passed,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "artifacts": {
            "png_files": pngs,
            "vector_files": vectors,
            "script_files": scripts,
            "manifest_files": manifests,
        },
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    print(
        f"[audit_output] passed={passed} errors={len(errors)} warnings={len(warnings)} "
        f"pngs={len(pngs)} vectors={len(vectors)} scripts={len(scripts)}"
    )
    for e in errors[:6]:
        print(f"  - [ERROR] {e}")
    for w in warnings[:6]:
        print(f"  - [WARN] {w}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
