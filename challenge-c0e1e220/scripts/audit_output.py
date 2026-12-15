#!/usr/bin/env python3
"""Step 5: Advisory (non-blocking) auditor for /app/output/result.json contract, provenance, and statistical rigor."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True


ANTI_PATTERNS = [
    (
        re.compile(r"\bproves?\s+(efficacy|causation|no\s+difference|the\s+null)\b", re.I),
        re.compile(r"\b(not|never|cannot|can't|doesn't|does\s+not|do\s+not|did\s+not|no|nor|neither|without|avoid|avoiding)\b", re.I),
        35,
        "Overclaiming language ('proves efficacy/causation/no difference')",
    ),
    (
        re.compile(r"(证明有效|证明无差异|证明因果|代表个体取值范围|表示个体取值范围|是个体取值范围)"),
        re.compile(r"(不|非|未|无|莫|勿|切忌|避免|并非|不能|无法|而非)"),
        12,
        "Statistical misinterpretation phrase detected (e.g., 证明有效 / 代表个体取值范围)",
    ),
]


def has_unnegated_antipattern(txt: str, rx: re.Pattern, neg_rx: re.Pattern, window: int) -> bool:
    for m in rx.finditer(txt):
        start = m.start()
        prefix = txt[max(0, start - window) : start]
        # Truncate prefix at the latest clause/sentence boundary
        parts = re.split(r"[,，。.;；!！?？\n]", prefix)
        clause_prefix = parts[-1] if parts else prefix
        if not neg_rx.search(clause_prefix):
            return True
    return False
PLACEHOLDER_PATTERNS = [
    re.compile(r"\b(TODO|TBD|FIXME|PLACEHOLDER)\b"),
    re.compile(r"^\s*placeholder\s*$", re.I),
    re.compile(r"[\[<]\s*(placeholder|tbd|todo|insert|fill\s+in|your\s+\w+\s+here)\b", re.I),
]
EFFECT_OR_CI_HINT = re.compile(
    r"(effect_?size|hedges|cohen|cliff|rank_biserial|omega_squared|epsilon_squared|eta_squared|cramer|odds_ratio|r_squared|standardized_beta|ci95|confidence_?interval|置信区间|效应量|95%\s*ci)",
    re.I,
)
PVAL_HINT = re.compile(r"(p_value|p_holm|p_bh_fdr|\bp\s*[=<>]\s*0?\.\d)", re.I)


CONTRACT_META_KEYS = {
    "schema",
    "$schema",
    "type",
    "description",
    "title",
    "additionalProperties",
    "format",
    "version",
    "required_files",
    "expected_files",
    "optional_fields",
    "files",
    "artifacts",
    "deliverables",
    "output_files",
    "result_file",
    "notes",
}
CONTRACT_FILE_KEYS = ("required_files", "expected_files", "files", "artifacts", "deliverables", "output_files")


def _parse_contract_node(oc: Any) -> tuple[list[str], list[str]]:
    fields: list[str] = []
    req_files: list[str] = []
    if isinstance(oc, list):
        return [str(x) for x in oc], []
    if not isinstance(oc, dict):
        return [], []

    for fk in CONTRACT_FILE_KEYS:
        fv = oc.get(fk)
        if isinstance(fv, list):
            for item in fv:
                if isinstance(item, str):
                    req_files.append(item)
                elif isinstance(item, dict):
                    p = item.get("path") or item.get("file") or item.get("name")
                    if p:
                        req_files.append(str(p))
        elif isinstance(fv, dict):
            for item in fv.values():
                if isinstance(item, str):
                    req_files.append(item)
                elif isinstance(item, dict):
                    p = item.get("path") or item.get("file") or item.get("name")
                    if p:
                        req_files.append(str(p))

    for subk in ("required_fields", "required", "fields", "result_fields", "properties"):
        sv = oc.get(subk)
        if isinstance(sv, list) and sv:
            fields = [str(x) for x in sv]
            break
        if isinstance(sv, dict) and sv:
            fields = [str(k) for k in sv.keys()]
            break

    if not fields:
        for nested_k in ("schema", "result_schema", "result_json", "result"):
            nv = oc.get(nested_k)
            if isinstance(nv, (dict, list)):
                nf, nrf = _parse_contract_node(nv)
                if nf:
                    fields = nf
                for f in nrf:
                    if f not in req_files:
                        req_files.append(f)
                if fields:
                    break

    if not fields:
        fields = [str(k) for k in oc.keys() if k not in CONTRACT_META_KEYS]

    return fields, req_files


def extract_contract_spec(case_obj: Any) -> tuple[list[str], list[str]]:
    if not isinstance(case_obj, dict):
        return [], []
    for key in ("output_contract", "outputContract", "expected_output", "result_schema", "contract"):
        oc = case_obj.get(key)
        if isinstance(oc, (dict, list)):
            return _parse_contract_node(oc)
    return [], []


def collect_key_stats_numbers(st: dict[str, Any]) -> list[tuple[str, float]]:
    """Collect key primary computed numeric values from stats_results.json for back-fill verification."""
    anchors: list[tuple[str, float]] = []
    for a in st.get("analyses", []):
        name = str(a.get("name", a.get("type", "analysis")))
        pr = a.get("primary_result")
        if isinstance(pr, dict):
            for k in ("p_value", "statistic_t", "statistic_U", "statistic_F", "statistic_H", "statistic_W", "statistic_chi2"):
                v = pr.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
                    anchors.append((f"{name}.{k}", float(v)))
        if a.get("type") == "regress" and isinstance(a.get("model_fit"), dict):
            for k in ("r_squared", "adj_r_squared", "f_p_value"):
                v = a["model_fit"].get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
                    anchors.append((f"{name}.{k}", float(v)))
    return anchors


def number_matches_any(target: float, pool: list[float]) -> bool:
    for v in pool:
        tol = max(1e-3, 0.02 * abs(target))
        if abs(target - v) <= tol:
            return True
    return False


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
    parser.add_argument("--report", default=None, help="Optional analysis_report.md to check alongside result.json")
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

    raw_text = res_path.read_text(encoding="utf-8-sig")
    nonstandard_constants: list[str] = []

    def _reject_nonstandard(token: str) -> float:
        nonstandard_constants.append(token)
        return float(token)

    try:
        res_obj = json.loads(raw_text, parse_constant=_reject_nonstandard)
    except Exception as exc:
        report = {"passed": False, "fatal": f"Invalid JSON: {exc}", "errors": [str(exc)], "warnings": []}
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[audit_output] FATAL: Invalid JSON in {res_path}: {exc}")
        return 1

    errors: list[str] = []
    warnings: list[str] = []

    if nonstandard_constants or any(not math.isfinite(x) for x in walk_numbers(res_obj)):
        errors.append(
            f"Found non-standard JSON numeric constant(s) NaN/Infinity in result.json: {sorted(set(nonstandard_constants))}"
        )

    if not isinstance(res_obj, dict):
        errors.append("Root of result.json must be a JSON object.")
        res_obj = {}

    # 1. Check case_id & output_contract against /input/case.json
    case_path = Path(args.case)
    expected_case_id = None
    contract_fields: list[str] = []
    contract_files: list[str] = []
    if case_path.exists():
        try:
            case_obj = json.loads(case_path.read_text(encoding="utf-8-sig"))
            if isinstance(case_obj, dict):
                expected_case_id = case_obj.get("case_id") or case_obj.get("caseId") or case_obj.get("id")
                contract_fields, contract_files = extract_contract_spec(case_obj)
        except Exception as exc:
            warnings.append(f"Could not parse {case_path}: {exc}")

    if expected_case_id and str(res_obj.get("case_id", "")) != str(expected_case_id):
        errors.append(f"case_id mismatch: result has '{res_obj.get('case_id')}', expected '{expected_case_id}'.")
    elif not res_obj.get("case_id"):
        errors.append("Missing required root field 'case_id'.")

    for f in contract_fields:
        if f not in res_obj:
            errors.append(f"Missing output_contract root field '{f}'.")

    for cf in contract_files:
        if Path(cf).name == res_path.name:
            continue
        p_cf = Path(cf)
        resolved_cf = p_cf if p_cf.is_absolute() else (res_path.parent / p_cf)
        if not resolved_cf.exists():
            warnings.append(f"Contract required_file does not exist yet: {cf}")

    # 2. Provenance & honesty envelope
    valid_statuses = {"completed", "partial", "unanswerable", "failed"}
    if res_obj.get("status") not in valid_statuses:
        warnings.append(f"status='{res_obj.get('status')}' not in recommended set {sorted(valid_statuses)}.")

    for key in ("sources", "uncertainty", "change_records"):
        if key not in res_obj:
            warnings.append(f"Recommended provenance envelope key '{key}' is missing.")

    # 3. Scan strings (and optional --report) for anti-patterns, placeholders, and bare p-values
    all_strs = walk_strings(res_obj)
    report_text = ""
    if args.report and Path(args.report).exists():
        report_text = Path(args.report).read_text(encoding="utf-8-sig", errors="replace")
        all_strs.append(("report", report_text))

    for path, txt in all_strs:
        for rx in PLACEHOLDER_PATTERNS:
            if rx.search(txt):
                errors.append(f"Unresolved placeholder token detected at {path}")
        for rx, neg_rx, win, msg in ANTI_PATTERNS:
            if has_unnegated_antipattern(txt, rx, neg_rx, win):
                warnings.append(f"{msg} at {path}")

    if PVAL_HINT.search(raw_text) and not EFFECT_OR_CI_HINT.search(raw_text):
        warnings.append("p-value reported without any apparent effect size or 95% CI in result.json.")

    # 4. Check figure/artifact paths mentioned in result.json (path-like strings only, avoiding prose sentences)
    for path, txt in all_strs:
        if path == "report":
            continue
        s = txt.strip()
        if any(s.lower().endswith(ext) for ext in (".png", ".pdf")) and "\n" not in s and len(s) < 260 and not re.search(r"\s{1,}.*\s{1,}", s):
            p = Path(s)
            resolved = p if p.is_absolute() else (res_path.parent / p)
            if not resolved.exists():
                warnings.append(f"Referenced artifact path does not exist: {s} (at {path})")

    # 5. Cross-check reproducibility & numeric back-fill consistency against stats_results.json (advisory)
    stats_path = Path(args.stats)
    backfill_summary: dict[str, Any] = {}
    if stats_path.exists():
        try:
            st = json.loads(stats_path.read_text(encoding="utf-8-sig"))
            res_nums = walk_numbers(res_obj)
            # Also extract numbers embedded in strings inside result.json or optional report
            text_pool = raw_text + ("\n" + report_text if report_text else "")
            for m_num in re.finditer(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", text_pool):
                try:
                    fv = float(m_num.group(0))
                    if math.isfinite(fv):
                        res_nums.append(fv)
                except Exception:
                    pass
            if not res_nums:
                warnings.append("result.json contains zero numeric values despite stats_results.json being present.")
            if st.get("seed") is not None and "seed" not in raw_text.lower():
                warnings.append("Random seed used in stats_results.json is not documented in result.json.")
            anchors = collect_key_stats_numbers(st)
            if anchors:
                matched = [k for k, val in anchors if number_matches_any(val, res_nums)]
                backfill_summary = {
                    "anchor_count": len(anchors),
                    "matched_count": len(matched),
                    "match_ratio": round(len(matched) / len(anchors), 3),
                }
                if len(matched) == 0 and res_obj.get("status") == "completed":
                    warnings.append(
                        "None of the primary statistics/p-values from stats_results.json were found in result.json; verify numeric back-fill consistency."
                    )
        except Exception as exc:
            warnings.append(f"Could not read {stats_path}: {exc}")

    report = {
        "passed": len(errors) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "stats_backfill_check": backfill_summary,
        "advice": "Fix any errors first, review warnings to strengthen scientific rigor, then finalize.",
    }
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")

    print(f"[audit_output] passed={report['passed']} | errors={len(errors)} | warnings={len(warnings)}")
    for e in errors[:5]:
        print(f"  - ERROR: {e}")
    for w in warnings[:5]:
        print(f"  - WARN: {w}")
    # Advisory mode: always exit 0 for valid JSON so the agent is never trapped in a blocking loop
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
