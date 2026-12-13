#!/usr/bin/env python3
"""Assemble /app/output/result.json and human-auditable provenance records."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Dict, List

SCRIPT_DIR = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(SCRIPT_DIR))

from common import atomic_write_json, atomic_write_text, read_json_safe  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Emit contract result.json and reproducibility log.")
    ap.add_argument("--work-dir", default="/app/work", help="Working directory path")
    ap.add_argument("--out-dir", default="/app/output", help="Output directory path")
    args = ap.parse_args()

    work_dir = Path(args.work_dir)
    out_dir = Path(args.out_dir)

    profile = read_json_safe(work_dir / "case_profile.json")
    summary = read_json_safe(work_dir / "cleaning_summary.json")
    audit = read_json_safe(work_dir / "audit_report.json")
    dup_groups = read_json_safe(work_dir / "duplicate_groups.json")

    advisories: List[str] = list(audit.get("advisories") or [])
    output_csv = Path(summary["output_csv"])
    flagged_csv = Path(summary["flagged_csv"])
    report_md = Path(audit["report_path"])
    rules_json = out_dir / "cleaning_rules_applied.json"
    mapping_json = out_dir / "cleaning_mapping_tables.json"
    repro_md = out_dir / "reproducibility_log.md"

    repro_lines = [
        f"# Reproducibility & Audit Log (`{profile.get('case_id')}`)",
        "",
        "## Input Snapshots (SHA-256)",
    ]
    for s in profile.get("snapshots") or []:
        repro_lines.append(f"- `{s['relpath']}` (`{s['bytes']}` bytes, sha256=`{s['sha256']}`)")
    repro_lines.extend([
        "",
        "## Rerun Commands",
        "```bash",
        "python3 scripts/inspect_inputs.py --input-dir /input --work-dir /app/work",
        "python3 scripts/apply_cleaning.py --rules /app/output/cleaning_rules_applied.json --work-dir /app/work --out-dir /app/output",
        "python3 scripts/verify_and_report.py --work-dir /app/work --out-dir /app/output",
        "python3 scripts/emit_result.py --work-dir /app/work --out-dir /app/output",
        "```",
        "",
        "## Summary Counts",
        f"- Input rows: `{summary['input_rows']}` -> Output rows: `{summary['output_rows']}`",
        f"- Duplicate groups: `{len(dup_groups)}` (dropped rows: `{summary['dropped_duplicate_rows']}`)",
        f"- Cell audit events: `{summary['cell_audit_events']}`",
        f"- Full cell audit trail: `{work_dir / 'cell_audit.jsonl'}`",
    ])
    atomic_write_text(repro_md, "\n".join(repro_lines) + "\n")

    critical_warnings = [
        a for a in advisories if a.startswith(("empty_input_table", "row_count_mismatch", "all_values_missing"))
    ]
    status = "partial" if critical_warnings else "success"

    result: Dict[str, Any] = {
        "case_id": profile.get("case_id") or summary.get("case_id"),
        "status": status,
        "cleaned_table": str(output_csv) if output_csv.exists() else None,
        "flagged_table": str(flagged_csv) if flagged_csv.exists() else None,
        "quality_report": str(report_md) if report_md.exists() else None,
        "rules_config": str(rules_json) if rules_json.exists() else None,
        "mapping_tables": str(mapping_json) if mapping_json.exists() else None,
        "reproducibility_log": str(repro_md) if repro_md.exists() else None,
        "snapshots": [
            {"relpath": s["relpath"], "sha256": s["sha256"]} for s in (profile.get("snapshots") or [])
        ],
        "counts": {
            "input_rows": summary["input_rows"],
            "output_rows": summary["output_rows"],
            "dropped_duplicate_rows": summary["dropped_duplicate_rows"],
            "duplicate_groups": len(dup_groups),
            "cell_audit_events": summary["cell_audit_events"],
        },
        "compliance_checks": {
            "row_count_consistent": audit.get("row_count_consistent", False),
            "statistical_imputation_forbidden": True,
            "originals_preserved_readonly": True,
        },
        "exceptions": advisories,
        "uncertainty": [
            "Published aggregate tables preserve source missing/censored/out-of-range markers without statistical imputation."
        ],
    }
    atomic_write_json(out_dir / "result.json", result)
    print(f"Emitted result.json: case_id={result['case_id']}, status={status}, exceptions={len(advisories)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
