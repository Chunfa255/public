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
from typing import Any, Dict, List, Set

PLACEHOLDER_PATTERNS = [
    r"\bTODO\b",
    r"\bTBD\b",
    r"\bFIXME\b",
    r"\bplaceholder\b",
    r"lorem ipsum",
    r"\[insert\s+.*?\]",
    r"<fill\s+in.*?>",
]
NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?(?![A-Za-z0-9_])")


def extract_required_fields(contract: Any) -> List[str]:
    if not isinstance(contract, dict):
        return []
    req: List[str] = []
    if isinstance(contract.get("required_fields"), list):
        req.extend(str(x) for x in contract["required_fields"])
    if isinstance(contract.get("fields"), dict):
        req.extend(str(k) for k in contract["fields"].keys())
    if isinstance(contract.get("fields"), list):
        for item in contract["fields"]:
            if isinstance(item, str):
                req.append(item)
            elif isinstance(item, dict) and item.get("name"):
                req.append(str(item["name"]))
    # Fallback: treat top-level keys that aren't meta wrappers as expected fields if explicit list absent
    if not req:
        meta_keys = {"required_fields", "optional_fields", "fields", "files", "description", "format", "schema"}
        for k in contract.keys():
            if k not in meta_keys:
                req.append(str(k))
    return list(dict.fromkeys(req))


def collect_text_numbers(text: str) -> List[float]:
    nums: List[float] = []
    for m in NUMBER_RE.finditer(text):
        try:
            v = float(m.group(0))
            if not (math.isnan(v) or math.isinf(v)):
                nums.append(v)
        except ValueError:
            continue
    return nums


def value_matches_any(target: float, candidates: List[float]) -> bool:
    for c in candidates:
        if target == 0.0:
            if abs(c) < 1e-6:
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

    # 1. Load case brief
    expected_case_id = None
    required_fields: List[str] = []
    if brief_path.exists():
        try:
            brief = json.loads(brief_path.read_text(encoding="utf-8"))
            expected_case_id = brief.get("contract", {}).get("case_id")
            required_fields = extract_required_fields(brief.get("contract", {}).get("output_contract"))
        except Exception as exc:
            add_adv("warn", "case_brief", f"Could not read case_brief.json: {exc}")

    # 2. Check result.json
    result_path = out_dir / "result.json"
    result_obj: Dict[str, Any] = {}
    if not result_path.exists():
        add_adv("high", "result_json", "Missing /app/output/result.json.")
        checks["result_json_exists"] = False
    else:
        checks["result_json_exists"] = True
        try:
            raw_res = result_path.read_text(encoding="utf-8")
            result_obj = json.loads(raw_res)
            checks["result_json_valid"] = True
        except Exception as exc:
            checks["result_json_valid"] = False
            add_adv("high", "result_json", f"Invalid JSON in result.json: {exc}")

    if result_obj:
        # case_id check
        got_cid = result_obj.get("case_id")
        if expected_case_id and expected_case_id != "unknown" and got_cid != expected_case_id:
            add_adv("high", "contract", f"case_id mismatch: expected '{expected_case_id}', got '{got_cid}'.")
        elif not got_cid:
            add_adv("high", "contract", "Missing 'case_id' field in result.json.")

        # output_contract fields
        missing_contract = [f for f in required_fields if f not in result_obj or result_obj[f] in (None, "", [], {})]
        checks["required_contract_fields"] = required_fields
        checks["missing_or_empty_contract_fields"] = missing_contract
        if missing_contract:
            add_adv("high", "contract", f"Missing/empty output_contract fields in result.json: {missing_contract}")

        # Honesty & provenance fields
        for expected_meta, aliases in [
            ("status", ("status",)),
            ("sources", ("sources", "provenance", "data_sources", "evidence")),
            ("uncertainty", ("uncertainty", "limitations", "anomalies", "exceptions")),
            ("change_records", ("change_records", "cleaning_rules", "cleaning_audit", "reproducibility")),
        ]:
            if not any(a in result_obj and result_obj[a] not in (None, "", [], {}) for a in aliases):
                add_adv("medium", "honesty", f"Recommend populating '{expected_meta}' (or equivalent) in result.json.")

        # Placeholder scan
        res_text = json.dumps(result_obj, ensure_ascii=False)
        ph_hits = scan_placeholders(res_text)
        if ph_hits:
            add_adv("high", "placeholder", f"Placeholder-like tokens found in result.json: {ph_hits[:5]}")

    # 3. Collect report text & numeric back-fill reconciliation
    report_texts: List[str] = []
    report_files: List[str] = []
    if out_dir.exists():
        for p in sorted(out_dir.rglob("*.md")):
            txt = p.read_text(encoding="utf-8", errors="replace")
            report_texts.append(txt)
            report_files.append(str(p))
            ph = scan_placeholders(txt)
            if ph:
                add_adv("high", "placeholder", f"Placeholder-like tokens found in {p.name}: {ph[:5]}")
    combined_deliverable_text = "\n".join(report_texts) + "\n" + json.dumps(result_obj, ensure_ascii=False)
    deliverable_numbers = collect_text_numbers(combined_deliverable_text)

    # Load computed facts from all analysis_results*.json in work_dir
    computed_facts: Dict[str, Any] = {}
    if work_dir.exists():
        for af in sorted(work_dir.glob("*analysis*.json")):
            try:
                obj = json.loads(af.read_text(encoding="utf-8"))
                if isinstance(obj.get("facts"), dict):
                    computed_facts.update(obj["facts"])
            except Exception:
                continue

    matched_facts: List[str] = []
    unmatched_facts: List[str] = []
    for fk, fmeta in computed_facts.items():
        val = fmeta.get("value") if isinstance(fmeta, dict) else fmeta
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            if value_matches_any(float(val), deliverable_numbers):
                matched_facts.append(fk)
            else:
                unmatched_facts.append(f"{fk}={val}")

    checks["backfill_reconciliation"] = {
        "n_numeric_facts_checked": len(matched_facts) + len(unmatched_facts),
        "n_matched": len(matched_facts),
        "unmatched_sample": unmatched_facts[:12],
    }
    if unmatched_facts and len(matched_facts) == 0:
        add_adv(
            "medium",
            "backfill",
            f"None of {len(unmatched_facts)} computed numeric facts were found in deliverables; check numeric back-fill.",
        )

    # 4. Artifacts & visual plot audit check
    output_files = [str(p.relative_to(out_dir)).replace("\\", "/") for p in sorted(out_dir.rglob("*")) if p.is_file()] if out_dir.exists() else []
    empty_files = [str(p.relative_to(out_dir)).replace("\\", "/") for p in sorted(out_dir.rglob("*")) if p.is_file() and p.stat().st_size == 0] if out_dir.exists() else []
    if empty_files:
        add_adv("high", "artifacts", f"Zero-byte files in /app/output: {empty_files}")

    plot_audit_path = work_dir / "plot_audit.json"
    if plot_audit_path.exists():
        try:
            pa = json.loads(plot_audit_path.read_text(encoding="utf-8"))
            for fig_item in pa.get("figures") or []:
                for w in fig_item.get("warnings") or []:
                    add_adv("medium", "visual", f"{Path(fig_item.get('png_path', 'fig')).name}: {w}")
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
    audit_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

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
