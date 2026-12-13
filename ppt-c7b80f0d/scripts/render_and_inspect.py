#!/usr/bin/env python3
"""Export PPTX to PDF/PNG previews and run advisory layout, font, overlap, and clipping checks."""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.enum.shapes import PP_PLACEHOLDER
from pptx.util import Inches

NON_BULLET_PH_TYPES = {
    PP_PLACEHOLDER.TITLE,
    PP_PLACEHOLDER.CENTER_TITLE,
    PP_PLACEHOLDER.DATE,
    PP_PLACEHOLDER.SLIDE_NUMBER,
    PP_PLACEHOLDER.FOOTER,
    PP_PLACEHOLDER.HEADER,
}

EMU_PER_INCH = 914400.0


def find_soffice() -> str | None:
    for cmd in ("soffice", "libreoffice"):
        p = shutil.which(cmd)
        if p:
            return p
    if os.name == "nt":
        for cand in (
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        ):
            if Path(cand).exists():
                return cand
    return None


def export_pdf_libreoffice(pptx_path: Path, out_pdf: Path) -> tuple[bool, str]:
    soffice = find_soffice()
    if not soffice:
        return False, "office_renderer_unavailable: soffice/libreoffice not found in PATH"

    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="lo_prof_") as prof_dir, tempfile.TemporaryDirectory(prefix="lo_out_") as tmp_out:
        profile_uri = Path(prof_dir).resolve().as_uri()
        cmd = [
            soffice,
            f"-env:UserInstallation={profile_uri}",
            "--headless",
            "--norestore",
            "--convert-to", "pdf",
            "--outdir", tmp_out,
            str(pptx_path.resolve()),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
        except Exception as exc:
            return False, f"libreoffice_exception: {exc}"

        produced = Path(tmp_out) / (pptx_path.stem + ".pdf")
        if proc.returncode != 0 or not produced.exists():
            return False, f"libreoffice_failed (rc={proc.returncode}): {(proc.stderr or proc.stdout).strip()[:300]}"
        shutil.copy2(produced, out_pdf)
        return True, f"exported via {soffice}"


def render_pdf_to_pngs(pdf_path: Path, preview_dir: Path, dpi: int = 150) -> tuple[list[str], list[str]]:
    """Render PDF pages to PNGs and audit embedded/substituted PDF fonts."""
    preview_dir.mkdir(parents=True, exist_ok=True)
    pngs: list[str] = []
    pdf_fonts: set[str] = set()

    try:
        import pymupdf
        doc = pymupdf.open(str(pdf_path))
        mat = pymupdf.Matrix(dpi / 72.0, dpi / 72.0)
        for i, page in enumerate(doc, start=1):
            out_png = preview_dir / f"slide_{i:02d}.png"
            page.get_pixmap(matrix=mat, alpha=False).save(str(out_png))
            pngs.append(str(out_png))
            for f in page.get_fonts(full=True):
                if len(f) >= 4 and f[3]:
                    fname = str(f[3]).split("+")[-1]
                    pdf_fonts.add(fname)
        doc.close()
        return pngs, sorted(pdf_fonts)
    except Exception:
        pass

    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm:
        prefix = preview_dir / "slide"
        subprocess.run([pdftoppm, "-png", "-r", str(dpi), str(pdf_path), str(prefix)], check=False, timeout=90)
        pngs = [str(p) for p in sorted(preview_dir.glob("slide-*.png"))]
    return pngs, sorted(pdf_fonts)


def render_geometry_fallback_pngs(prs: Presentation, preview_dir: Path, px_w: int = 1280) -> list[str]:
    """Honest geometry+image wireframe preview when LibreOffice is unavailable (never masquerades as PDF render)."""
    preview_dir.mkdir(parents=True, exist_ok=True)
    w_in = prs.slide_width / EMU_PER_INCH
    h_in = prs.slide_height / EMU_PER_INCH
    px_h = max(360, int(px_w * (h_in / max(w_in, 0.1))))
    sx = px_w / max(prs.slide_width, 1)
    sy = px_h / max(prs.slide_height, 1)

    out_files: list[str] = []
    for idx, slide in enumerate(prs.slides, start=1):
        img = Image.new("RGB", (px_w, px_h), (252, 253, 255))
        draw = ImageDraw.Draw(img)
        draw.rectangle([10, 10, px_w - 11, px_h - 11], outline=(210, 218, 228), width=1)
        draw.text((22, px_h - 26), f"[Geometry Fallback Preview — Slide {idx}/{len(prs.slides)} | LibreOffice not installed]", fill=(140, 80, 60))

        for sh in slide.shapes:
            x0, y0 = int(sh.left * sx), int(sh.top * sy)
            x1, y1 = int((sh.left + sh.width) * sx), int((sh.top + sh.height) * sy)
            if sh.shape_type == 13:  # PICTURE
                try:
                    import io
                    with Image.open(io.BytesIO(sh.image.blob)) as pic:
                        pic_rgb = pic.convert("RGB").resize((max(1, x1 - x0), max(1, y1 - y0)))
                        img.paste(pic_rgb, (max(0, x0), max(0, y0)))
                    draw.rectangle([x0, y0, x1, y1], outline=(40, 110, 180), width=2)
                except Exception:
                    draw.rectangle([x0, y0, x1, y1], outline=(40, 110, 180), width=2)
            elif sh.has_table:
                draw.rectangle([x0, y0, x1, y1], fill=(240, 246, 252), outline=(35, 95, 145), width=2)
                tbl = sh.table
                nr, nc = len(tbl.rows), len(tbl.columns)
                if nr > 0 and nc > 0:
                    rh = (y1 - y0) / nr
                    cw = (x1 - x0) / nc
                    for r in range(nr):
                        draw.line([(x0, int(y0 + r * rh)), (x1, int(y0 + r * rh))], fill=(180, 195, 210))
                        for c in range(nc):
                            txt = tbl.cell(r, c).text.replace("\n", " ")[:22]
                            draw.text((int(x0 + c * cw + 4), int(y0 + r * rh + 4)), txt, fill=(25, 35, 50))
            elif sh.has_text_frame and sh.text_frame.text.strip():
                draw.rectangle([x0, y0, x1, y1], outline=(160, 175, 195), width=1)
                ty = y0 + 6
                for para in sh.text_frame.paragraphs:
                    ptxt = para.text.strip()
                    if not ptxt:
                        continue
                    # Simple character wrap for preview readability
                    max_chars = max(14, int((x1 - x0 - 12) / 7))
                    while ptxt and ty < y1 - 12:
                        draw.text((x0 + 6, ty), ptxt[:max_chars], fill=(25, 30, 40))
                        ptxt = ptxt[max_chars:]
                        ty += 15
                    if ty >= y1 - 12:
                        break

        out_p = preview_dir / f"slide_{idx:02d}.png"
        img.save(str(out_p))
        out_files.append(str(out_p))
    return out_files


def make_contact_sheet(png_paths: list[str], out_sheet: Path, cols: int = 3) -> str | None:
    if not png_paths:
        return None
    thumbs = []
    tw = 420
    th = 240
    for p in png_paths:
        with Image.open(p) as im:
            ar = im.width / max(im.height, 1)
            th = int(tw / ar)
            thumbs.append(im.convert("RGB").resize((tw, th)))

    rows = math.ceil(len(thumbs) / cols)
    pad = 16
    sheet = Image.new("RGB", (cols * tw + (cols + 1) * pad, rows * th + (rows + 1) * pad), (235, 238, 244))
    for i, im in enumerate(thumbs):
        r, c = divmod(i, cols)
        sheet.paste(im, (pad + c * (tw + pad), pad + r * (th + pad)))
    out_sheet.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(str(out_sheet))
    return str(out_sheet)


def inspect_slide_geometry(prs: Presentation) -> tuple[list[dict[str, Any]], list[str]]:
    """Run deterministic XML geometry checks: bounds, overlaps, font sizes, text density, image distortion."""
    sw, sh = prs.slide_width, prs.slide_height
    declared_fonts: set[str] = set()
    per_slide: list[dict[str, Any]] = []

    for s_idx, slide in enumerate(prs.slides, start=1):
        issues: list[str] = []
        boxes: list[tuple[str, int, int, int, int]] = []
        total_chars = 0
        bullet_count = 0
        min_font_pt: float | None = None

        for shp in slide.shapes:
            x0, y0, w, h = shp.left, shp.top, shp.width, shp.height
            x1, y1 = x0 + w, y0 + h

            # Skip full-bleed background shapes
            is_bg = (w >= sw * 0.92 and h >= sh * 0.92)
            has_visible_content = shp.has_table or shp.shape_type == 13 or (shp.has_text_frame and bool(shp.text_frame.text.strip()))
            if not has_visible_content or is_bg:
                continue

            label = shp.name or f"shape_{shp.shape_id}"
            boxes.append((label, x0, y0, x1, y1))

            # Out of slide bounds check
            tol = int(Inches(0.05))
            if x0 < -tol or y0 < -tol or x1 > sw + tol or y1 > sh + tol:
                issues.append(f"Shape '{label}' extends outside slide canvas bounds.")

            # Image aspect-ratio distortion check
            if shp.shape_type == 13:
                try:
                    import io
                    with Image.open(io.BytesIO(shp.image.blob)) as im:
                        nat_ar = im.width / max(im.height, 1)
                    placed_ar = w / max(h, 1)
                    if abs(placed_ar - nat_ar) / max(nat_ar, 0.01) > 0.06:
                        issues.append(f"Image '{label}' aspect ratio distorted (native={nat_ar:.2f}, placed={placed_ar:.2f}).")
                except Exception:
                    pass

            # Text density & font size checks
            if shp.has_text_frame:
                txt = shp.text_frame.text.strip()
                total_chars += len(txt)
                paras = [p for p in shp.text_frame.paragraphs if p.text.strip()]
                if not (shp.is_placeholder and shp.placeholder_format.type in NON_BULLET_PH_TYPES):
                    bullet_count += len(paras)

                est_pt = 14.0
                for p in paras:
                    if p.font.size:
                        pt = round(p.font.size.pt, 1)
                        min_font_pt = pt if min_font_pt is None else min(min_font_pt, pt)
                        est_pt = min(est_pt, pt)
                    if p.font.name:
                        declared_fonts.add(p.font.name)
                    for r in p.runs:
                        if r.font.size:
                            pt = round(r.font.size.pt, 1)
                            min_font_pt = pt if min_font_pt is None else min(min_font_pt, pt)
                            est_pt = min(est_pt, pt)
                        if r.font.name:
                            declared_fonts.add(r.font.name)

                # Estimate text overflow against shape box
                bw_in = max(0.5, w / EMU_PER_INCH)
                bh_in = max(0.3, h / EMU_PER_INCH)
                cpl = max(8.0, (bw_in * 72.0) / (max(est_pt, 10.0) * 0.62))
                tot_lines = sum(
                    max(1, math.ceil(sum(1.6 if ord(ch) > 127 else 1.0 for ch in p.text) / cpl))
                    for p in paras
                )
                est_h_pt = tot_lines * (max(est_pt, 10.0) * 1.32)
                if est_h_pt > bh_in * 72.0 * 1.08:
                    issues.append(f"Text box '{label}' likely overflows vertically (est {est_h_pt:.0f}pt > box {bh_in*72:.0f}pt); shorten text or widen box.")

        # Pairwise shape overlap check
        for i in range(len(boxes)):
            n1, ax0, ay0, ax1, ay1 = boxes[i]
            area1 = max(1, (ax1 - ax0) * (ay1 - ay0))
            for j in range(i + 1, len(boxes)):
                n2, bx0, by0, bx1, by1 = boxes[j]
                ix0, iy0 = max(ax0, bx0), max(ay0, by0)
                ix1, iy1 = min(ax1, bx1), min(ay1, by1)
                if ix1 > ix0 and iy1 > iy0:
                    inter = (ix1 - ix0) * (iy1 - iy0)
                    area2 = max(1, (bx1 - bx0) * (by1 - by0))
                    overlap_ratio = inter / min(area1, area2)
                    if overlap_ratio > 0.08:
                        issues.append(f"Shapes '{n1}' and '{n2}' overlap ({overlap_ratio*100:.0f}% of smaller box).")

        if min_font_pt is not None and min_font_pt < 9.0:
            issues.append(f"Very small font detected ({min_font_pt}pt < 9pt); check legibility.")
        if bullet_count > 8:
            issues.append(f"High bullet count ({bullet_count} paragraphs); consider splitting or condensing.")
        if total_chars > 950:
            issues.append(f"High text density ({total_chars} chars); academic slides should stay concise.")

        notes_txt = ""
        try:
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                notes_txt = slide.notes_slide.notes_text_frame.text.strip()
        except Exception:
            pass

        per_slide.append({
            "slide_number": s_idx,
            "content_shapes": len(boxes),
            "total_chars": total_chars,
            "bullet_paragraphs": bullet_count,
            "min_font_pt": min_font_pt,
            "has_speaker_notes": bool(notes_txt),
            "geometry_issues": issues,
        })

    return per_slide, sorted(declared_fonts)


def inspect_rendered_pngs(png_paths: list[str], per_slide: list[dict[str, Any]], check_edge_bleed: bool = True) -> None:
    """Pixel-level visual sanity checks: blank slides and outer-edge ink clipping."""
    import numpy as np

    for i, p_str in enumerate(png_paths):
        if i >= len(per_slide):
            break
        with Image.open(p_str) as im:
            arr = np.asarray(im.convert("RGB"), dtype=np.int16)
        # Estimate background from corners
        bg = np.median(np.vstack([arr[0:5, 0:5].reshape(-1, 3), arr[0:5, -5:].reshape(-1, 3)]), axis=0)
        diff = np.abs(arr - bg).max(axis=2)
        non_bg_ratio = float((diff > 18).mean())

        h, w = diff.shape
        margin_px = max(2, int(min(h, w) * 0.008))
        edge_mask = np.zeros_like(diff, dtype=bool)
        edge_mask[:margin_px, :] = True
        edge_mask[-margin_px:, :] = True
        edge_mask[:, :margin_px] = True
        edge_mask[:, -margin_px:] = True
        edge_ink = float((diff[edge_mask] > 40).mean())

        vis_issues: list[str] = []
        if non_bg_ratio < 0.006:
            vis_issues.append("Rendered slide appears nearly blank (<0.6% non-background pixels).")
        if check_edge_bleed and edge_ink > 0.25:
            vis_issues.append(f"Heavy non-background content at outer 1% slide border ({edge_ink*100:.1f}%); check for edge clipping (ignore if intentional full-bleed template banner).")

        per_slide[i]["preview_png"] = p_str
        per_slide[i]["non_bg_pixel_ratio"] = round(non_bg_ratio, 4)
        per_slide[i]["visual_issues"] = vis_issues


def main() -> None:
    parser = argparse.ArgumentParser(description="Export PPTX to PDF/PNG and run advisory visual/geometry inspection.")
    parser.add_argument("--pptx", required=True, help="Path to generated presentation.pptx")
    parser.add_argument("--out-pdf", default="/app/output/presentation.pdf", help="Output PDF path")
    parser.add_argument("--preview-dir", default="/app/output/previews", help="Output PNG previews directory")
    parser.add_argument("--contact-sheet", default="/app/work/previews_contact_sheet.png", help="Contact sheet PNG path")
    parser.add_argument("--dpi", type=int, default=150, help="PNG render DPI")
    parser.add_argument("--out-report", default="/app/work/render_report.json", help="Output render_report.json")
    args = parser.parse_args()

    pptx_path = Path(args.pptx)
    if not pptx_path.exists():
        print(json.dumps({"status": "failed", "error": f"missing_pptx: {pptx_path}"}))
        return

    prs = Presentation(str(pptx_path))
    per_slide, declared_fonts = inspect_slide_geometry(prs)

    out_pdf = Path(args.out_pdf)
    preview_dir = Path(args.preview_dir)
    pdf_ok, pdf_msg = export_pdf_libreoffice(pptx_path, out_pdf)

    pdf_fonts: list[str] = []
    if pdf_ok:
        pngs, pdf_fonts = render_pdf_to_pngs(out_pdf, preview_dir, dpi=args.dpi)
        preview_mode = "libreoffice_pdf_render"
    else:
        pngs = render_geometry_fallback_pngs(prs, preview_dir)
        preview_mode = "python_pptx_geometry_fallback"

    inspect_rendered_pngs(pngs, per_slide, check_edge_bleed=pdf_ok)
    sheet_path = make_contact_sheet(pngs, Path(args.contact_sheet)) if pngs else None

    total_geom_issues = sum(len(s.get("geometry_issues", [])) for s in per_slide)
    total_vis_issues = sum(len(s.get("visual_issues", [])) for s in per_slide)

    # Compare declared vs PDF fonts if LibreOffice ran
    font_warnings: list[str] = []
    if pdf_ok and declared_fonts and pdf_fonts:
        pdf_l = " ".join(pdf_fonts).lower()
        for df in declared_fonts:
            if df.lower() not in pdf_l:
                font_warnings.append(f"Declared font '{df}' not found verbatim in rendered PDF fonts ({pdf_fonts[:8]}); LibreOffice may have substituted it.")

    report = {
        "status": "completed",
        "pptx_path": str(pptx_path),
        "slide_count": len(prs.slides),
        "pdf_exported": pdf_ok,
        "pdf_path": str(out_pdf) if pdf_ok else None,
        "pdf_status_message": pdf_msg,
        "preview_mode": preview_mode,
        "preview_pngs": pngs,
        "contact_sheet_png": sheet_path,
        "declared_fonts": declared_fonts,
        "rendered_pdf_fonts": pdf_fonts,
        "font_warnings": font_warnings,
        "total_geometry_issues": total_geom_issues,
        "total_visual_issues": total_vis_issues,
        "slides": per_slide,
    }

    rep_p = Path(args.out_report)
    rep_p.parent.mkdir(parents=True, exist_ok=True)
    rep_p.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    # Compact summary for agent context
    flagged = [
        {"slide": s["slide_number"], "geometry": s["geometry_issues"], "visual": s.get("visual_issues", [])}
        for s in per_slide if s["geometry_issues"] or s.get("visual_issues")
    ]
    print(json.dumps({
        "status": "completed",
        "slide_count": len(prs.slides),
        "pdf_exported": pdf_ok,
        "pdf_status_message": pdf_msg,
        "preview_mode": preview_mode,
        "preview_count": len(pngs),
        "contact_sheet_png": sheet_path,
        "font_warnings": font_warnings,
        "flagged_slides": flagged,
        "report_path": str(rep_p),
    }, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
