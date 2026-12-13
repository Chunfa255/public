#!/usr/bin/env python3
"""Step 5: Assemble the final contract-compliant /app/output/result.json and
human-reviewable companion files (evidence_map.md, change_log.md, speaker_notes.md).
Verifies every declared output artifact actually exists on disk.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from common import atomic_write_json, atomic_write_text, ensure_dir, read_json

DEFAULT_ROOT_FIELDS = [
    "case_id",
    "status",
    "editable_source",
    "export_artifact",
    "content_map",
    "compliance_checks",
    "exceptions",
]


def build_evidence_map_md(case_id: str, content_map: list[dict[str, Any]]) -> str:
    lines = [
        f"# Slide-Level Evidence Map (`{case_id}`)",
        "",
        "| Slide | Role | Title & Claim | Figures / Tables | Verified Source Anchors |",
        "| :---: | :--- | :--- | :--- | :--- |",
    ]
    for item in content_map:
        figs = ", ".join(item.get("figure_refs") or []) or "-"
        tbls = ", ".join(item.get("table_refs") or []) or "-"
        vis = f"Fig: {figs}; Tbl: {tbls}"
        ev_parts: list[str] = []
        for ref in item.get("evidence_refs") or []:
            sid = ref.get("source_id", "unknown")
            loc = ref.get("location") or ""
            q = ref.get("exact_quote_or_value") or ""
            piece = f"`{sid}`" + (f" ({loc})" if loc else "") + (f": {q}" if q else "")
            ev_parts.append(piece.replace("|", "/"))
        ev_str = "<br>".join(ev_parts) if ev_parts else "*(none — structural/cover slide)*"
        title_claim = f"**{item.get('title') or ''}**<br>{item.get('claim') or ''}".replace("|", "/")
        lines.append(
            f"| {item.get('slide_number')} (`{item.get('slide_id')}`) | {item.get('narrative_role') or '-'} | "
            f"{title_claim} | {vis.replace('|', '/')} | {ev_str} |"
        )
    return "\n".join(lines) + "\n"


def build_change_log_md(diff_log: dict[str, Any]) -> str:
    lines = [
        f"# Deck Change & Version Log (`{diff_log.get('case_id', 'UNKNOWN')}`)",
        "",
        f"- **Mode**: `{diff_log.get('mode')}`",
        f"- **Timestamp**: `{diff_log.get('timestamp')}`",
        f"- **Summary**: {diff_log.get('change_summary') or 'N/A'}",
        f"- **Template used**: `{diff_log.get('template_used')}`",
        f"- **Starting deck used**: `{diff_log.get('starting_deck_used')}`",
        f"- **Pre-edit rollback snapshot**: `{diff_log.get('snapshot_before_edit')}`",
        f"- **Master preserved**: `{diff_log.get('master_preserved')}`",
        f"- **Output PPTX**: `{diff_log.get('output_pptx')}` (sha256: `{diff_log.get('output_sha256')}`)",
        "",
        "## Per-Slide Actions & Diff",
    ]
    for entry in diff_log.get("slide_diffs") or []:
        act = entry.get("action")
        src = entry.get("source_slide_index")
        out_n = entry.get("output_slide_number")
        before_t = (entry.get("before") or {}).get("title") or "-"
        after_t = (entry.get("after") or {}).get("title") or "-"
        lines.append(
            f"- **`{entry.get('slide_id')}` [{act}]** (src={src} -> out={out_n}): "
            f"before=\"{before_t}\" | after=\"{after_t}\" | reason: {entry.get('reason') or '-'}"
        )
    return "\n".join(lines) + "\n"


def build_speaker_notes_md(case_id: str, content_map: list[dict[str, Any]]) -> str:
    total_sec = sum(float(item.get("duration_seconds") or 0) for item in content_map)
    lines = [
        f"# Speaker Notes & Timing Plan (`{case_id}`)",
        "",
        f"- **Total slides**: {len(content_map)}",
        f"- **Allocated speaking time**: {total_sec:.0f} s ({total_sec / 60.0:.1f} min)",
        "",
    ]
    for item in content_map:
        dur = item.get("duration_seconds")
        dur_str = f"{dur}s" if dur is not None else "unallocated"
        lines.extend(
            [
                f"## Slide {item.get('slide_number')}: {item.get('title') or item.get('slide_id')} ({dur_str})",
                f"- **Narrative role**: {item.get('narrative_role') or '-'}",
                f"- **Core claim**: {item.get('claim') or '-'}",
                "",
                item.get("speaker_notes") or "*(No speaker notes provided)*",
                "",
            ]
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Emit final result.json and companion verification Markdown files.")
    parser.add_argument("--profile", default="/app/work/case_profile.json")
    parser.add_argument("--spec", default="/app/work/deck_spec.json")
    parser.add_argument("--evidence", default="/app/work/evidence_index.json")
    parser.add_argument("--diff-log", default="/app/work/diff_log.json")
    parser.add_argument("--audit", default="/app/work/audit_report.json")
    parser.add_argument("--output-dir", default="/app/output")
    parser.add_argument("--out", default=None, help="Output result.json path (default: <output-dir>/result.json).")
    args = parser.parse_args()

    out_dir = ensure_dir(Path(args.output_dir))
    result_path = Path(args.out) if args.out else out_dir / "result.json"

    profile = read_json(Path(args.profile)) if Path(args.profile).exists() else {}
    spec = read_json(Path(args.spec)) if Path(args.spec).exists() else {}
    evidence = read_json(Path(args.evidence)) if Path(args.evidence).exists() else {}
    diff_log = read_json(Path(args.diff_log)) if Path(args.diff_log).exists() else {}
    audit = read_json(Path(args.audit)) if Path(args.audit).exists() else {}

    case_id = str(spec.get("case_id") or profile.get("case_id") or diff_log.get("case_id") or "UNKNOWN_CASE")

    pptx_path = Path(diff_log.get("output_pptx") or (out_dir / "presentation.pptx"))
    pptx_exists = pptx_path.exists() and pptx_path.stat().st_size > 0

    ex_audit = audit.get("export") or {}
    pdf_path_str = ex_audit.get("pdf_path")
    pdf_exists = bool(pdf_path_str and Path(pdf_path_str).exists() and Path(pdf_path_str).stat().st_size > 0)
    verified_pngs = [p for p in (ex_audit.get("preview_pngs") or []) if Path(p).exists()]

    # Build slide-by-slide content_map
    content_map: list[dict[str, Any]] = []
    active_specs = [s for s in (spec.get("slides") or []) if str(s.get("action") or "").lower() != "delete"]
    diff_by_id = {d.get("slide_id"): d for d in (diff_log.get("slide_diffs") or [])}

    for idx, sl in enumerate(active_specs, start=1):
        sid = str(sl.get("slide_id") or f"S{idx:02d}")
        d_rec = diff_by_id.get(sid) or {}
        fig_refs: list[str] = []
        if isinstance(sl.get("figure"), dict):
            fref = sl["figure"].get("source_ref") or sl["figure"].get("path") or ""
            if fref:
                fig_refs.append(str(fref))
        tbl_refs: list[str] = []
        if isinstance(sl.get("table"), dict):
            tref = sl["table"].get("source_ref") or sl["table"].get("caption") or "native_table"
            tbl_refs.append(str(tref))

        content_map.append(
            {
                "slide_number": d_rec.get("output_slide_number") or idx,
                "slide_id": sid,
                "action": sl.get("action") or "create",
                "source_slide_index": sl.get("source_slide_index"),
                "narrative_role": sl.get("narrative_role") or "",
                "title": sl.get("title") or (d_rec.get("after") or {}).get("title") or "",
                "claim": sl.get("claim") or "",
                "duration_seconds": sl.get("duration_seconds"),
                "figure_refs": fig_refs,
                "table_refs": tbl_refs,
                "speaker_notes_present": bool(sl.get("speaker_notes") or (d_rec.get("after") or {}).get("speaker_notes_preview")),
                "speaker_notes": sl.get("speaker_notes") or (d_rec.get("after") or {}).get("speaker_notes_preview") or "",
                "evidence_refs": sl.get("evidence_refs") or [],
                "edit_reason": sl.get("edit_reason") or d_rec.get("reason") or "",
                "uncertainties": sl.get("uncertainties") or [],
            }
        )

    # Write companion verification Markdown artifacts
    ev_md_path = out_dir / "evidence_map.md"
    chg_md_path = out_dir / "change_log.md"
    notes_md_path = out_dir / "speaker_notes.md"
    atomic_write_text(ev_md_path, build_evidence_map_md(case_id, content_map))
    atomic_write_text(chg_md_path, build_change_log_md(diff_log))
    atomic_write_text(notes_md_path, build_speaker_notes_md(case_id, content_map))

    # Aggregate honest exceptions across pipeline stages
    exceptions: list[dict[str, Any]] = []
    for ex in diff_log.get("build_exceptions") or []:
        if isinstance(ex, dict):
            exceptions.append(ex)
    for w in profile.get("warnings") or []:
        exceptions.append({"category": "input_inspection", "severity": "warning", "slide_id": "DECK", "message": str(w)})
    for fw in profile.get("font_warnings") or []:
        exceptions.append({"category": "font_substitution_risk", "severity": "info", "slide_id": "DECK", "message": str(fw)})
    for w in evidence.get("warnings") or []:
        exceptions.append({"category": "asset_extraction", "severity": "warning", "slide_id": "DECK", "message": str(w)})
    if not pdf_exists:
        exceptions.append(
            {
                "category": "export_unavailable",
                "severity": "warning",
                "slide_id": "DECK",
                "message": f"Real PDF export was not generated: {ex_audit.get('render_error') or 'renderer not run'}",
                "mitigation": "Editable PPTX and OOXML geometry audit are still delivered; run LibreOffice headless to render PDF.",
            }
        )
    ooxml = audit.get("ooxml_audit") or {}
    for mf in ooxml.get("missing_system_fonts") or []:
        exceptions.append(
            {
                "category": "font_substitution_risk",
                "severity": "info",
                "slide_id": "DECK",
                "message": f"Used font '{mf}' is not installed in sandbox fc-list; PDF rendering may substitute metrics.",
            }
        )

    # Deduplicate exceptions by (category, slide_id, message)
    dedup_ex: list[dict[str, Any]] = []
    seen_ex: set[tuple[str, str, str]] = set()
    for ex in exceptions:
        key = (str(ex.get("category", "")), str(ex.get("slide_id", "")), str(ex.get("message", "")))
        if key not in seen_ex:
            seen_ex.add(key)
            dedup_ex.append(ex)

    # Compute evidence coverage metric
    content_slides = [
        c for c in content_map if str(c.get("narrative_role") or "").lower() not in ("title", "cover", "section", "divider", "closing", "ending", "qa")
    ]
    cited_slides = [c for c in content_slides if c.get("evidence_refs")]

    # Honest status determination
    if not pptx_exists:
        status = "failed"
    elif not pdf_exists or len(verified_pngs) == 0 or ooxml.get("slide_count_match") is False:
        status = "partial"
    else:
        status = "completed"

    snapshots = [
        p
        for p in (diff_log.get("baseline_snapshot"), diff_log.get("snapshot_before_edit"))
        if p and Path(p).exists()
    ]

    result: dict[str, Any] = {
        "case_id": case_id,
        "status": status,
        "editable_source": {
            "path": pptx_path.as_posix() if pptx_exists else None,
            "exists": pptx_exists,
            "sha256": diff_log.get("output_sha256"),
            "mode": diff_log.get("mode") or spec.get("mode") or profile.get("mode"),
            "template_used": diff_log.get("template_used"),
            "starting_deck_used": diff_log.get("starting_deck_used"),
            "slide_count": ooxml.get("slide_count") or diff_log.get("output_slide_count") or 0,
            "master_preserved": bool(diff_log.get("master_preserved", True)),
            "snapshots": snapshots,
            "companion_files": {
                "evidence_map_md": ev_md_path.as_posix(),
                "change_log_md": chg_md_path.as_posix(),
                "speaker_notes_md": notes_md_path.as_posix(),
            },
        },
        "export_artifact": {
            "pdf_path": pdf_path_str if pdf_exists else None,
            "pdf_exists": pdf_exists,
            "pdf_pages": ex_audit.get("pdf_pages") or 0,
            "preview_pngs": verified_pngs,
            "renderer_backend": ex_audit.get("renderer_backend") or "unavailable",
            "png_backend": ex_audit.get("png_backend") or "unavailable",
        },
        "content_map": content_map,
        "compliance_checks": {
            "slide_count_match": ooxml.get("slide_count_match"),
            "target_slide_count": ooxml.get("target_slide_count"),
            "actual_slide_count": ooxml.get("slide_count"),
            "template_inheritance": bool(diff_log.get("master_preserved", True) and ooxml.get("template_dimensions_match", True)),
            "non_destructive_edit": ooxml.get("non_destructive_edit_ok"),
            "geometry_audit": ooxml.get("counters") or {},
            "font_audit": {
                "used_fonts": ooxml.get("used_fonts") or [],
                "missing_system_fonts": ooxml.get("missing_system_fonts") or [],
            },
            "evidence_coverage": {
                "cited_content_slides": len(cited_slides),
                "total_content_slides": len(content_slides),
            },
            "export_verified": bool(pdf_exists and len(verified_pngs) == (ooxml.get("slide_count") or 0) and len(verified_pngs) > 0),
            "advisory_issues_count": len(ooxml.get("issues") or []),
        },
        "exceptions": dedup_ex,
    }

    # Preserve any extra root fields requested dynamically by /input/case.json
    for key in profile.get("output_contract") or DEFAULT_ROOT_FIELDS:
        if key not in result:
            if key == "sources":
                result[key] = [
                    {"slide_id": c["slide_id"], "evidence_refs": c["evidence_refs"]}
                    for c in content_map
                    if c.get("evidence_refs")
                ]
            elif key == "change_records":
                result[key] = diff_log.get("slide_diffs") or []
            elif key == "uncertainty":
                result[key] = dedup_ex
            else:
                result[key] = None

    atomic_write_json(result_path, result)
    print(
        f"[emit_result] case_id={case_id} status={status} slides={result['editable_source']['slide_count']} "
        f"pdf={pdf_exists} pngs={len(verified_pngs)} exceptions={len(dedup_ex)} out={result_path.as_posix()}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
