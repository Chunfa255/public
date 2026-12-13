#!/usr/bin/env python3
"""Advisory end-to-end compliance auditor for paper-to-academic-PPT Harbor deliverables."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

from pptx import Presentation

FIG_REF_RE = re.compile(r"\b(?:Fig(?:ure)?\.?|图)\s*(\d+[A-Za-z]?)\b", re.I)
TBL_REF_RE = re.compile(r"\b(?:Table|Tab\.?|表)\s*(\d+[A-Za-z]?)\b", re.I)
DATA_CLAIM_RE = re.compile(r"\b(?:measured|experimental data|empirical curve|error bars?|p\s*<|outperforms?|achieves?\s+\d|实验数据|实测结果)\b", re.I)


def extract_contract_fields(contract: Any) -> list[str]:
    if isinstance(contract, list):
        return [str(x) for x in contract if isinstance(x, (str, int))]
    if isinstance(contract, dict):
        if isinstance(contract.get("required"), list):
            return [str(x) for x in contract["required"]]
        if isinstance(contract.get("fields"), dict):
            return list(contract["fields"].keys())
        if isinstance(contract.get("properties"), dict):
            return list(contract["properties"].keys())
        return [k for k in contract.keys() if k not in ("type", "description", "format")]
    return []


def tokenize_for_overlap(text: str) -> set[str]:
    toks = re.findall(r"[A-Za-z0-9]+|[\u4e00-\u9fff]", text.lower())
    return {t for t in toks if len(t) > 1 or ord(t[0]) > 127}


def audit(
    result_path: Path,
    case_path: Path | None,
    pptx_path: Path | None,
    paper_index_path: Path | None,
    render_report_path: Path | None,
) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    checks: dict[str, Any] = {}

    # 1. Validate result.json & output_contract
    if not result_path.exists():
        errors.append(f"Missing result.json at {result_path}")
        result_data: dict[str, Any] = {}
    else:
        try:
            result_data = json.loads(result_path.read_text(encoding="utf-8"))
            if not isinstance(result_data, dict):
                errors.append("result.json root must be a JSON object.")
                result_data = {}
        except Exception as exc:
            errors.append(f"Invalid JSON in result.json: {exc}")
            result_data = {}

    case_data: dict[str, Any] = {}
    if case_path and case_path.exists():
        try:
            case_data = json.loads(case_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    expected_case_id = case_data.get("case_id") or case_data.get("id")
    if expected_case_id and result_data.get("case_id") != expected_case_id:
        errors.append(f"case_id mismatch: result has '{result_data.get('case_id')}', expected '{expected_case_id}'.")

    contract_fields = extract_contract_fields(case_data.get("output_contract"))
    mandatory = ["case_id", "status", "sources", "uncertainty", "change_records"]
    missing_contract = [f for f in contract_fields if f not in result_data]
    missing_envelope = [f for f in mandatory if f not in result_data]
    if missing_contract:
        errors.append(f"Missing output_contract fields in result.json: {missing_contract}")
    if missing_envelope:
        warnings.append(f"Missing recommended provenance envelope keys in result.json: {missing_envelope}")
    checks["contract_fields_checked"] = contract_fields
    checks["missing_contract_fields"] = missing_contract

    # 2. Load paper_index registries
    valid_fig_nums: set[str] = set()
    schematic_fig_nums: set[str] = set()
    valid_tbl_nums: set[str] = set()
    if paper_index_path and paper_index_path.exists():
        pidx = json.loads(paper_index_path.read_text(encoding="utf-8"))
        for f in pidx.get("figures", []):
            num = str(f.get("figure_num", "")).lower()
            if num:
                valid_fig_nums.add(num)
                if f.get("visual_kind") == "schematic_or_diagram":
                    schematic_fig_nums.add(num)
        for t in pidx.get("tables", []):
            num = str(t.get("table_num", "")).lower()
            if num:
                valid_tbl_nums.add(num)

    # 3. Inspect PPTX citations, slide count, and notes distinctiveness
    if pptx_path and pptx_path.exists():
        try:
            prs = Presentation(str(pptx_path))
            slide_count = len(prs.slides)
            checks["pptx_readable"] = True
            checks["slide_count"] = slide_count

            # Check slide count bounds if declared in case_data
            min_s = case_data.get("min_slides")
            max_s = case_data.get("max_slides")
            exact_s = case_data.get("slide_count") or case_data.get("target_slide_count")
            if isinstance(exact_s, int) and slide_count != exact_s:
                warnings.append(f"Slide count ({slide_count}) differs from case target ({exact_s}).")
            if isinstance(min_s, int) and slide_count < min_s:
                warnings.append(f"Slide count ({slide_count}) below min_slides ({min_s}).")
            if isinstance(max_s, int) and slide_count > max_s:
                warnings.append(f"Slide count ({slide_count}) exceeds max_slides ({max_s}).")

            missing_notes_slides: list[int] = []
            repetitive_notes_slides: list[int] = []
            invalid_fig_refs: list[dict[str, Any]] = []
            invalid_tbl_refs: list[dict[str, Any]] = []
            schematic_cautions: list[dict[str, Any]] = []

            for s_idx, slide in enumerate(prs.slides, start=1):
                slide_texts = []
                for shp in slide.shapes:
                    if shp.has_text_frame and shp.text_frame.text.strip():
                        slide_texts.append(shp.text_frame.text.strip())
                    if shp.has_table:
                        for row in shp.table.rows:
                            slide_texts.append(" ".join(c.text.strip() for c in row.cells))
                full_slide_txt = "\n".join(slide_texts)

                notes_txt = ""
                try:
                    if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                        notes_txt = slide.notes_slide.notes_text_frame.text.strip()
                except Exception:
                    pass

                if s_idx > 1 and not notes_txt:
                    missing_notes_slides.append(s_idx)
                elif notes_txt and full_slide_txt:
                    t_slide = tokenize_for_overlap(full_slide_txt)
                    t_notes = tokenize_for_overlap(notes_txt)
                    if t_slide and t_notes:
                        jaccard = len(t_slide & t_notes) / max(len(t_slide | t_notes), 1)
                        if jaccard > 0.65:
                            repetitive_notes_slides.append(s_idx)

                if valid_fig_nums:
                    seen_f: set[str] = set()
                    has_schematic_label = bool(re.search(r"\b(?:schematic|conceptual|diagram|overview|not measured)\b|示意图|非实测", full_slide_txt, re.I))
                    for m in FIG_REF_RE.finditer(full_slide_txt):
                        fnum = m.group(1).lower()
                        if fnum in seen_f:
                            continue
                        seen_f.add(fnum)
                        if fnum not in valid_fig_nums:
                            invalid_fig_refs.append({"slide": s_idx, "cited": m.group(0)})
                        elif fnum in schematic_fig_nums and DATA_CLAIM_RE.search(full_slide_txt) and not has_schematic_label:
                            schematic_cautions.append({"slide": s_idx, "cited": m.group(0)})

                if valid_tbl_nums:
                    seen_t: set[str] = set()
                    for m in TBL_REF_RE.finditer(full_slide_txt):
                        tnum = m.group(1).lower()
                        if tnum in seen_t:
                            continue
                        seen_t.add(tnum)
                        if tnum not in valid_tbl_nums:
                            invalid_tbl_refs.append({"slide": s_idx, "cited": m.group(0)})

            if missing_notes_slides:
                warnings.append(f"Content slides without speaker notes: {missing_notes_slides}.")
            if repetitive_notes_slides:
                warnings.append(f"Speaker notes closely duplicate slide text (Jaccard > 0.65) on slides: {repetitive_notes_slides}.")
            if invalid_fig_refs:
                errors.append(f"Slide cites figure ID not found in paper_index.json: {invalid_fig_refs}")
            if invalid_tbl_refs:
                errors.append(f"Slide cites table ID not found in paper_index.json: {invalid_tbl_refs}")
            if schematic_cautions:
                warnings.append(f"Verify schematic vs. experimental data phrasing on slides citing schematic figure: {schematic_cautions}")

            # Check slide-level provenance coverage in result.json
            src_list = result_data.get("sources") or result_data.get("content_map") or result_data.get("slide_evidence_map") or []
            if isinstance(src_list, list) and len(src_list) < max(1, slide_count - 1):
                warnings.append(f"Provenance list has only {len(src_list)} entries for {slide_count} slides; verify every content slide has explicit source anchors.")
        except Exception as exc:
            errors.append(f"PPTX failed to open cleanly: {exc}")
            checks["pptx_readable"] = False
    else:
        errors.append(f"Missing editable PPTX deliverable at {pptx_path}")
        checks["pptx_readable"] = False

    # 4. Inspect render report if present
    if render_report_path and render_report_path.exists():
        rrep = json.loads(render_report_path.read_text(encoding="utf-8"))
        checks["pdf_exported"] = rrep.get("pdf_exported", False)
        checks["preview_count"] = len(rrep.get("preview_pngs", []))
        checks["total_geometry_issues"] = rrep.get("total_geometry_issues", 0)
        if not rrep.get("pdf_exported"):
            warnings.append(f"PDF export not produced ({rrep.get('pdf_status_message')}); document honestly in uncertainty.")
        if rrep.get("total_geometry_issues", 0) > 0:
            warnings.append(f"render_report flagged {rrep['total_geometry_issues']} layout geometry warnings; inspect flagged slides.")

    return {
        "passed": len(errors) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "checks": checks,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run advisory compliance audit on PPTX and result.json deliverables.")
    parser.add_argument("--result", default="/app/output/result.json", help="Path to result.json")
    parser.add_argument("--case", default="/input/case.json", help="Path to case.json")
    parser.add_argument("--pptx", default="/app/output/presentation.pptx", help="Path to presentation.pptx")
    parser.add_argument("--paper-index", default="/app/work/paper/paper_index.json", help="Path to paper_index.json")
    parser.add_argument("--render-report", default="/app/work/render_report.json", help="Path to render_report.json")
    parser.add_argument("--out", default="/app/work/audit_report.json", help="Output audit_report.json")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero if errors exist (for local CI only)")
    args = parser.parse_args()

    rep = audit(
        Path(args.result),
        Path(args.case) if args.case else None,
        Path(args.pptx) if args.pptx else None,
        Path(args.paper_index) if args.paper_index else None,
        Path(args.render_report) if args.render_report else None,
    )
    out_p = Path(args.out)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(rep, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    if args.strict and not rep["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
