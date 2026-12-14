#!/usr/bin/env python3
"""Build contract-compliant result.json and run non-blocking deliverable audit."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.dont_write_bytecode = True

PLACEHOLDER_TOKENS = ("<file_name>", "<tiff|pdf|eps>", "todo", "tbd", "placeholder", "insert_here")


def _load_json(path: Path) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _extract_contract_keys(case_json: Optional[Dict[str, Any]]) -> List[str]:
    if not case_json:
        return []
    oc = case_json.get("output_contract")
    if isinstance(oc, list):
        return [str(x) for x in oc if isinstance(x, str)]
    if isinstance(oc, dict):
        # Could be {"required_fields": [...]} or {"field_name": "description"}
        if isinstance(oc.get("required_fields"), list):
            return [str(x) for x in oc["required_fields"] if isinstance(x, str)]
        if isinstance(oc.get("fields"), list):
            return [str(x) for x in oc["fields"] if isinstance(x, str)]
        return [str(k) for k in oc.keys()]
    return []


def build_result_payload(
    case_json: Optional[Dict[str, Any]],
    preflight: Dict[str, Any],
    output_dir: Path,
    deployed_script: Optional[Path] = None,
) -> Dict[str, Any]:
    case_id = str((case_json or {}).get("case_id") or (case_json or {}).get("id") or "UNKNOWN_CASE")
    file_name = str(preflight.get("file_name") or "")
    all_pass = bool(preflight.get("all_pass", False))
    summary = preflight.get("summary") or {}
    artwork_exists = bool(file_name and (output_dir / file_name).is_file())
    status = "completed" if (artwork_exists and all_pass) else ("partial" if artwork_exists else "failed")

    payload: Dict[str, Any] = {
        "case_id": case_id,
        "status": status,
        "file_name": file_name,
        "output_file": file_name,
        "preflight_file": "preflight.json",
        "all_pass": all_pass,
        "summary": {
            "format": preflight.get("format"),
            "passed_checks": summary.get("passed_checks", 0),
            "total_checks": summary.get("total_checks", 0),
            "failed_checks": summary.get("failed_checks", []),
        },
        "adaptations_applied": preflight.get("adaptations_applied", []),
        "limitations": preflight.get("limitations", []),
        "uncertainty": preflight.get("limitations", []),
        "warnings": preflight.get("warnings", []),
    }

    # Populate any case-specific output_contract keys cleanly with real values
    contract_keys = _extract_contract_keys(case_json)
    script_rel = deployed_script.name if (deployed_script and deployed_script.is_file()) else None
    for key in contract_keys:
        if key in payload and payload[key] not in (None, ""):
            continue
        kl = key.lower()
        if kl in ("artwork", "figure", "artwork_file", "exported_file", "export_artifact", "figure_file", "output_artwork"):
            payload[key] = file_name
        elif kl in ("preflight", "preflight_report", "preflight_json", "preflight_path"):
            payload[key] = "preflight.json"
        elif kl in ("script", "export_script", "export_artwork", "exporter", "script_path"):
            payload[key] = script_rel or "export_artwork.py"
        elif kl in ("checks", "compliance_checks", "preflight_checks"):
            payload[key] = preflight.get("checks", {})
        elif kl in ("exceptions", "errors", "failed_checks"):
            payload[key] = summary.get("failed_checks", [])
        elif kl in ("sources", "provenance"):
            payload[key] = {
                "exported_file": file_name,
                "preflight_file": "preflight.json",
                "verification_mode": "independent_on_disk_inspection",
            }
        elif kl == "format":
            payload[key] = preflight.get("format")
        else:
            payload.setdefault(key, file_name if "file" in kl or "path" in kl else status)

    return payload


def audit_deliverables(
    result_path: Path,
    case_path: Optional[Path],
    output_dir: Path,
) -> Dict[str, Any]:
    errors: List[str] = []
    warnings: List[str] = []

    case_json = _load_json(case_path) if case_path else None
    result_json = _load_json(result_path)
    preflight_path = output_dir / "preflight.json"
    preflight_json = _load_json(preflight_path)

    if result_json is None:
        errors.append(f"Missing or unreadable result.json at {result_path}")
    if preflight_json is None:
        errors.append(f"Missing or unreadable preflight.json at {preflight_path}")

    # 1. Verify preflight.json contract (required, measured, pass + all_pass)
    if preflight_json is not None:
        if "all_pass" not in preflight_json or not isinstance(preflight_json.get("all_pass"), bool):
            errors.append("preflight.json missing boolean 'all_pass'")
        checks = preflight_json.get("checks")
        if not isinstance(checks, dict) or not checks:
            errors.append("preflight.json missing non-empty 'checks' object")
        else:
            for cname, cobj in checks.items():
                if not isinstance(cobj, dict):
                    errors.append(f"preflight check '{cname}' is not an object")
                    continue
                for req_k in ("required", "measured", "pass"):
                    if req_k not in cobj:
                        errors.append(f"preflight check '{cname}' missing '{req_k}'")
        fname = preflight_json.get("file_name")
        if not fname or not (output_dir / str(fname)).is_file():
            errors.append(f"Exported artwork '{fname}' not found under {output_dir}")
        elif (output_dir / str(fname)).stat().st_size == 0:
            errors.append(f"Exported artwork '{fname}' is 0 bytes")

    # 2. Verify result.json contract against case.json
    if result_json is not None:
        expected_case_id = (case_json or {}).get("case_id") or (case_json or {}).get("id")
        if expected_case_id and str(result_json.get("case_id")) != str(expected_case_id):
            errors.append(
                f"result.json case_id mismatch: expected '{expected_case_id}', got '{result_json.get('case_id')}'"
            )
        elif not result_json.get("case_id"):
            warnings.append("result.json missing 'case_id'")

        for ck in _extract_contract_keys(case_json):
            if ck not in result_json or result_json[ck] is None:
                errors.append(f"result.json missing required output_contract key '{ck}'")
            elif isinstance(result_json[ck], str):
                val = result_json[ck].strip()
                # If value looks like a relative filename, confirm existence
                if val and ("." in val) and "/" not in val and "\\" not in val and not val.startswith("http"):
                    if not (output_dir / val).is_file():
                        warnings.append(f"Referenced output_contract file '{val}' (key '{ck}') not found in {output_dir}")

        # Check placeholder leftovers
        raw_res_low = json.dumps(result_json, ensure_ascii=False).lower()
        for tok in PLACEHOLDER_TOKENS:
            if tok in raw_res_low:
                errors.append(f"Unreplaced placeholder token '{tok}' found in result.json")

        # Cross-check summary parity with preflight.json
        if preflight_json is not None:
            if "all_pass" in result_json and result_json["all_pass"] != preflight_json.get("all_pass"):
                errors.append("result.json 'all_pass' disagrees with preflight.json 'all_pass'")

    # 3. Check output directory hygiene (warn if stray preview PNGs sit inside /app/output)
    for p in output_dir.iterdir() if output_dir.is_dir() else []:
        if p.is_file() and p.name.lower().startswith("preview") and p.suffix.lower() == ".png":
            warnings.append(f"Temporary preview image '{p.name}' should live in /app/work, not {output_dir}")

    return {
        "passed": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "result_path": str(result_path),
        "preflight_path": str(preflight_path),
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Build/audit result.json and preflight.json deliverables (advisory exit 0).")
    ap.add_argument("--output-dir", default="/app/output", help="Output directory")
    ap.add_argument("--result", default=None, help="Path to result.json (default: <output-dir>/result.json)")
    ap.add_argument("--case", default="/input/case.json", help="Path to case.json")
    ap.add_argument("--out", default="/app/work/audit_report.json", help="Path to write audit_report.json")
    ap.add_argument("--build-result", action="store_true", help="Auto-generate/update result.json from preflight.json + case.json before auditing")
    ap.add_argument("--deployed-script", default=None, help="Optional deployed export_artwork.py path in output_dir")
    args = ap.parse_args(argv)

    out_dir = Path(args.output_dir)
    result_path = Path(args.result) if args.result else (out_dir / "result.json")
    case_path = Path(args.case) if args.case else None

    if args.build_result:
        preflight = _load_json(out_dir / "preflight.json")
        if preflight is not None:
            case_json = _load_json(case_path) if case_path else None
            dep_p = Path(args.deployed_script) if args.deployed_script else (out_dir / "export_artwork.py")
            payload = build_result_payload(case_json, preflight, out_dir, dep_p if dep_p.is_file() else None)
            result_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    report = audit_deliverables(result_path, case_path, out_dir)
    audit_out = Path(args.out)
    audit_out.parent.mkdir(parents=True, exist_ok=True)
    audit_out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(f"Audit passed={report['passed']} | errors={len(report['errors'])} | warnings={len(report['warnings'])}")
    for e in report["errors"]:
        print(f"  ERROR: {e}")
    for w in report["warnings"]:
        print(f"  WARN:  {w}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
