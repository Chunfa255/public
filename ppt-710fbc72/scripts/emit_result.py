#!/usr/bin/env python3
"""Step 5: Deterministically assemble and self-verify contract-compliant /app/output/result.json and companion logs."""

from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import argparse
import json
import re
from pathlib import Path
from typing import Any

EMU_PER_INCH = 914400.0
FORBIDDEN_TOKEN_RE = re.compile(
    r"(?:\b(?:TODO|TBD|FIXME|XXX)\b|(?:\[|<)\s*placeholder\s*(?:\]|>)|^\s*placeholder\s*$|\bplaceholder\s+(?:text|figure|image|title|content)\b|\blorem\s+ipsum\b|\[insert\s+[^\]]+\]|click\s+to\s+add|单击此处添加|点击添加)",
    re.I,
)


def read_json_safe(path: Path | None) -> dict[str, Any]:
    if not path or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def parse_json_arg(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    p = Path(raw)
    if p.is_file():
        return read_json_safe(p)
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def parse_contract_keys(case_data: dict[str, Any], brief: dict[str, Any]) -> list[str]:
    from_brief = (brief.get("constraints") or {}).get("output_contract_keys")
    if isinstance(from_brief, list) and from_brief:
        return [str(k) for k in from_brief]
    oc = case_data.get("output_contract")
    if isinstance(oc, list):
        return [str(x) for x in oc if isinstance(x, str)]
    if isinstance(oc, dict):
        for k in ("required_fields", "fields", "required"):
            v = oc.get(k)
            if isinstance(v, list):
                return [str(x) for x in v if isinstance(x, str)]
            if isinstance(v, dict):
                return [str(x) for x in v.keys()]
        if isinstance(oc.get("properties"), dict) and oc["properties"]:
            return [str(x) for x in oc["properties"].keys()]
        schema = oc.get("schema")
        if isinstance(schema, dict):
            req = schema.get("required") or schema.get("properties")
            if isinstance(req, list):
                return [str(x) for x in req if isinstance(x, str)]
            if isinstance(req, dict):
                return [str(x) for x in req.keys()]
        meta_keys = {
            "required_fields", "fields", "required", "properties", "schema",
            "description", "format", "version", "type", "additionalProperties",
            "$schema", "title", "definitions", "$defs",
        }
        return [str(k) for k in oc.keys() if k not in meta_keys]
    return []


def inspect_pptx_live(pptx_path: Path) -> dict[str, Any]:
    """Fallback live PPTX metadata extraction for hybrid/in-place python-pptx edits without build_manifest.json."""
    out: dict[str, Any] = {
        "output_pptx": str(pptx_path),
        "slide_dimensions_in": [],
        "total_slides": 0,
        "slides": [],
        "resolved_fonts": {},
        "change_records": [],
    }
    if not pptx_path.is_file():
        return out
    try:
        from pptx import Presentation  # type: ignore

        prs = Presentation(str(pptx_path))
        out["slide_dimensions_in"] = [round(prs.slide_width / EMU_PER_INCH, 3), round(prs.slide_height / EMU_PER_INCH, 3)]
        out["total_slides"] = len(prs.slides)
        slides = []
        for idx, slide in enumerate(prs.slides, 1):
            title_txt = ""
            if slide.shapes.title and slide.shapes.title.has_text_frame:
                title_txt = slide.shapes.title.text_frame.text.strip()
            notes_txt = ""
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                notes_txt = slide.notes_slide.notes_text_frame.text.strip()
            slides.append(
                {
                    "slide_number": idx,
                    "slide_id": f"S{idx:02d}",
                    "layout_name": slide.slide_layout.name,
                    "narrative_role": "cover" if idx == 1 else "content",
                    "title": title_txt,
                    "claim": title_txt,
                    "notes_present": bool(notes_txt),
                    "notes": notes_txt,
                    "figure_refs": [],
                    "table_refs": [],
                    "source_refs": [],
                }
            )
        out["slides"] = slides
    except Exception:
        pass
    return out


def build_evidence_map_md(case_id: str, slide_map: list[dict[str, Any]]) -> str:
    lines = [
        f"# Slide-Level Evidence Map (`{case_id}`)",
        "",
        "| Slide | Layout | Role | Claim | Figures / Tables | Source Refs | Notes |",
        "| :---: | :--- | :--- | :--- | :--- | :--- | :---: |",
    ]
    for s in slide_map:
        figs = ", ".join(s.get("figure_refs") or []) or "-"
        tbls = ", ".join(s.get("table_refs") or []) or "-"
        vis = f"Fig: {figs}; Tbl: {tbls}".replace("|", "/")
        refs = ", ".join(f"`{r}`" for r in (s.get("source_refs") or [])) or "-"
        claim = str(s.get("claim") or "").replace("|", "/")
        lay = str(s.get("layout_used") or "").replace("|", "/")
        role = str(s.get("narrative_role") or "-").replace("|", "/")
        lines.append(
            f"| {s.get('slide_number')} (`{s.get('slide_id')}`) | {lay} | {role} | {claim} | {vis} | {refs} | {'Yes' if s.get('notes_present') else 'No'} |"
        )
    return "\n".join(lines) + "\n"


def build_change_log_md(case_id: str, manifest: dict[str, Any], render_rep: dict[str, Any]) -> str:
    lines = [
        f"# Template Adaptation & Export Change Log (`{case_id}`)",
        "",
        f"- **Template**: `{manifest.get('template_path') or 'in-place'}`",
        f"- **Output PPTX**: `{manifest.get('output_pptx')}`",
        f"- **Slide Dimensions (in)**: `{manifest.get('slide_dimensions_in')}`",
        f"- **Total Slides**: `{manifest.get('total_slides')}`",
        f"- **Resolved Fonts**: `{manifest.get('resolved_fonts')}`",
        f"- **Render Status**: `{render_rep.get('render_status') or 'not_run'}` (PDF pages: `{render_rep.get('pdf_page_count', 0)}`, PNGs: `{len(render_rep.get('preview_pngs') or [])}`)",
        "",
        "## Change Records",
    ]
    recs = manifest.get("change_records") or []
    if recs:
        for r in recs:
            lines.append(f"- Slide {r.get('slide_number', 0)} [`{r.get('category', 'change')}`]: {r.get('action', '')}")
    else:
        lines.append("- No fallback modifications required; all slides populated native template layouts directly.")

    subs = render_rep.get("font_substitutions") or []
    if subs:
        lines.extend(["", "## PDF Export Font Substitutions"])
        for s in subs:
            lines.append(f"- `{s.get('declared_font')}` -> {s.get('status')} (PDF fonts: {s.get('pdf_fonts_present', [])[:5]})")

    ows = manifest.get("overflow_warnings") or []
    if ows:
        lines.extend(["", "## Advisory Overflow Warnings"])
        for w in ows:
            lines.append(f"- Slide {w.get('slide_number', 0)} (`{w.get('slot')}` @ {w.get('chosen_font_pt')}pt): {w.get('advice')}")

    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Assemble contract-compliant result.json and companion verification logs.")
    parser.add_argument("--case", default="/input/case.json", help="Path to /input/case.json")
    parser.add_argument("--case-brief", default=None, help="Optional /app/work/case_brief.json")
    parser.add_argument("--spec", default=None, help="Optional /app/work/deck_spec.json")
    parser.add_argument("--manifest", default=None, help="Optional /app/work/build_manifest.json (omit when using --pptx in hybrid/in-place edit mode)")
    parser.add_argument("--pptx", default=None, help="Optional output .pptx path (required if --manifest is omitted)")
    parser.add_argument("--render-report", default=None, help="Optional /app/work/render_report.json")
    parser.add_argument("--audit", default=None, help="Optional /app/work/audit_report.json (run audit_output.py first for verified master/compliance fields)")
    parser.add_argument("--contract-map", default=None, help="Optional JSON file or string mapping custom output_contract keys to result keys or values")
    parser.add_argument("--extra-json", default=None, help="Optional JSON file or string merged into top-level result.json for domain-specific contract fields")
    parser.add_argument("--output-dir", default="/app/output", help="Output directory")
    parser.add_argument("--out", default=None, help="Output result.json path (default: <output-dir>/result.json)")
    args = parser.parse_args()

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    result_path = Path(args.out) if args.out else (out_dir / "result.json")

    case_data = read_json_safe(Path(args.case) if args.case else None)
    brief = read_json_safe(Path(args.case_brief) if args.case_brief else None)
    spec = read_json_safe(Path(args.spec) if args.spec else None)
    manifest = read_json_safe(Path(args.manifest) if args.manifest else None)
    render_rep = read_json_safe(Path(args.render_report) if args.render_report else None)
    audit_rep = read_json_safe(Path(args.audit) if args.audit else None)
    contract_map = parse_json_arg(args.contract_map)
    extra_json = parse_json_arg(args.extra_json)

    pptx_str = args.pptx or manifest.get("output_pptx") or render_rep.get("pptx_path") or str(out_dir / "presentation.pptx")
    pptx_path = Path(pptx_str)
    live_manifest = inspect_pptx_live(pptx_path)
    if not manifest:
        manifest = live_manifest

    case_id = str(case_data.get("case_id") or case_data.get("id") or brief.get("case_id") or "UNKNOWN_CASE")
    pptx_exists = pptx_path.is_file() and pptx_path.stat().st_size > 0

    pdf_str = render_rep.get("pdf_path")
    pdf_exists = bool(pdf_str and Path(pdf_str).is_file() and Path(pdf_str).stat().st_size > 0)
    reported_pngs = render_rep.get("preview_pngs") or []
    verified_pngs = [str(p) for p in reported_pngs if Path(p).is_file()]
    live_slide_count = int(live_manifest.get("total_slides") or 0)
    preview_indices = []
    for preview in verified_pngs:
        number = re.fullmatch(r"slide_([0-9]+)\.png", Path(preview).name)
        preview_indices.append(int(number.group(1)) if number else 0)
    preview_coverage_ok = (
        live_slide_count > 0
        and len(reported_pngs) == len(verified_pngs) == live_slide_count
        and sorted(preview_indices) == list(range(1, live_slide_count + 1))
    )

    # Build slide_evidence_map and speaker notes summary
    slide_evidence_map: list[dict[str, Any]] = []
    speaker_notes_list: list[dict[str, Any]] = []
    layouts_used: dict[str, int] = {}
    spec_slides = spec.get("slides") or []
    for idx_s, sl in enumerate(manifest.get("slides") or []):
        lname = str(sl.get("layout_name") or "")
        if lname:
            layouts_used[lname] = layouts_used.get(lname, 0) + 1
        sp_sl = spec_slides[idx_s] if idx_s < len(spec_slides) and isinstance(spec_slides[idx_s], dict) else {}
        note_txt = str(sp_sl.get("notes") or sp_sl.get("speaker_notes") or sl.get("notes") or "").strip()
        slide_evidence_map.append(
            {
                "slide_number": sl.get("slide_number"),
                "slide_id": sl.get("slide_id"),
                "layout_used": lname,
                "narrative_role": sl.get("narrative_role") or sl.get("requested_role"),
                "claim": sl.get("claim") or sl.get("title") or "",
                "duration_seconds": sl.get("duration_seconds"),
                "figure_refs": sl.get("figure_refs") or [],
                "table_refs": sl.get("table_refs") or [],
                "source_refs": sl.get("source_refs") or [],
                "notes_present": bool(sl.get("notes_present") or note_txt),
            }
        )
        speaker_notes_list.append(
            {
                "slide_number": sl.get("slide_number"),
                "slide_id": sl.get("slide_id"),
                "notes": note_txt,
            }
        )

    # Collect sources
    sources: list[dict[str, Any]] = []
    seen_src: set[tuple[str, str]] = set()
    for s_item in (spec.get("sources") or []):
        if isinstance(s_item, dict):
            key = (str(s_item.get("claim_or_slide", "")), str(s_item.get("location", "")))
            if key not in seen_src:
                seen_src.add(key)
                sources.append(s_item)
    for sl in manifest.get("slides") or []:
        sid = str(sl.get("slide_id") or f"S{sl.get('slide_number', 0):02d}")
        for q in (sl.get("source_quotes") or []):
            if isinstance(q, dict):
                entry = {
                    "claim_or_slide": sid,
                    "source_file": q.get("source_file") or "source_material",
                    "location": q.get("location") or "",
                    "quote": q.get("quote") or "",
                }
                key = (sid, str(entry["location"]))
                if key not in seen_src:
                    seen_src.add(key)
                    sources.append(entry)
        for ref in (sl.get("source_refs") or []):
            key = (sid, str(ref))
            if key not in seen_src:
                seen_src.add(key)
                sources.append(
                    {
                        "claim_or_slide": sid,
                        "source_file": str(ref).split(":")[0] if ":" in str(ref) else "source_material",
                        "location": str(ref),
                        "quote": str(sl.get("claim") or sl.get("title") or "")[:180],
                    }
                )

    # Aggregate honest uncertainty items
    uncertainty: list[dict[str, Any]] = []
    for u in (spec.get("uncertainty") or manifest.get("spec_uncertainty") or []):
        if isinstance(u, dict):
            uncertainty.append(u)
        elif isinstance(u, str) and u.strip():
            uncertainty.append({"target": "deck", "reason": "reported_uncertainty", "details": u.strip()})

    for cr in manifest.get("change_records") or []:
        if cr.get("category") == "figure_missing":
            uncertainty.append(
                {
                    "target": f"slide_{cr.get('slide_number', 0)}_figure",
                    "reason": "missing_or_unreadable_source_figure",
                    "details": str(cr.get("action") or ""),
                    "mitigation": "Rendered explicit missing-figure notice instead of fabricating graphics.",
                }
            )
    for ow in manifest.get("overflow_warnings") or []:
        uncertainty.append(
            {
                "target": f"slide_{ow.get('slide_number', 0)}_{ow.get('slot', 'body')}",
                "reason": "text_or_table_density_near_floor",
                "details": f"Reached {ow.get('chosen_font_pt')}pt floor: {ow.get('advice')}",
                "mitigation": "Preserved readable font floor instead of shrinking to illegible size.",
            }
        )

    render_status = render_rep.get("render_status")
    if render_status and render_status != "completed":
        uncertainty.append(
            {
                "target": "export_rendering",
                "reason": str(render_status),
                "details": "; ".join(render_rep.get("errors") or []) or f"Render step status: {render_status}",
                "mitigation": "Editable PPTX and XML layout verification delivered honestly without fabricating PDF/PNG outputs.",
            }
        )
    elif not pdf_exists or len(verified_pngs) == 0:
        uncertainty.append(
            {
                "target": "export_rendering",
                "reason": "pdf_or_png_not_verified",
                "details": "Real PDF/PNG render artifacts were not present on disk when assembling result.json.",
                "mitigation": "Editable PPTX delivered honestly; run render_deck.py with LibreOffice to verify export.",
            }
        )
    for sub in render_rep.get("font_substitutions") or []:
        uncertainty.append(
            {
                "target": f"font_{sub.get('declared_font')}",
                "reason": "pdf_export_font_substitution",
                "details": f"Font '{sub.get('declared_font')}' not present in exported PDF font table ({sub.get('pdf_fonts_present', [])[:5]}).",
                "mitigation": "Logged actual PDF font table for reproducibility.",
            }
        )

    ev_md = out_dir / "evidence_map.md"
    chg_md = out_dir / "change_log.md"
    ev_md.write_text(build_evidence_map_md(case_id, slide_evidence_map), encoding="utf-8")
    chg_md.write_text(build_change_log_md(case_id, manifest, render_rep), encoding="utf-8")

    has_missing_fig = any(cr.get("category") == "figure_missing" for cr in (manifest.get("change_records") or []))
    audit_summary = audit_rep.get("summary") if isinstance(audit_rep.get("summary"), dict) else {}
    audit_failed = bool(audit_rep and audit_rep.get("passed") is False)
    page_mismatch = bool(render_rep and render_rep.get("render_status") == "completed" and not render_rep.get("page_count_match"))
    if not pptx_exists:
        status = "failed"
    elif render_status != "completed" or not pdf_exists or not preview_coverage_ok or page_mismatch or has_missing_fig or audit_failed:
        status = "partial"
    else:
        status = "completed"

    # Never fabricate master_inheritance_verified=True unless audit_output.py actually verified it
    master_verified: bool | None = (
        bool(audit_summary["master_inheritance_verified"])
        if "master_inheritance_verified" in audit_summary
        else None
    )

    resolved_fonts_list = sorted(set((manifest.get("resolved_fonts") or {}).values()))
    template_file = Path(str(manifest.get("template_path") or "")).name if manifest.get("template_path") else None

    deliverables: dict[str, Any] = {
        "pptx_path": str(pptx_path) if pptx_exists else None,
        "pdf_path": str(pdf_str) if pdf_exists else None,
        "preview_pngs": verified_pngs,
        "evidence_map_md": str(ev_md),
        "change_log_md": str(chg_md),
    }

    template_summary = {
        "template_file": template_file,
        "theme_name": manifest.get("theme_name"),
        "slide_dimensions_in": manifest.get("slide_dimensions_in") or [],
        "total_slides": manifest.get("total_slides") or len(slide_evidence_map),
        "layouts_used": layouts_used,
        "master_inheritance_verified": master_verified,
        "fonts_declared": resolved_fonts_list,
        "pdf_font_substitutions": [s.get("declared_font") for s in (render_rep.get("font_substitutions") or [])],
    }

    result: dict[str, Any] = {
        "case_id": case_id,
        "status": status,
        "deliverables": deliverables,
        "template_adaptation_summary": template_summary,
        "slide_evidence_map": slide_evidence_map,
        "sources": sources,
        "uncertainty": uncertainty,
        "change_records": manifest.get("change_records") or [],
    }

    # Merge explicit --extra-json fields first
    for ek, ev in extra_json.items():
        result[ek] = ev

    # Semantic contract aliases for common Harbor output_contract field names
    alias_values: dict[str, Any] = {
        "editable_source": {
            "path": deliverables["pptx_path"],
            "exists": pptx_exists,
            "template_used": template_file,
            "slide_count": template_summary["total_slides"],
            "master_preserved": master_verified,
        },
        "export_artifact": {
            "pdf_path": deliverables["pdf_path"],
            "pdf_exists": pdf_exists,
            "pdf_pages": render_rep.get("pdf_page_count", 0),
            "preview_pngs": verified_pngs,
            "render_status": render_status or "not_run",
        },
        "content_map": slide_evidence_map,
        "slide_plan": slide_evidence_map,
        "slide_map": slide_evidence_map,
        "slides": slide_evidence_map,
        "speaker_notes": speaker_notes_list,
        "compliance_checks": audit_summary if audit_summary else template_summary,
        "exceptions": uncertainty,
        "pptx": deliverables["pptx_path"],
        "pptx_path": deliverables["pptx_path"],
        "pptx_file": deliverables["pptx_path"],
        "deck_path": deliverables["pptx_path"],
        "output_pptx": deliverables["pptx_path"],
        "presentation": deliverables["pptx_path"],
        "presentation_pptx": deliverables["pptx_path"],
        "pdf": deliverables["pdf_path"],
        "pdf_path": deliverables["pdf_path"],
        "pdf_file": deliverables["pdf_path"],
        "rendered_pdf": deliverables["pdf_path"],
        "output_pdf": deliverables["pdf_path"],
        "presentation_pdf": deliverables["pdf_path"],
        "preview_pngs": verified_pngs,
        "preview_images": verified_pngs,
        "slide_previews": verified_pngs,
        "previews": verified_pngs,
        "evidence_map": str(ev_md),
        "evidence_map_md": str(ev_md),
        "evidence": sources,
        "notes": speaker_notes_list,
        "change_log": str(chg_md),
        "change_log_md": str(chg_md),
        "render_report": render_rep if render_rep else {"render_status": render_status or "not_run"},
        "audit_report": audit_rep if audit_rep else {},
        "summary": template_summary,
        "deck_summary": template_summary,
        "template_summary": template_summary,
    }

    # Apply --contract-map overrides (value can reference an existing result/alias key or be a literal)
    for ck, target_spec in contract_map.items():
        if isinstance(target_spec, str) and target_spec in result:
            result[ck] = result[target_spec]
        elif isinstance(target_spec, str) and target_spec in alias_values:
            result[ck] = alias_values[target_spec]
        else:
            result[ck] = target_spec

    # Populate known contract keys; NEVER silently stub unrecognized keys with []
    contract_keys = parse_contract_keys(case_data, brief)
    unmapped_keys: list[str] = []
    for k in contract_keys:
        if k in result:
            continue
        kl = k.lower()
        if kl in alias_values:
            result[k] = alias_values[kl]
        else:
            unmapped_keys.append(k)

    # Inline contract & hygiene self-verification (eliminates redundant second audit_output pass in Step 5)
    contract_issues: list[str] = []
    expected_cid = case_data.get("case_id") or case_data.get("id")
    if expected_cid and result.get("case_id") != expected_cid:
        contract_issues.append(f"case_id '{result.get('case_id')}' != '{expected_cid}'")
    if unmapped_keys:
        contract_issues.append(f"unmapped_contract_keys={unmapped_keys}")
    allow_empty_list = {
        "uncertainty", "exceptions", "change_records", "errors", "warnings",
        "pdf_font_substitutions", "preview_pngs", "preview_images", "slide_previews", "previews",
    }
    allow_null_env = {"pdf", "pdf_path", "pdf_file", "rendered_pdf", "output_pdf", "presentation_pdf"}
    empty_fields = [
        k for k in contract_keys
        if k in result and (
            (result[k] is None and k.lower() not in allow_null_env)
            or (isinstance(result[k], str) and not result[k].strip())
            or (isinstance(result[k], (list, dict)) and len(result[k]) == 0 and k.lower() not in allow_empty_list)
        )
    ]
    if empty_fields:
        contract_issues.append(f"empty_contract_fields={empty_fields}")
    for dk in ("pptx_path", "pdf_path"):
        pv = deliverables.get(dk)
        if isinstance(pv, str) and pv.strip() and not Path(pv).is_file():
            contract_issues.append(f"missing_deliverable={dk}:{pv}")

    def _scan_tokens(obj: Any, pkey: str = "") -> None:
        if isinstance(obj, dict):
            for kk, vv in obj.items():
                if kk == "category":
                    continue
                _scan_tokens(vv, f"{pkey}.{kk}" if pkey else kk)
        elif isinstance(obj, list):
            for ii, vv in enumerate(obj):
                _scan_tokens(vv, f"{pkey}[{ii}]")
        elif isinstance(obj, str):
            m = FORBIDDEN_TOKEN_RE.search(obj)
            if m:
                contract_issues.append(f"token_leak@{pkey}:'{m.group(0)}'")

    _scan_tokens(result)
    contract_ok = len(contract_issues) == 0
    delivery_issues = list(contract_issues)
    if pptx_exists and not preview_coverage_ok:
        delivery_issues.append("preview_page_coverage_mismatch")
    if delivery_issues:
        result["delivery_validation_issues"] = delivery_issues
        if status == "completed":
            status = "partial"
    result["status"] = status
    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        f"[emit_result] case_id={case_id} status={status} slides={len(slide_evidence_map)} "
        f"master_verified={master_verified} contract_ok={contract_ok} "
        f"sources={len(sources)} uncertainty={len(uncertainty)} -> {result_path}"
    )
    if unmapped_keys:
        print(
            f"  [WARN] Unmapped output_contract keys (supply via --extra-json or --contract-map): {unmapped_keys}"
        )
    for iss in contract_issues:
        if not iss.startswith("unmapped_contract_keys="):
            print(f"  [WARN] Contract self-check: {iss}")


if __name__ == "__main__":
    main()
