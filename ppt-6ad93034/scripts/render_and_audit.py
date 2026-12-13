#!/usr/bin/env python3
"""Step 4: Advisory OOXML geometry/content/evidence audit + real PDF/PNG rendering.
Non-blocking by design: exits 0 on advisory warnings so the calling Agent can fix
specific slides without wasting its step budget in retry loops.
"""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from pptx import Presentation
from pptx.enum.shapes import PP_PLACEHOLDER

from common import (
    atomic_write_json,
    atomic_write_text,
    compact_text,
    emu_to_in,
    ensure_dir,
    estimate_text_height_pt,
    find_executable,
    has_placeholder_tokens,
    has_python_pkg,
    probe_environment,
    read_json,
)

CHROME_PLACEHOLDER_TYPES = {
    PP_PLACEHOLDER.DATE,
    PP_PLACEHOLDER.FOOTER,
    PP_PLACEHOLDER.SLIDE_NUMBER,
    PP_PLACEHOLDER.HEADER,
}


def bbox_intersection_area(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ax1, ay1, aw, ah = a
    bx1, by1, bw, bh = b
    ax2, ay2 = ax1 + aw, ay1 + ah
    bx2, by2 = bx1 + bw, by1 + bh
    ix = max(0.0, min(ax2, bx2) - max(ax1, bx1))
    iy = max(0.0, min(ay2, by2) - max(ay1, by1))
    return ix * iy


def export_pdf_via_libreoffice(pptx_path: Path, pdf_out: Path) -> tuple[bool, str]:
    soffice = find_executable(["soffice", "libreoffice"])
    if not soffice:
        return False, "soffice/libreoffice not found in PATH"
    ensure_dir(pdf_out.parent)
    with tempfile.TemporaryDirectory(prefix="lo_export_") as tmpdir:
        tmp_path = Path(tmpdir)
        profile_dir = tmp_path / "profile"
        out_dir = tmp_path / "out"
        ensure_dir(profile_dir)
        ensure_dir(out_dir)
        profile_uri = profile_dir.resolve().as_uri()
        cmd = [
            soffice,
            f"-env:UserInstallation={profile_uri}",
            "--headless",
            "--norestore",
            "--convert-to",
            "pdf",
            "--outdir",
            str(out_dir),
            str(pptx_path.resolve()),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=False)
            produced = out_dir / f"{pptx_path.stem}.pdf"
            if proc.returncode == 0 and produced.exists() and produced.stat().st_size > 0:
                shutil.copy2(produced, pdf_out)
                return True, "libreoffice"
            return False, f"soffice exit={proc.returncode}: {(proc.stderr or proc.stdout).strip()[:240]}"
        except Exception as exc:
            return False, f"soffice exception: {exc}"


def export_pdf_via_powerpoint_com(pptx_path: Path, pdf_out: Path) -> tuple[bool, str]:
    """Windows-only local verification fallback using installed Microsoft PowerPoint COM."""
    if platform.system() != "Windows":
        return False, "not Windows"
    ensure_dir(pdf_out.parent)
    src = str(pptx_path.resolve()).replace("'", "''")
    dst = str(pdf_out.resolve()).replace("'", "''")
    ps_script = (
        "$ErrorActionPreference = 'Stop'; "
        "$pp = New-Object -ComObject PowerPoint.Application; "
        "try { "
        f"  $pres = $pp.Presentations.Open('{src}', $true, $false, $false); "
        f"  $pres.SaveAs('{dst}', 32); "
        "  $pres.Close(); "
        "} finally { "
        "  $pp.Quit(); "
        "}"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if proc.returncode == 0 and pdf_out.exists() and pdf_out.stat().st_size > 0:
            return True, "powerpoint_com"
        return False, f"powerpoint_com failed: {(proc.stderr or proc.stdout).strip()[:240]}"
    except Exception as exc:
        return False, f"powerpoint_com exception: {exc}"


def render_pdf_to_pngs(pdf_path: Path, previews_dir: Path, dpi: int = 150) -> tuple[list[str], int, str]:
    ensure_dir(previews_dir)
    for old in previews_dir.glob("slide-*.png"):
        old.unlink(missing_ok=True)

    pdftoppm = find_executable(["pdftoppm"])
    if pdftoppm:
        prefix = previews_dir / "raw_slide"
        try:
            proc = subprocess.run(
                [pdftoppm, "-png", "-r", str(dpi), str(pdf_path), str(prefix)],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            if proc.returncode == 0:
                raw_files = sorted(previews_dir.glob("raw_slide-*.png"))
                renamed: list[str] = []
                for idx, rf in enumerate(raw_files, start=1):
                    target = previews_dir / f"slide-{idx:02d}.png"
                    rf.replace(target)
                    renamed.append(target.as_posix())
                if renamed:
                    return renamed, len(renamed), "pdftoppm"
        except Exception:
            pass

    if has_python_pkg("pymupdf") or has_python_pkg("fitz"):
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz

        doc = fitz.open(str(pdf_path))
        zoom = dpi / 72.0
        mat = fitz.Matrix(zoom, zoom)
        out_paths: list[str] = []
        for idx in range(len(doc)):
            pix = doc[idx].get_pixmap(matrix=mat, alpha=False)
            target = previews_dir / f"slide-{idx + 1:02d}.png"
            pix.save(str(target))
            out_paths.append(target.as_posix())
        page_count = len(doc)
        doc.close()
        return out_paths, page_count, "pymupdf"

    return [], 0, "unavailable"


def inspect_png_blankness(png_paths: list[str]) -> list[dict[str, Any]]:
    alerts: list[dict[str, Any]] = []
    if not has_python_pkg("PIL"):
        return alerts
    from PIL import Image, ImageStat

    for idx, pstr in enumerate(png_paths, start=1):
        try:
            with Image.open(pstr).convert("L") as im:
                stat = ImageStat.Stat(im)
                stddev = stat.stddev[0] if stat.stddev else 0.0
                if stddev < 2.0:
                    alerts.append(
                        {
                            "slide_number": idx,
                            "type": "nearly_blank_render",
                            "severity": "warning",
                            "message": f"Rendered PNG {Path(pstr).name} has very low contrast (stddev={stddev:.2f}); check for invisible text or failed export.",
                        }
                    )
        except Exception as exc:
            alerts.append(
                {
                    "slide_number": idx,
                    "type": "corrupt_preview_png",
                    "severity": "warning",
                    "message": f"Failed to inspect {pstr}: {exc}",
                }
            )
    return alerts


def run_ooxml_audit(
    pptx_path: Path,
    profile: dict[str, Any],
    spec: dict[str, Any],
    diff_log: dict[str, Any],
) -> dict[str, Any]:
    prs = Presentation(str(pptx_path))
    slide_w = emu_to_in(prs.slide_width)
    slide_h = emu_to_in(prs.slide_height)
    actual_slides = len(prs.slides)

    issues: list[dict[str, Any]] = []
    used_fonts: set[str] = set()

    # 1. Slide count check
    target_slides = (profile.get("constraints") or {}).get("target_slide_count") or spec.get("target_slide_count")
    slide_count_match: bool | None = None
    if isinstance(target_slides, int):
        slide_count_match = actual_slides == target_slides
        if not slide_count_match:
            issues.append(
                {
                    "slide_number": 0,
                    "type": "slide_count_mismatch",
                    "severity": "warning",
                    "message": f"Expected {target_slides} slides per workorder/spec, but output PPTX has {actual_slides} slides.",
                    "suggestion": "Adjust deck_spec.json slides array to match requested slide count or document constraint exception.",
                }
            )

    # 2. Template dimensions & inheritance check
    tmpl_info = profile.get("template_info") or {}
    dims_match = True
    if tmpl_info.get("slide_width_in") and tmpl_info.get("slide_height_in"):
        if (
            abs(slide_w - float(tmpl_info["slide_width_in"])) > 0.05
            or abs(slide_h - float(tmpl_info["slide_height_in"])) > 0.05
        ):
            dims_match = False
            issues.append(
                {
                    "slide_number": 0,
                    "type": "template_dimension_mismatch",
                    "severity": "warning",
                    "message": f"Output dimensions ({slide_w}x{slide_h}in) differ from template ({tmpl_info['slide_width_in']}x{tmpl_info['slide_height_in']}in).",
                    "suggestion": "Ensure target-template.pptx is opened directly rather than creating a blank deck.",
                }
            )

    # 3. Per-slide geometry, text overflow, placeholder, token, and image integrity audit
    counters = {
        "out_of_bounds": 0,
        "overlaps": 0,
        "estimated_overflows": 0,
        "tiny_fonts": 0,
        "empty_placeholders": 0,
        "unresolved_tokens": 0,
        "image_distortions": 0,
        "missing_speaker_notes": 0,
        "missing_evidence_refs": 0,
    }

    spec_active_slides = [s for s in (spec.get("slides") or []) if str(s.get("action") or "").lower() != "delete"]

    for s_idx, slide in enumerate(prs.slides, start=1):
        content_boxes: list[tuple[str, tuple[float, float, float, float]]] = []

        for sh in slide.shapes:
            left = emu_to_in(sh.left)
            top = emu_to_in(sh.top)
            w = emu_to_in(sh.width)
            h = emu_to_in(sh.height)
            if sh.has_table:
                row_sum_h = sum(emu_to_in(r.height) for r in sh.table.rows)
                if row_sum_h > h:
                    h = round(row_sum_h, 3)

            is_chrome = False
            if sh.is_placeholder:
                try:
                    if sh.placeholder_format.type in CHROME_PLACEHOLDER_TYPES:
                        is_chrome = True
                except Exception:
                    pass

            # Out of bounds check (allow small 0.08in bleed tolerance; skip full-bleed background shapes)
            is_bg = w >= slide_w * 0.96 and h >= slide_h * 0.96
            if not is_bg and (left < -0.08 or top < -0.08 or left + w > slide_w + 0.08 or top + h > slide_h + 0.08):
                counters["out_of_bounds"] += 1
                issues.append(
                    {
                        "slide_number": s_idx,
                        "type": "out_of_bounds",
                        "severity": "warning",
                        "shape": sh.name,
                        "message": f"Shape '{sh.name}' box [{left}, {top}, {w}, {h}] extends beyond slide ({slide_w}x{slide_h}in).",
                        "suggestion": "Reduce width/height or shift shape inside safe slide margins.",
                    }
                )

            if not is_bg and not is_chrome and sh.has_text_frame and sh.text_frame.text.strip():
                if w <= 0.15 or h <= 0.15:
                    counters["out_of_bounds"] += 1
                    issues.append(
                        {
                            "slide_number": s_idx,
                            "type": "collapsed_shape_geometry",
                            "severity": "warning",
                            "shape": sh.name,
                            "message": f"Non-empty text shape '{sh.name}' has collapsed geometry ({w}x{h}in).",
                            "suggestion": "Write explicit left/top/width/height coordinates when resizing placeholders.",
                        }
                    )

            if not is_bg and not is_chrome and w > 0.15 and h > 0.15:
                if sh.has_text_frame or sh.has_table or sh.shape_type == 13:
                    # Only track non-empty text shapes or pictures/tables for overlap
                    if sh.has_table or sh.shape_type == 13 or (sh.has_text_frame and sh.text_frame.text.strip()):
                        content_boxes.append((sh.name, (left, top, w, h)))

            # Empty leftover placeholder check
            if sh.is_placeholder and not is_chrome:
                empty_txt = sh.has_text_frame and not sh.text_frame.text.strip()
                if empty_txt and not sh.has_table and sh.shape_type != 13:
                    counters["empty_placeholders"] += 1
                    issues.append(
                        {
                            "slide_number": s_idx,
                            "type": "empty_placeholder",
                            "severity": "warning",
                            "shape": sh.name,
                            "message": f"Leftover empty placeholder '{sh.name}' on slide {s_idx}.",
                            "suggestion": "Populate or prune unused placeholder to avoid empty prompt boxes.",
                        }
                    )

            # Text frame checks: tokens, font size, overflow estimation
            if sh.has_text_frame:
                full_txt = sh.text_frame.text.strip()
                if full_txt:
                    bad_toks = has_placeholder_tokens(full_txt)
                    if bad_toks:
                        counters["unresolved_tokens"] += 1
                        issues.append(
                            {
                                "slide_number": s_idx,
                                "type": "unresolved_placeholder_token",
                                "severity": "warning",
                                "shape": sh.name,
                                "message": f"Found unresolved token(s) {bad_toks} in '{sh.name}'.",
                                "suggestion": "Replace with grounded evidence or document missing data honestly in exceptions.",
                            }
                        )

                    para_specs: list[tuple[str, float, float]] = []
                    min_seen_pt: float | None = None
                    default_pt = 24.0 if sh == slide.shapes.title else 15.0

                    for para in sh.text_frame.paragraphs:
                        pt_sizes: list[float] = []
                        if para.font and para.font.name:
                            used_fonts.add(para.font.name)
                        if para.font and para.font.size:
                            pt_sizes.append(para.font.size.pt)
                        for run in para.runs:
                            if run.font and run.font.name:
                                used_fonts.add(run.font.name)
                            if run.font and run.font.size:
                                pt_sizes.append(run.font.size.pt)
                        eff_pt = min(pt_sizes) if pt_sizes else default_pt
                        if min_seen_pt is None or eff_pt < min_seen_pt:
                            min_seen_pt = eff_pt
                        sp_after = para.space_after.pt if para.space_after else 4.0
                        para_specs.append((para.text, eff_pt, sp_after))

                    if not is_chrome and min_seen_pt is not None and min_seen_pt < 9.5:
                        counters["tiny_fonts"] += 1
                        issues.append(
                            {
                                "slide_number": s_idx,
                                "type": "tiny_font",
                                "severity": "info",
                                "shape": sh.name,
                                "message": f"Text in '{sh.name}' uses small font ({min_seen_pt:.1f}pt).",
                                "suggestion": "Keep body >= 12pt and captions >= 10pt for legibility.",
                            }
                        )

                    if not is_chrome and h > 0.25 and w > 0.5:
                        est_h_pt, est_lines = estimate_text_height_pt(para_specs, w)
                        avail_h_pt = h * 72.0
                        if est_h_pt > avail_h_pt * 1.15:
                            counters["estimated_overflows"] += 1
                            issues.append(
                                {
                                    "slide_number": s_idx,
                                    "type": "estimated_text_overflow",
                                    "severity": "warning",
                                    "shape": sh.name,
                                    "message": f"Text in '{sh.name}' (~{est_h_pt:.0f}pt across {est_lines} lines) likely exceeds box height ({avail_h_pt:.0f}pt).",
                                    "suggestion": "Condense bullets or split content across slides to prevent clipping in PDF export.",
                                }
                            )

            # Image aspect-ratio integrity check
            if sh.shape_type == 13 and w > 0 and h > 0:
                try:
                    px_w, px_h = sh.image.size
                    if px_w > 0 and px_h > 0:
                        intrinsic_ar = px_w / px_h
                        rendered_ar = w / h
                        rel_err = abs(rendered_ar - intrinsic_ar) / intrinsic_ar
                        if rel_err > 0.06:
                            counters["image_distortions"] += 1
                            issues.append(
                                {
                                    "slide_number": s_idx,
                                    "type": "image_aspect_distortion",
                                    "severity": "warning",
                                    "shape": sh.name,
                                    "message": f"Image '{sh.name}' aspect ratio distorted by {rel_err * 100:.1f}% (intrinsic {intrinsic_ar:.2f} vs rendered {rendered_ar:.2f}).",
                                    "suggestion": "Re-insert via build_or_edit_deck.py to enforce locked aspect-ratio scaling.",
                                }
                            )
                except Exception:
                    pass

        # Pairwise shape overlap check
        for i in range(len(content_boxes)):
            n1, b1 = content_boxes[i]
            area1 = b1[2] * b1[3]
            for j in range(i + 1, len(content_boxes)):
                n2, b2 = content_boxes[j]
                area2 = b2[2] * b2[3]
                inter = bbox_intersection_area(b1, b2)
                min_area = min(area1, area2)
                if min_area > 0 and (inter / min_area) > 0.12 and inter > 0.08:
                    counters["overlaps"] += 1
                    issues.append(
                        {
                            "slide_number": s_idx,
                            "type": "shape_overlap",
                            "severity": "warning",
                            "message": f"Shapes '{n1}' and '{n2}' overlap by {inter:.2f} sq.in ({(inter / min_area) * 100:.0f}% of smaller box).",
                            "suggestion": "Use a two-column layout or adjust figure/table box_in coordinates.",
                        }
                    )

        # Speaker notes check
        has_notes = bool(slide.has_notes_slide and slide.notes_slide.notes_text_frame and slide.notes_slide.notes_text_frame.text.strip())
        if not has_notes:
            counters["missing_speaker_notes"] += 1
            issues.append(
                {
                    "slide_number": s_idx,
                    "type": "missing_speaker_notes",
                    "severity": "info",
                    "message": f"Slide {s_idx} has no speaker notes.",
                    "suggestion": "Add concise spoken talking points and timing transition cues.",
                }
            )

        # Evidence ref check against deck_spec
        if s_idx <= len(spec_active_slides):
            s_spec = spec_active_slides[s_idx - 1]
            role = str(s_spec.get("narrative_role") or "").lower()
            if role not in ("title", "cover", "section", "divider", "closing", "ending", "qa"):
                if not s_spec.get("evidence_refs"):
                    counters["missing_evidence_refs"] += 1
                    issues.append(
                        {
                            "slide_number": s_idx,
                            "type": "missing_evidence_ref",
                            "severity": "warning",
                            "message": f"Content slide {s_idx} ('{s_spec.get('slide_id')}') has no evidence_refs linking to source paper/material.",
                            "suggestion": "Bind exact section/table/figure source_id values from evidence_index.json.",
                        }
                    )

    # 4. Non-destructive edit check (verify 'keep' slides match starting snapshot)
    non_destructive_ok: bool | None = None
    if diff_log.get("mode") == "edit":
        non_destructive_ok = True
        for entry in diff_log.get("slide_diffs") or []:
            if entry.get("action") == "keep":
                out_num = entry.get("output_slide_number")
                before = entry.get("before") or {}
                if isinstance(out_num, int) and 1 <= out_num <= actual_slides:
                    sl = prs.slides[out_num - 1]
                    cur_texts = " | ".join(
                        sh.text_frame.text.strip() for sh in sl.shapes if sh.has_text_frame and sh.text_frame.text.strip()
                    )
                    if compact_text(cur_texts, 300) != before.get("text_preview"):
                        non_destructive_ok = False
                        issues.append(
                            {
                                "slide_number": out_num,
                                "type": "kept_slide_mutated",
                                "severity": "warning",
                                "message": f"Slide {out_num} marked 'keep' differs from pre-edit baseline.",
                                "suggestion": "Restore from snapshot and re-apply targeted edits.",
                            }
                        )

    # 5. Font availability check via fc-list
    env = probe_environment()
    installed_lower = {f.lower() for f in env.get("installed_fonts_all", [])}
    missing_fonts: list[str] = []
    if installed_lower:
        for fn in sorted(used_fonts):
            if fn and fn.lower() not in installed_lower and not fn.startswith("+"):
                missing_fonts.append(fn)

    return {
        "slide_count": actual_slides,
        "target_slide_count": target_slides,
        "slide_count_match": slide_count_match,
        "slide_width_in": slide_w,
        "slide_height_in": slide_h,
        "template_dimensions_match": dims_match,
        "master_preserved": bool(diff_log.get("master_preserved", True)),
        "non_destructive_edit_ok": non_destructive_ok,
        "counters": counters,
        "used_fonts": sorted(used_fonts),
        "missing_system_fonts": missing_fonts,
        "issues": issues,
    }


def render_audit_summary_md(report: dict[str, Any]) -> str:
    oa = report["ooxml_audit"]
    ex = report["export"]
    lines = [
        "# Presentation Render & Advisory Audit Summary",
        "",
        f"- **Slides**: {oa['slide_count']} (target: {oa['target_slide_count']}, match={oa['slide_count_match']})",
        f"- **Master preserved**: {oa['master_preserved']} | **Template dims match**: {oa['template_dimensions_match']}",
        f"- **PDF exported**: {ex['pdf_exists']} (`{ex['renderer_backend']}`, pages={ex['pdf_pages']})",
        f"- **PNG previews**: {len(ex['preview_pngs'])} (`{ex['png_backend']}`)",
        f"- **Counters**: `{oa['counters']}`",
        "",
        "## Advisory Issues & Fix Suggestions",
    ]
    all_issues = list(oa["issues"]) + list(ex.get("render_alerts") or [])
    if not all_issues:
        lines.append("- Zero advisory issues detected.")
    else:
        for iss in all_issues[:40]:
            s_lbl = f"Slide {iss.get('slide_number')}" if iss.get("slide_number") else "Deck"
            lines.append(
                f"- [{iss.get('severity', 'info').upper()}] {s_lbl} `{iss.get('type')}`: "
                f"{iss.get('message')} -> {iss.get('suggestion', '')}"
            )
    if oa["missing_system_fonts"]:
        lines.extend(
            [
                "",
                "## Font Substitution Risk",
                f"- Fonts used but absent from fc-list: {', '.join(oa['missing_system_fonts'])}",
            ]
        )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Advisory OOXML audit and real PDF/PNG preview rendering.")
    parser.add_argument("--pptx", default="/app/output/presentation.pptx", help="Path to generated/edited PPTX.")
    parser.add_argument("--pdf-out", default="/app/output/presentation.pdf", help="Path to exported PDF.")
    parser.add_argument("--previews-dir", default="/app/output/previews", help="Directory for slide-XX.png previews.")
    parser.add_argument("--profile", default="/app/work/case_profile.json", help="Path to case_profile.json.")
    parser.add_argument("--spec", default="/app/work/deck_spec.json", help="Path to deck_spec.json.")
    parser.add_argument("--diff-log", default="/app/work/diff_log.json", help="Path to diff_log.json.")
    parser.add_argument("--out", default="/app/work/audit_report.json", help="Output audit report JSON path.")
    parser.add_argument("--dpi", type=int, default=150, help="PNG render DPI.")
    parser.add_argument("--skip-render", action="store_true", help="Skip PDF/PNG rendering and run OOXML audit only.")
    parser.add_argument(
        "--allow-powerpoint-com",
        action="store_true",
        help="Allow Windows Microsoft PowerPoint COM fallback when LibreOffice is absent.",
    )
    args = parser.parse_args()

    pptx_path = Path(args.pptx)
    if not pptx_path.exists():
        print(f"[render_and_audit] ERROR: PPTX not found: {pptx_path}", file=sys.stderr)
        return 2

    profile = read_json(Path(args.profile)) if Path(args.profile).exists() else {}
    spec = read_json(Path(args.spec)) if Path(args.spec).exists() else {}
    diff_log = read_json(Path(args.diff_log)) if Path(args.diff_log).exists() else {}

    try:
        ooxml_audit = run_ooxml_audit(pptx_path, profile, spec, diff_log)
    except Exception as exc:
        print(f"[render_and_audit] ERROR: Failed to parse PPTX: {exc}", file=sys.stderr)
        return 2

    pdf_out = Path(args.pdf_out)
    previews_dir = Path(args.previews_dir)
    export_info: dict[str, Any] = {
        "pdf_path": None,
        "pdf_exists": False,
        "pdf_pages": 0,
        "preview_pngs": [],
        "renderer_backend": "skipped" if args.skip_render else "unavailable",
        "png_backend": "skipped" if args.skip_render else "unavailable",
        "render_error": None,
        "render_alerts": [],
    }

    if not args.skip_render:
        ok, backend_or_err = export_pdf_via_libreoffice(pptx_path, pdf_out)
        if not ok and args.allow_powerpoint_com:
            ok_win, win_info = export_pdf_via_powerpoint_com(pptx_path, pdf_out)
            if ok_win:
                ok, backend_or_err = True, win_info
            else:
                backend_or_err = f"{backend_or_err}; {win_info}"

        if ok:
            export_info["pdf_path"] = pdf_out.as_posix()
            export_info["pdf_exists"] = True
            export_info["renderer_backend"] = backend_or_err
            pngs, page_count, png_backend = render_pdf_to_pngs(pdf_out, previews_dir, dpi=args.dpi)
            export_info["preview_pngs"] = pngs
            export_info["pdf_pages"] = page_count
            export_info["png_backend"] = png_backend
            export_info["render_alerts"] = inspect_png_blankness(pngs)
            if page_count and page_count != ooxml_audit["slide_count"]:
                export_info["render_alerts"].append(
                    {
                        "slide_number": 0,
                        "type": "pdf_page_count_mismatch",
                        "severity": "warning",
                        "message": f"Exported PDF has {page_count} pages while PPTX has {ooxml_audit['slide_count']} slides.",
                    }
                )
        else:
            export_info["render_error"] = backend_or_err

    warning_count = sum(1 for i in ooxml_audit["issues"] if i.get("severity") in ("warning", "error"))
    report = {
        "pptx_path": pptx_path.as_posix(),
        "ooxml_audit": ooxml_audit,
        "export": export_info,
        "advisory_summary": {
            "total_issues": len(ooxml_audit["issues"]) + len(export_info["render_alerts"]),
            "warning_count": warning_count,
            "export_ready": bool(export_info["pdf_exists"] and len(export_info["preview_pngs"]) == ooxml_audit["slide_count"]),
        },
    }

    out_path = Path(args.out)
    atomic_write_json(out_path, report)
    atomic_write_text(out_path.parent / "audit_summary.md", render_audit_summary_md(report))

    print(
        f"[render_and_audit] slides={ooxml_audit['slide_count']} warnings={warning_count} "
        f"pdf={export_info['pdf_exists']}({export_info['renderer_backend']}) "
        f"pngs={len(export_info['preview_pngs'])} out={out_path.as_posix()}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
