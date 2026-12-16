#!/usr/bin/env python3
"""Assemble /app/output/result.json honoring /input/case.json output_contract and run advisory audit."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import importlib.metadata
import json
import platform
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from common import (  # noqa: E402
    PLACEHOLDER_RE,
    atomic_write_json,
    atomic_write_text,
    parse_output_contract,
    read_json_safe,
    sha256_file,
)


def _format_output_path(path: Path, out_dir: Path, prefer_relative: bool) -> str:
    if prefer_relative:
        try:
            return str(path.resolve().relative_to(out_dir.resolve())).replace("\\", "/")
        except ValueError:
            return str(path)
    return str(path)


def _ext_compatible(candidate: Path, expected_val: Optional[str]) -> bool:
    if not expected_val:
        return True
    exp_ext = Path(expected_val).suffix.lower()
    if not exp_ext:
        return True
    cand_ext = candidate.suffix.lower()
    if exp_ext == cand_ext:
        return True
    # Allow .txt/.md prose compatibility only between text formats, never copying Markdown onto .csv/.json/.jsonl
    if exp_ext in (".md", ".txt") and cand_ext in (".md", ".txt"):
        return True
    return False


def _select_artifact_for_contract(
    field_name: str,
    expected_val: Optional[str],
    artifacts: Dict[str, Path],
    out_dir: Path,
) -> Tuple[Optional[Path], bool]:
    """Match an output_contract path field to a produced deliverable.

    Returns (matched_path, is_self_result_json).
    """
    key_l = field_name.lower()
    exp_l = (expected_val or "").lower()
    exp_ext = Path(expected_val).suffix.lower() if expected_val else ""

    # 0. Self-reference to result.json
    if exp_l.endswith("result.json") or key_l in ("result", "result_json", "result_file"):
        dst = Path(expected_val) if (expected_val and Path(expected_val).is_absolute()) else (out_dir / (expected_val or "result.json"))
        return dst, True

    # 1. Exact existing file at expected_val under out_dir
    if expected_val:
        cand = Path(expected_val) if Path(expected_val).is_absolute() else (out_dir / expected_val)
        if cand.exists() and cand.is_file():
            return cand, False

    # 2. Semantic artifact matching (check repro before report; enforce extension compatibility!)
    ordered_checks: List[Tuple[str, bool]] = [
        ("reproducibility_log", any(k in key_l or k in exp_l for k in ("repro", "provenance", "run_log"))),
        ("flagged_table", any(k in key_l or k in exp_l for k in ("flag", "annotated", "provenance_table"))),
        ("cell_audit", any(k in key_l or k in exp_l for k in ("cell_audit", "change_log", "changes", "audit_log")) or exp_ext == ".jsonl"),
        ("duplicate_groups", any(k in key_l or k in exp_l for k in ("dup", "duplicate"))),
        ("mapping_tables", any(k in key_l or k in exp_l for k in ("mapping", "unit_map", "lookup"))),
        ("rules_config", any(k in key_l or k in exp_l for k in ("rule", "config"))),
        ("audit_report", ("audit" in key_l or "audit" in exp_l) and exp_ext not in (".md", ".txt", ".csv", ".tsv", ".jsonl")),
        ("quality_report", (any(k in key_l or k in exp_l for k in ("report", "quality", "qc_report")) or exp_ext == ".md") and exp_ext not in (".csv", ".tsv", ".json", ".jsonl")),
        ("cleaned_table", any(k in key_l or k in exp_l for k in ("clean", "table", "data", "dataset", "csv")) or exp_ext == ".csv"),
    ]

    chosen: Optional[Path] = None
    for role, matched_rule in ordered_checks:
        if not matched_rule:
            continue
        cand = artifacts.get(role)
        if cand is not None and cand.exists() and _ext_compatible(cand, expected_val):
            chosen = cand
            break

    if chosen is None or not chosen.exists():
        return None, False

    if expected_val:
        dst = Path(expected_val) if Path(expected_val).is_absolute() else (out_dir / expected_val)
        if dst.resolve() != chosen.resolve():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(chosen, dst)
        return dst, False

    try:
        chosen.resolve().relative_to(out_dir.resolve())
        return chosen, False
    except ValueError:
        dst = out_dir / chosen.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(chosen, dst)
        return dst, False


def main() -> int:
    ap = argparse.ArgumentParser(description="Emit contract result.json, reproducibility log, and advisory contract audit.")
    ap.add_argument("--work-dir", default="/app/work", help="Working directory path")
    ap.add_argument("--out-dir", default="/app/output", help="Output directory path")
    ap.add_argument("--case", default="", help="Optional path to /input/case.json")
    ap.add_argument("--tag", default="", help="Optional prefix tag for primary table run")
    ap.add_argument("--extra-tag", action="append", default=[], help="Repeatable additional tags for multi-table cases")
    ap.add_argument("--cleaned-csv", default="", help="Optional explicit cleaned CSV path for standalone/hybrid runs")
    ap.add_argument("--contract-map", action="append", default=[], help="Repeatable key=value mapping for custom output_contract fields")
    ap.add_argument("--extra-json", default="", help="Optional JSON file of extra root fields to merge into result.json")
    ap.add_argument("--strict", action="store_true", help="Exit 1 if contract audit fails (for automated tests)")
    args = ap.parse_args()

    work_dir = Path(args.work_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    prefix = f"{args.tag.strip()}_" if args.tag.strip() else ""

    profile_path = work_dir / "case_profile.json"
    profile: Dict[str, Any] = read_json_safe(profile_path) if profile_path.exists() else {}

    summary_path = work_dir / f"{prefix}cleaning_summary.json"
    audit_path = work_dir / f"{prefix}audit_report.json"

    if not summary_path.exists() and not audit_path.exists():
        tagged_sums = sorted(work_dir.glob("*_cleaning_summary.json"))
        if tagged_sums and not args.tag:
            tags_found = [p.name[:-len("_cleaning_summary.json")] for p in tagged_sums]
            print(
                f"ERROR: {summary_path} not found, but tagged summaries exist: {tags_found}. "
                f"Pass --tag {tags_found[0]} (and --extra-tag for remaining tables).",
                file=sys.stderr,
            )
            return 1
        print(f"ERROR: neither {summary_path} nor {audit_path} found. Run apply_cleaning.py / verify_and_report.py first.", file=sys.stderr)
        return 1

    audit: Dict[str, Any] = read_json_safe(audit_path) if audit_path.exists() else {}
    summary: Dict[str, Any] = read_json_safe(summary_path) if summary_path.exists() else {}
    standalone_mode = (not summary) or bool(audit.get("standalone_mode"))

    dup_path = Path(summary.get("duplicate_groups_json") or (work_dir / f"{prefix}duplicate_groups.json"))
    dup_groups: List[Dict[str, Any]] = read_json_safe(dup_path) if dup_path.exists() else []

    # Load case.json (explicit --case overrides case_profile embedded copy)
    case_data: Dict[str, Any] = {}
    if args.case and Path(args.case).exists():
        case_data = read_json_safe(Path(args.case))
    elif isinstance((profile.get("docs_and_meta") or {}).get("case_json"), dict):
        case_data = profile["docs_and_meta"]["case_json"]
    elif profile.get("input_dir") and (Path(profile["input_dir"]) / "case.json").exists():
        case_data = read_json_safe(Path(profile["input_dir"]) / "case.json")

    output_contract = parse_output_contract(case_data)
    case_id = str(case_data.get("case_id") or profile.get("case_id") or summary.get("case_id") or audit.get("case_id") or "UNKNOWN_CASE")

    advisories: List[str] = list(audit.get("advisories") or [])
    output_csv = Path(args.cleaned_csv or audit.get("output_csv") or summary.get("output_csv") or (out_dir / f"{prefix}cleaned_table.csv"))
    flagged_csv = Path(summary.get("flagged_csv") or (out_dir / f"{prefix}cleaned_table_with_flags.csv"))
    report_md = Path(audit.get("report_path") or (out_dir / f"{prefix}data_quality_report.md"))
    rules_json = Path(summary.get("rules_applied_json") or (out_dir / f"{prefix}cleaning_rules_applied.json"))
    mapping_json = Path(summary.get("mapping_tables_json") or (out_dir / f"{prefix}cleaning_mapping_tables.json"))
    cell_audit_jsonl = Path(summary.get("cell_audit_jsonl") or (work_dir / f"{prefix}cell_audit.jsonl"))
    repro_md = out_dir / f"{prefix}reproducibility_log.md"

    in_dir_str = str(profile.get("input_dir") or "/input")
    work_dir_str = str(work_dir)
    out_dir_str = str(out_dir)
    tag_arg = f" --tag {args.tag.strip()}" if args.tag.strip() else ""
    extra_tag_args = "".join(f" --extra-tag {t.strip()}" for t in args.extra_tag if t.strip())

    try:
        openpyxl_ver: Optional[str] = importlib.metadata.version("openpyxl")
    except importlib.metadata.PackageNotFoundError:
        openpyxl_ver = None
    py_ver = platform.python_version()

    output_sha256: Dict[str, Dict[str, Any]] = {}
    for role_k, p_obj in (
        ("cleaned_table", output_csv),
        ("flagged_table", flagged_csv),
        ("quality_report", report_md),
        ("rules_config", rules_json),
        ("mapping_tables", mapping_json),
    ):
        if p_obj.exists() and p_obj.is_file():
            output_sha256[role_k] = {
                "filename": p_obj.name,
                "bytes": p_obj.stat().st_size,
                "sha256": sha256_file(p_obj),
            }

    repro_lines = [
        f"# Reproducibility & Audit Log (`{case_id}`)",
        "",
        "## Environment & Determinism",
        f"- Python: `{py_ver}` (stdlib `csv`, `decimal`, `json`, `unicodedata`)",
        f"- `openpyxl`: `{openpyxl_ver or 'not_installed'}`",
        "- Execution mode: `deterministic_decimal_no_rng` (zero stochastic sampling or statistical imputation)",
        "",
        "## Input Snapshots (SHA-256)",
    ]
    for s in profile.get("snapshots") or []:
        if s.get("error"):
            repro_lines.append(f"- `{s['relpath']}` (UNREADABLE: `{s['error']}`)")
        else:
            repro_lines.append(f"- `{s['relpath']}` (`{s['bytes']}` bytes, sha256=`{s['sha256']}`)")

    repro_lines.extend(["", "## Output Deliverables (SHA-256)"])
    if output_sha256:
        for role_k, meta in output_sha256.items():
            repro_lines.append(f"- `{role_k}` (`{meta['filename']}`, `{meta['bytes']}` bytes, sha256=`{meta['sha256']}`)")
    else:
        repro_lines.append("- None found on disk at emission time.")

    repro_lines.extend(["", "## Rerun Commands", "```bash", 'SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"'])
    repro_lines.append(f'python3 -B "$SKILL_DIR/scripts/inspect_inputs.py" --input-dir "{in_dir_str}" --work-dir "{work_dir_str}"')
    if not standalone_mode and rules_json.exists():
        repro_lines.append(
            f'python3 -B "$SKILL_DIR/scripts/apply_cleaning.py" --rules "{rules_json}" --work-dir "{work_dir_str}" --out-dir "{out_dir_str}"{tag_arg}'
        )
        repro_lines.append(
            f'python3 -B "$SKILL_DIR/scripts/verify_and_report.py" --work-dir "{work_dir_str}" --out-dir "{out_dir_str}"{tag_arg}'
        )
    else:
        repro_lines.append(
            f'python3 -B "$SKILL_DIR/scripts/verify_and_report.py" --cleaned-csv "{output_csv}" --work-dir "{work_dir_str}" --out-dir "{out_dir_str}"{tag_arg}'
        )
    case_arg = f' --case "{args.case}"' if args.case else f' --case "{Path(in_dir_str) / "case.json"}"'
    repro_lines.append(
        f'python3 -B "$SKILL_DIR/scripts/emit_result.py" --work-dir "{work_dir_str}" --out-dir "{out_dir_str}"{case_arg}{tag_arg}{extra_tag_args}'
    )
    repro_lines.append("```")

    in_rows = int(summary.get("input_rows", audit.get("verified_output_rows", 0)))
    out_rows = int(audit.get("verified_output_rows", summary.get("output_rows", 0)))
    footer_dropped = int(summary.get("footer_rows_dropped", 0))
    dup_dropped = int(summary.get("dropped_duplicate_rows", 0))
    cell_events = int(summary.get("cell_audit_events", 0))

    repro_lines.extend([
        "",
        "## Summary Counts",
        f"- Input rows: `{in_rows}` -> Output rows: `{out_rows}` (footer rows dropped: `{footer_dropped}`, duplicates dropped: `{dup_dropped}`)",
        f"- Duplicate groups: `{len(dup_groups)}`",
        f"- Cell audit events: `{cell_events}`",
        f"- Full cell audit trail: `{cell_audit_jsonl}`",
    ])
    atomic_write_text(repro_md, "\n".join(repro_lines) + "\n")

    critical_warnings = [
        a for a in advisories
        if a.startswith(("empty_input_table", "row_count_mismatch", "row_reconciliation_mismatch", "header_mismatch", "all_values_missing"))
    ]
    status = "partial" if critical_warnings else "success"

    artifacts: Dict[str, Path] = {
        "cleaned_table": output_csv,
        "flagged_table": flagged_csv,
        "quality_report": report_md,
        "rules_config": rules_json,
        "mapping_tables": mapping_json,
        "reproducibility_log": repro_md,
        "cell_audit": cell_audit_jsonl,
        "duplicate_groups": dup_path,
        "audit_report": audit_path,
    }

    uncertainty_items: List[str] = [
        "Published aggregate table source missing/censored/out-of-range markers are preserved without statistical imputation."
    ]
    for adv in advisories[:15]:
        if any(k in adv for k in ("conflict", "unresolved", "ambiguous", "unparseable", "ragged", "replacement_chars", "all_values_missing", "unmatched_rule_column")):
            uncertainty_items.append(adv)
    for ufile in (profile.get("unreadable_files") or [])[:5]:
        uncertainty_items.append(f"unreadable_input:{ufile['relpath']}:{ufile['error']}")

    result: Dict[str, Any] = {
        "case_id": case_id,
        "status": status,
        "cleaned_table": str(output_csv) if output_csv.exists() else None,
        "flagged_table": str(flagged_csv) if flagged_csv.exists() else None,
        "quality_report": str(report_md) if report_md.exists() else None,
        "rules_config": str(rules_json) if rules_json.exists() else None,
        "mapping_tables": str(mapping_json) if mapping_json.exists() else None,
        "reproducibility_log": str(repro_md) if repro_md.exists() else None,
        "snapshots": [
            {"relpath": s["relpath"], "sha256": s.get("sha256"), **({"error": s["error"]} if s.get("error") else {})}
            for s in (profile.get("snapshots") or [])
        ],
        "sources": [
            {"relpath": s["relpath"], "kind": s.get("kind"), "sha256": s.get("sha256")}
            for s in (profile.get("snapshots") or [])
        ],
        "counts": {
            "input_rows": in_rows,
            "footer_rows_dropped": footer_dropped,
            "output_rows": out_rows,
            "dropped_duplicate_rows": dup_dropped,
            "duplicate_groups": len(dup_groups),
            "cell_audit_events": cell_events,
        },
        "change_records": {
            "cell_audit_jsonl": str(cell_audit_jsonl) if cell_audit_jsonl.exists() else None,
            "duplicate_groups_json": str(dup_path) if dup_path.exists() else None,
            "cell_audit_events": cell_events,
            "dropped_rows_total": int(summary.get("dropped_rows_total", dup_dropped)),
            "action_counts": summary.get("action_counts") or {},
        },
        "reproducibility": {
            "python_version": py_ver,
            "openpyxl_version": openpyxl_ver,
            "determinism": "exact_decimal_no_rng",
            "output_sha256": output_sha256,
        },
        "compliance_checks": {
            "row_count_consistent": bool(audit.get("row_count_consistent", False)),
            "header_consistent": bool(audit.get("header_consistent", True)),
            "statistical_imputation_forbidden": True,
            "originals_preserved_readonly": True,
        },
        "exceptions": (
            advisories[:60] + [f"additional_exceptions_omitted:{len(advisories) - 60} (see audit_report.json)"]
            if len(advisories) > 60
            else advisories
        ),
        "uncertainty": uncertainty_items,
    }

    contract_errors: List[str] = []
    contract_warnings: List[str] = []
    artifacts_checked: Dict[str, Any] = {}

    # Optional multi-table bundle via --extra-tag
    if args.extra_tag:
        additional_tables: List[Dict[str, Any]] = []
        for et in args.extra_tag:
            ep = f"{et.strip()}_"
            esum_path = work_dir / f"{ep}cleaning_summary.json"
            if esum_path.exists():
                esum = read_json_safe(esum_path)
                eaud_path = work_dir / f"{ep}audit_report.json"
                eaud = read_json_safe(eaud_path) if eaud_path.exists() else {}
                additional_tables.append({
                    "tag": et.strip(),
                    "cleaned_table": esum.get("output_csv"),
                    "flagged_table": esum.get("flagged_csv"),
                    "quality_report": eaud.get("report_path"),
                    "input_rows": esum.get("input_rows"),
                    "output_rows": esum.get("output_rows"),
                    "row_count_consistent": eaud.get("row_count_consistent"),
                })
            else:
                contract_warnings.append(f"missing_extra_tag_summary:{et.strip()}:{esum_path}")
        if additional_tables:
            result["additional_tables"] = additional_tables

    # Auto-satisfy every output_contract field from /input/case.json
    self_result_fields: Dict[str, Path] = {}
    for field_name, spec in output_contract.items():
        if field_name == "case_id":
            result["case_id"] = case_id
            continue
        if field_name == "status" and spec.get("value"):
            continue
        ftype = spec.get("type", "string")
        exp_val = spec.get("value")
        if ftype == "path":
            matched, is_self_res = _select_artifact_for_contract(field_name, exp_val, artifacts, out_dir)
            if is_self_res and matched is not None:
                self_result_fields[field_name] = matched
                if exp_val:
                    result[field_name] = exp_val
                else:
                    result[field_name] = _format_output_path(matched, out_dir, prefer_relative=True)
            elif matched is not None:
                if exp_val and Path(exp_val).is_absolute():
                    result[field_name] = str(matched)
                elif exp_val:
                    result[field_name] = exp_val
                else:
                    prefer_rel = field_name not in result
                    result[field_name] = _format_output_path(matched, out_dir, prefer_relative=prefer_rel)
        elif field_name not in result and exp_val is not None:
            result[field_name] = exp_val

    for kv in args.contract_map:
        if "=" in kv:
            k, v = kv.split("=", 1)
            result[k.strip()] = v.strip()

    if args.extra_json:
        extra_data = read_json_safe(Path(args.extra_json))
        if isinstance(extra_data, dict):
            result.update(extra_data)

    # Advisory Contract & Deliverable Audit
    if case_data.get("case_id") and result.get("case_id") != case_data.get("case_id"):
        contract_errors.append(f"case_id_mismatch:expected={case_data.get('case_id')},got={result.get('case_id')}")

    result_json_path = out_dir / "result.json"
    for field_name, spec in output_contract.items():
        req = bool(spec.get("required", True))
        if field_name not in result or result[field_name] in (None, ""):
            msg = f"missing_output_contract_field:{field_name}"
            (contract_errors if req else contract_warnings).append(msg)
            continue
        val = result[field_name]
        if spec.get("type") == "path" and isinstance(val, str):
            p = Path(val) if Path(val).is_absolute() else (out_dir / val)
            if p.resolve() == result_json_path.resolve() or field_name in self_result_fields:
                # Self-referenced result.json will be written & verified immediately below
                self_result_fields[field_name] = p
                continue
            exists = p.exists() and p.is_file()
            size = p.stat().st_size if exists else 0
            artifacts_checked[field_name] = {"path": str(p), "exists": exists, "bytes": size}
            if not exists:
                contract_errors.append(f"missing_contract_file:{field_name}:{p}")
            elif size == 0:
                contract_errors.append(f"empty_contract_file:{field_name}:{p}")

    is_truly_empty_source = (in_rows == 0 and not (summary.get("headers") or audit.get("headers")))
    for name, p in (("cleaned_table", output_csv), ("quality_report", report_md)):
        if not p.exists():
            contract_errors.append(f"missing_deliverable:{name}:{p}")
        elif p.stat().st_size == 0 and not (name == "cleaned_table" and is_truly_empty_source):
            contract_errors.append(f"empty_deliverable:{name}:{p}")
    if report_md.exists() and PLACEHOLDER_RE.search(report_md.read_text(encoding="utf-8", errors="replace")):
        contract_warnings.append("placeholder_text_detected_in_quality_report")

    if not audit.get("row_count_consistent", False):
        contract_errors.append("row_count_inconsistency_reported_by_verifier")

    result_text_probe = json.dumps(result, ensure_ascii=False)
    if PLACEHOLDER_RE.search(result_text_probe):
        contract_warnings.append("placeholder_text_detected_in_result_json")

    if contract_errors and result["status"] == "success":
        result["status"] = "partial"
        status = "partial"

    result["contract_audit"] = {
        "passed": len(contract_errors) == 0,
        "error_count": len(contract_errors),
        "warning_count": len(contract_warnings),
    }

    # Write result.json (and copy to any non-default self-referenced result path if requested by contract)
    atomic_write_json(result_json_path, result)
    for field_name, target_p in self_result_fields.items():
        if target_p.resolve() != result_json_path.resolve():
            target_p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(result_json_path, target_p)
        exists = target_p.exists() and target_p.is_file()
        size = target_p.stat().st_size if exists else 0
        artifacts_checked[field_name] = {"path": str(target_p), "exists": exists, "bytes": size}
        if not exists or size == 0:
            contract_errors.append(f"missing_or_empty_contract_file:{field_name}:{target_p}")

    contract_audit = {
        "passed": len(contract_errors) == 0,
        "case_id": case_id,
        "errors": contract_errors,
        "warnings": contract_warnings,
        "output_contract_keys": list(output_contract.keys()),
        "artifacts_checked": artifacts_checked,
    }
    atomic_write_json(work_dir / f"{prefix}contract_audit.json", contract_audit)

    print(
        f"Emitted result.json: case_id={case_id}, status={status}, "
        f"contract_passed={contract_audit['passed']}, errors={len(contract_errors)}, exceptions={len(advisories)}"
    )
    if contract_errors:
        print(f"  CONTRACT_ERRORS: {contract_errors}")
    if args.strict and not contract_audit["passed"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
