#!/usr/bin/env python3
"""Step 3: Build an editable, template-faithful academic PPTX from deck_spec.json."""

from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from PIL import Image  # type: ignore
from pptx import Presentation  # type: ignore
from pptx.dml.color import RGBColor  # type: ignore
from pptx.enum.shapes import PP_PLACEHOLDER  # type: ignore
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN  # type: ignore
from pptx.oxml.ns import qn  # type: ignore
from pptx.oxml.xmlchemy import OxmlElement  # type: ignore
from pptx.util import Inches, Pt  # type: ignore

EMU_PER_INCH = 914400.0
CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]")


def hex_to_rgb(hex_str: str | None, fallback: tuple[int, int, int]) -> RGBColor:
    if not hex_str:
        return RGBColor(*fallback)
    s = hex_str.strip().lstrip("#")
    if len(s) == 6 and all(c in "0123456789abcdefABCDEF" for c in s):
        return RGBColor(int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    return RGBColor(*fallback)


def relative_luminance(rgb: RGBColor) -> float:
    def ch(c: int) -> float:
        v = c / 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    return 0.2126 * ch(rgb[0]) + 0.7152 * ch(rgb[1]) + 0.0722 * ch(rgb[2])


def contrast_ratio(c1: RGBColor, c2: RGBColor) -> float:
    l1, l2 = relative_luminance(c1), relative_luminance(c2)
    hi, lo = max(l1, l2), min(l1, l2)
    return round((hi + 0.05) / (lo + 0.05), 2)


def lighten_rgb(rgb: RGBColor, factor: float = 0.88) -> RGBColor:
    r = int(rgb[0] + (255 - rgb[0]) * factor)
    g = int(rgb[1] + (255 - rgb[1]) * factor)
    b = int(rgb[2] + (255 - rgb[2]) * factor)
    return RGBColor(min(255, r), min(255, g), min(255, b))


def clear_existing_slides(prs: Presentation) -> int:
    """Remove pre-existing sample slides from a template while keeping masters, layouts, and themes intact."""
    sld_id_lst = prs.slides._sldIdLst
    removed = 0
    for sld_id in list(sld_id_lst):
        r_id = sld_id.get(qn("r:id"))
        if r_id:
            try:
                prs.part.drop_rel(r_id)
            except Exception:
                pass
        sld_id_lst.remove(sld_id)
        removed += 1
    return removed


def get_installed_fonts() -> set[str]:
    fc = shutil.which("fc-list")
    if not fc:
        return set()
    try:
        proc = subprocess.run([fc, ":", "family"], capture_output=True, text=True, timeout=12, check=False)
        out: set[str] = set()
        for line in proc.stdout.splitlines():
            for part in line.split(","):
                p = part.strip()
                if p:
                    out.add(p)
        return out
    except Exception:
        return set()


def resolve_fonts(
    theme_fonts: dict[str, Any],
    spec: dict[str, Any],
    rules: dict[str, Any],
    installed_fonts: set[str],
    change_records: list[dict[str, Any]],
) -> dict[str, str]:
    """Resolve Latin and CJK fonts, preserving template theme fonts when available and falling back gracefully."""
    fb = rules.get("font_fallbacks", {})
    equiv = fb.get("metric_equivalents", {})

    def pick(preferred: str | None, fallback_list: list[str], label: str) -> str:
        if preferred:
            if not installed_fonts or preferred in installed_fonts:
                return preferred
            # Check metric equivalents first
            for cand in equiv.get(preferred, []):
                if cand in installed_fonts:
                    change_records.append(
                        {
                            "slide_number": 0,
                            "category": "font_metric_fallback",
                            "action": f"{label} theme font '{preferred}' not installed locally; selected metric-compatible '{cand}'.",
                        }
                    )
                    return cand
        for cand in fallback_list:
            if not installed_fonts or cand in installed_fonts:
                if preferred and preferred != cand:
                    change_records.append(
                        {
                            "slide_number": 0,
                            "category": "font_fallback",
                            "action": f"{label} font '{preferred}' unavailable; fell back to installed '{cand}'.",
                        }
                    )
                return cand
        return preferred or (fallback_list[0] if fallback_list else "DejaVu Sans")

    preserve = spec.get("preserve_theme_fonts", True)
    req_lat = spec.get("preferred_latin_font") or (theme_fonts.get("minor_latin") if preserve else None)
    req_title_lat = spec.get("preferred_latin_font") or (theme_fonts.get("major_latin") if preserve else None) or req_lat
    req_cjk = spec.get("preferred_cjk_font") or (theme_fonts.get("minor_ea") if preserve else None)
    req_title_cjk = spec.get("preferred_cjk_font") or (theme_fonts.get("major_ea") if preserve else None) or req_cjk

    return {
        "title_latin": pick(req_title_lat, fb.get("latin_sans", ["Carlito", "DejaVu Sans"]), "title_latin"),
        "body_latin": pick(req_lat, fb.get("latin_sans", ["Carlito", "DejaVu Sans"]), "body_latin"),
        "title_cjk": pick(req_title_cjk, fb.get("cjk_sans", ["Noto Sans CJK SC", "WenQuanYi Zen Hei"]), "title_cjk"),
        "body_cjk": pick(req_cjk, fb.get("cjk_sans", ["Noto Sans CJK SC", "WenQuanYi Zen Hei"]), "body_cjk"),
    }


def set_run_fonts(run: Any, latin_font: str, cjk_font: str, size_pt: float, color: RGBColor | None = None, bold: bool = False) -> None:
    run.font.name = latin_font
    run.font.size = Pt(size_pt)
    run.font.bold = bold
    if color is not None:
        run.font.color.rgb = color
    rPr = run._r.get_or_add_rPr()
    for tag, typeface in (("a:latin", latin_font), ("a:ea", cjk_font), ("a:cs", latin_font)):
        node = rPr.find(qn(tag))
        if node is None:
            node = OxmlElement(tag)
            rPr.append(node)
        node.set("typeface", typeface)


def visual_char_units(text: str) -> float:
    """Estimate character width units (CJK ~ 1.05 em, Latin ~ 0.54 em)."""
    units = 0.0
    for ch in text:
        units += 1.05 if CJK_RE.match(ch) else 0.54
    return units


def estimate_lines_needed(items: list[dict[str, Any]], box_w_in: float, font_pt: float) -> int:
    usable_w_pt = max(36.0, (box_w_in - 0.18) * 72.0)
    total_lines = 0
    for item in items:
        lvl = int(item.get("level", 0))
        indent_pt = lvl * 16.0 + 10.0
        eff_w = max(36.0, usable_w_pt - indent_pt)
        prefix = (item.get("bold_prefix") or "").strip()
        txt = (item.get("text") or "").strip()
        full = f"{prefix} {txt}".strip() if prefix else txt
        if not full:
            continue
        char_w_pt = visual_char_units(full) * font_pt
        lines = max(1, math.ceil(char_w_pt / eff_w))
        total_lines += lines
    return total_lines


def choose_fitted_font_pt(
    items: list[dict[str, Any]],
    box_w_in: float,
    box_h_in: float,
    ladder: list[float],
    min_pt: float,
    line_spacing: float = 1.18,
    space_after_pt: float = 5.0,
) -> tuple[float, bool, float]:
    """Return (chosen_font_pt, overflow_risk, estimated_height_in)."""
    usable_h_pt = max(24.0, (box_h_in - 0.14) * 72.0)
    para_count = sum(1 for it in items if (it.get("text") or "").strip())
    best_pt = min_pt
    best_est_h = 0.0
    for pt in ladder:
        if pt < min_pt:
            continue
        lines = estimate_lines_needed(items, box_w_in, pt)
        est_h_pt = lines * pt * line_spacing + max(0, para_count - 1) * space_after_pt
        best_pt = pt
        best_est_h = est_h_pt / 72.0
        if est_h_pt <= usable_h_pt:
            return float(pt), False, round(best_est_h, 3)
    return float(max(min_pt, best_pt)), True, round(best_est_h, 3)


def normalize_bullets(raw: Any) -> list[dict[str, Any]]:
    if not raw:
        return []
    out: list[dict[str, Any]] = []
    if isinstance(raw, str):
        raw = [line.strip() for line in raw.splitlines() if line.strip()]
    for item in raw:
        if isinstance(item, str):
            out.append({"text": item.strip(), "level": 0, "bold_prefix": ""})
        elif isinstance(item, dict):
            out.append(
                {
                    "text": str(item.get("text", "")).strip(),
                    "level": int(item.get("level", 0)),
                    "bold_prefix": str(item.get("bold_prefix", "")).strip(),
                }
            )
    return [x for x in out if x["text"] or x["bold_prefix"]]


def populate_text_frame(
    tf: Any,
    items: list[dict[str, Any]],
    box_w_in: float,
    box_h_in: float,
    fonts: dict[str, str],
    text_color: RGBColor,
    accent_color: RGBColor,
    ladder: list[float],
    min_pt: float,
    heading: str | None = None,
    align: Any = PP_ALIGN.LEFT,
) -> dict[str, Any]:
    tf.clear()
    tf.word_wrap = True
    tf.margin_left = Inches(0.08)
    tf.margin_right = Inches(0.08)
    tf.margin_top = Inches(0.05)
    tf.margin_bottom = Inches(0.05)

    all_items = list(items)
    if heading:
        all_items = [{"text": heading, "level": 0, "bold_prefix": "", "_is_heading": True}] + all_items

    chosen_pt, overflow, est_h = choose_fitted_font_pt(all_items, box_w_in, box_h_in, ladder, min_pt)
    line_sp = 1.08 if overflow else 1.16

    for idx, item in enumerate(all_items):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.alignment = align
        lvl = max(0, min(2, int(item.get("level", 0))))
        p.level = lvl
        p.line_spacing = line_sp
        p.space_after = Pt(4 if lvl == 0 else 2)

        is_heading = bool(item.get("_is_heading"))
        pt_here = min(chosen_pt + 1.5, ladder[0] + 1.0) if is_heading else max(min_pt, chosen_pt - lvl * 1.5)

        prefix = item.get("bold_prefix", "").strip()
        txt = item.get("text", "").strip()
        bullet_marker = "" if (is_heading or align == PP_ALIGN.CENTER) else ("• " if lvl == 0 else ("◦ " if lvl == 1 else "▪ "))

        if is_heading:
            r = p.add_run()
            r.text = txt
            set_run_fonts(r, fonts["title_latin"], fonts["title_cjk"], pt_here, accent_color, bold=True)
        else:
            if bullet_marker:
                rb = p.add_run()
                rb.text = bullet_marker
                set_run_fonts(rb, fonts["body_latin"], fonts["body_cjk"], pt_here, accent_color, bold=True)
            if prefix:
                rp = p.add_run()
                rp.text = prefix + (" " if txt else "")
                set_run_fonts(rp, fonts["body_latin"], fonts["body_cjk"], pt_here, text_color, bold=True)
            if txt:
                rt = p.add_run()
                rt.text = txt
                set_run_fonts(rt, fonts["body_latin"], fonts["body_cjk"], pt_here, text_color, bold=False)

    return {
        "chosen_font_pt": chosen_pt,
        "overflow_risk": overflow,
        "estimated_height_in": est_h,
        "box_height_in": round(box_h_in, 3),
    }


def rasterize_if_needed(src_path: Path, raster_dir: Path, pdf_page: int = 1) -> tuple[Path | None, str | None]:
    if not src_path.is_file():
        return None, f"figure_not_found: {src_path}"
    ext = src_path.suffix.lower()
    if ext in (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"):
        return src_path, None
    raster_dir.mkdir(parents=True, exist_ok=True)
    if ext == ".pdf":
        try:
            try:
                import pymupdf as fitz  # type: ignore
            except ImportError:
                import fitz  # type: ignore

            doc = fitz.open(str(src_path))
            p_idx = max(0, min(len(doc) - 1, pdf_page - 1))
            pix = doc[p_idx].get_pixmap(dpi=240, alpha=False)
            out_png = raster_dir / f"{src_path.stem}_p{p_idx + 1}.png"
            pix.save(str(out_png))
            doc.close()
            return out_png, None
        except Exception as exc:
            return None, f"pdf_figure_rasterize_failed: {exc}"
    if ext == ".svg":
        rsvg = shutil.which("rsvg-convert")
        out_png = raster_dir / f"{src_path.stem}.png"
        if rsvg:
            proc = subprocess.run([rsvg, "-d", "240", "-p", "240", "-o", str(out_png), str(src_path)], capture_output=True, text=True, check=False)
            if proc.returncode == 0 and out_png.is_file():
                return out_png, None
        return None, f"svg_rasterize_unavailable: {src_path}"
    if ext == ".webp":
        try:
            out_png = raster_dir / f"{src_path.stem}.png"
            with Image.open(src_path) as im:
                im.convert("RGBA").save(out_png)
            return out_png, None
        except Exception as exc:
            return None, f"webp_convert_failed: {exc}"
    return None, f"unsupported_figure_ext: {ext}"


def place_figures_in_box(
    slide: Any,
    figures: list[dict[str, Any]],
    box: tuple[float, float, float, float],
    fonts: dict[str, str],
    caption_color: RGBColor,
    raster_dir: Path,
    slide_num: int,
    fig_records: list[dict[str, Any]],
    change_records: list[dict[str, Any]],
    gutter_in: float = 0.2,
) -> None:
    if not figures:
        return
    bx, by, bw, bh = box
    n = len(figures)
    if n == 1:
        cols, rows = 1, 1
    elif n == 2:
        cols, rows = 2, 1
    elif n in (3, 4):
        cols, rows = 2, 2
    else:
        cols = 3
        rows = math.ceil(n / 3)

    cell_w = (bw - gutter_in * (cols - 1)) / cols
    cell_h = (bh - gutter_in * (rows - 1)) / rows

    for idx, fig in enumerate(figures):
        r = idx // cols
        c = idx % cols
        cx = bx + c * (cell_w + gutter_in)
        cy = by + r * (cell_h + gutter_in)
        caption = str(fig.get("caption") or "").strip()
        cap_h = 0.36 if caption else 0.0
        img_box_h = max(0.4, cell_h - cap_h - (0.04 if caption else 0.0))

        raw_path = Path(str(fig.get("path", "")))
        pdf_page = int(fig.get("pdf_page", 1))
        img_path, err = rasterize_if_needed(raw_path, raster_dir, pdf_page=pdf_page)
        if err or img_path is None:
            # Honest placeholder box noting missing/invalid figure instead of silently crashing
            tb = slide.shapes.add_textbox(Inches(cx), Inches(cy), Inches(cell_w), Inches(cell_h))
            tf = tb.text_frame
            tf.word_wrap = True
            p = tf.paragraphs[0]
            p.alignment = PP_ALIGN.CENTER
            run = p.add_run()
            run.text = f"[Missing/Unreadable Figure: {fig.get('fig_id') or raw_path.name}]"
            set_run_fonts(run, fonts["body_latin"], fonts["body_cjk"], 11, caption_color, bold=True)
            change_records.append({"slide_number": slide_num, "category": "figure_missing", "action": err or "unknown_figure_error"})
            continue

        with Image.open(img_path) as im:
            nat_w, nat_h = im.size
        nat_ar = nat_w / nat_h if nat_h else 1.0
        scale = min(cell_w / nat_w, img_box_h / nat_h)
        ren_w = nat_w * scale
        ren_h = nat_h * scale
        left = cx + (cell_w - ren_w) / 2.0
        top = cy + (img_box_h - ren_h) / 2.0

        slide.shapes.add_picture(str(img_path), Inches(left), Inches(top), width=Inches(ren_w), height=Inches(ren_h))
        ren_ar = ren_w / ren_h if ren_h else 1.0
        dist_pct = round(abs(ren_ar - nat_ar) / nat_ar * 100.0, 3)

        fig_records.append(
            {
                "slide_number": slide_num,
                "fig_id": fig.get("fig_id") or img_path.stem,
                "source_path": str(raw_path),
                "inserted_path": str(img_path),
                "natural_px": [nat_w, nat_h],
                "natural_ar": round(nat_ar, 4),
                "rendered_in": [round(ren_w, 3), round(ren_h, 3)],
                "rendered_ar": round(ren_ar, 4),
                "distortion_pct": dist_pct,
                "caption": caption,
            }
        )

        if caption:
            cap_top = top + ren_h + 0.04
            cap_box_h = min(cap_h, max(0.28, (cy + cell_h) - cap_top))
            tb = slide.shapes.add_textbox(Inches(cx), Inches(cap_top), Inches(cell_w), Inches(cap_box_h))
            tf = tb.text_frame
            tf.word_wrap = True
            tf.margin_left = Inches(0.03)
            tf.margin_right = Inches(0.03)
            tf.margin_top = Inches(0.01)
            tf.margin_bottom = Inches(0.01)
            p = tf.paragraphs[0]
            p.alignment = PP_ALIGN.CENTER
            run = p.add_run()
            run.text = caption
            set_run_fonts(run, fonts["body_latin"], fonts["body_cjk"], 10.5, caption_color, bold=False)


def place_table_in_box(
    slide: Any,
    table_spec: dict[str, Any],
    box: tuple[float, float, float, float],
    fonts: dict[str, str],
    accent_color: RGBColor,
    text_color: RGBColor,
    caption_color: RGBColor,
) -> None:
    headers = [str(h) for h in table_spec.get("headers", [])]
    rows_data = [[str(c) for c in r] for r in table_spec.get("rows", [])]
    if not headers and not rows_data:
        return
    num_cols = max(len(headers), max((len(r) for r in rows_data), default=0))
    if num_cols == 0:
        return
    total_rows = (1 if headers else 0) + len(rows_data)
    bx, by, bw, bh = box
    caption = str(table_spec.get("caption") or "").strip()
    cap_h = 0.34 if caption else 0.0
    tbl_h = min(bh - cap_h - (0.06 if caption else 0.0), max(1.0, total_rows * 0.42))

    shape = slide.shapes.add_table(total_rows, num_cols, Inches(bx), Inches(by), Inches(bw), Inches(tbl_h))
    tbl = shape.table
    col_w = Inches(bw / num_cols)
    for ci in range(num_cols):
        tbl.columns[ci].width = col_w

    cell_pt = 12.0 if total_rows <= 6 and num_cols <= 5 else (11.0 if total_rows <= 9 else 10.0)
    header_text_rgb = RGBColor(255, 255, 255) if relative_luminance(accent_color) < 0.42 else text_color
    zebra_rgb = lighten_rgb(accent_color, 0.90)
    white_rgb = RGBColor(255, 255, 255)

    row_cursor = 0
    if headers:
        for ci in range(num_cols):
            cell = tbl.cell(0, ci)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.fill.solid()
            cell.fill.fore_color.rgb = accent_color
            p = cell.text_frame.paragraphs[0]
            p.alignment = PP_ALIGN.CENTER if ci > 0 else PP_ALIGN.LEFT
            r = p.add_run()
            r.text = headers[ci] if ci < len(headers) else ""
            set_run_fonts(r, fonts["title_latin"], fonts["title_cjk"], min(13.0, cell_pt + 0.5), header_text_rgb, bold=True)
        row_cursor = 1

    for ri, rdata in enumerate(rows_data):
        bg = zebra_rgb if ri % 2 == 1 else white_rgb
        for ci in range(num_cols):
            cell = tbl.cell(row_cursor + ri, ci)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.fill.solid()
            cell.fill.fore_color.rgb = bg
            p = cell.text_frame.paragraphs[0]
            p.alignment = PP_ALIGN.CENTER if ci > 0 else PP_ALIGN.LEFT
            r = p.add_run()
            r.text = rdata[ci] if ci < len(rdata) else ""
            set_run_fonts(r, fonts["body_latin"], fonts["body_cjk"], cell_pt, text_color, bold=(ci == 0))

    if caption:
        tb = slide.shapes.add_textbox(Inches(bx), Inches(by + tbl_h + 0.05), Inches(bw), Inches(cap_h))
        tf = tb.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        p.alignment = PP_ALIGN.CENTER
        r = p.add_run()
        r.text = caption
        set_run_fonts(r, fonts["body_latin"], fonts["body_cjk"], 10.0, caption_color, bold=False)


def remove_unused_placeholders(slide: Any, used_ph_idxs: set[int]) -> int:
    removed = 0
    for sh in list(slide.placeholders):
        ph_idx = sh.placeholder_format.idx
        ph_type = sh.placeholder_format.type
        if ph_idx in used_ph_idxs:
            continue
        if ph_type in (PP_PLACEHOLDER.FOOTER, PP_PLACEHOLDER.SLIDE_NUMBER, PP_PLACEHOLDER.DATE):
            continue
        sp = sh._element
        parent = sp.getparent()
        if parent is not None:
            parent.remove(sp)
            removed += 1
    return removed


def set_placeholder_geometry(ph: Any, left_in: float | None = None, top_in: float | None = None, width_in: float | None = None, height_in: float | None = None) -> None:
    """Safely update placeholder geometry without zeroing inherited xfrm dimensions in python-pptx."""
    cur_l, cur_t, cur_w, cur_h = ph.left, ph.top, ph.width, ph.height
    ph.left = Inches(left_in) if left_in is not None else cur_l
    ph.top = Inches(top_in) if top_in is not None else cur_t
    ph.width = Inches(width_in) if width_in is not None else cur_w
    ph.height = Inches(height_in) if height_in is not None else cur_h


def find_placeholder(slide: Any, wanted_types: tuple[Any, ...], exclude_idxs: set[int]) -> Any | None:
    for ph in slide.placeholders:
        if ph.placeholder_format.idx in exclude_idxs:
            continue
        if ph.placeholder_format.type in wanted_types:
            return ph
    return None


def select_layout_idx(
    slide_spec: dict[str, Any],
    prs: Presentation,
    role_map: dict[str, list[int]],
    slide_num: int,
    change_records: list[dict[str, Any]],
) -> int:
    explicit = slide_spec.get("layout_idx")
    if isinstance(explicit, int) and 0 <= explicit < len(prs.slide_layouts):
        return explicit
    role = str(slide_spec.get("layout_role") or "title_content").lower()
    fallback_chain = {
        "cover": ["cover", "section", "title_content", "title_only", "blank"],
        "section": ["section", "cover", "title_only", "title_content", "blank"],
        "two_column": ["two_column", "title_content", "title_only", "blank"],
        "picture_caption": ["picture_caption", "two_column", "title_content", "title_only", "blank"],
        "title_content": ["title_content", "two_column", "title_only", "blank"],
        "title_only": ["title_only", "title_content", "blank"],
        "blank": ["blank", "title_only", "title_content"],
    }.get(role, ["title_content", "title_only", "blank"])

    for idx_i, cand_role in enumerate(fallback_chain):
        indices = role_map.get(cand_role) or []
        if indices:
            chosen = indices[0]
            if idx_i > 0:
                change_records.append(
                    {
                        "slide_number": slide_num,
                        "category": "layout_role_fallback",
                        "action": f"Requested role '{role}' not found in template; inherited layout [{chosen}] (role='{cand_role}').",
                    }
                )
            return chosen
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Build editable academic PPTX from target template and deck_spec.json.")
    parser.add_argument("--template", required=True, help="Target PPTX template path")
    parser.add_argument("--spec", required=True, help="Path to deck_spec.json")
    parser.add_argument("--profile", default=None, help="Optional template_profile.json path")
    parser.add_argument("--rules", default=None, help="Optional layout_rules.json path")
    parser.add_argument("--out", required=True, help="Output .pptx path")
    parser.add_argument("--manifest", default="/app/work/build_manifest.json", help="Output build_manifest.json path")
    args = parser.parse_args()

    tpl_path = Path(args.template)
    spec_path = Path(args.spec)
    out_path = Path(args.out)
    manifest_path = Path(args.manifest)

    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    rules = json.loads(Path(args.rules).read_text(encoding="utf-8")) if args.rules and Path(args.rules).is_file() else {}
    profile = json.loads(Path(args.profile).read_text(encoding="utf-8")) if args.profile and Path(args.profile).is_file() else {}

    prs = Presentation(str(tpl_path))
    slide_w = prs.slide_width / EMU_PER_INCH
    slide_h = prs.slide_height / EMU_PER_INCH
    removed_sample_slides = clear_existing_slides(prs)

    change_records: list[dict[str, Any]] = []
    if removed_sample_slides > 0:
        change_records.append(
            {
                "slide_number": 0,
                "category": "template_cleanup",
                "action": f"Cleared {removed_sample_slides} template sample slides while preserving slide masters, layouts, and theme XML.",
            }
        )

    # Derive role_map if profile wasn't passed
    role_map: dict[str, list[int]] = profile.get("role_to_layout_indices") or {}
    if not role_map:
        for i, lay in enumerate(prs.slide_layouts):
            nl = lay.name.lower()
            if "title slide" in nl or "cover" in nl or i == 0:
                role_map.setdefault("cover", []).append(i)
            elif "section" in nl:
                role_map.setdefault("section", []).append(i)
            elif "two" in nl or "comparison" in nl:
                role_map.setdefault("two_column", []).append(i)
            elif "picture" in nl:
                role_map.setdefault("picture_caption", []).append(i)
            elif "title only" in nl:
                role_map.setdefault("title_only", []).append(i)
            elif "blank" in nl:
                role_map.setdefault("blank", []).append(i)
            else:
                role_map.setdefault("title_content", []).append(i)

    theme = profile.get("theme", {})
    colors = theme.get("colors", {})
    bg_rgb = hex_to_rgb(colors.get("lt1"), (255, 255, 255))
    text_rgb = hex_to_rgb(colors.get("dk1"), (31, 41, 55))
    accent_rgb = hex_to_rgb(colors.get("accent1"), (27, 79, 138))
    if contrast_ratio(text_rgb, bg_rgb) < 4.5:
        text_rgb = RGBColor(28, 36, 48)
    caption_rgb = RGBColor(82, 92, 108) if relative_luminance(bg_rgb) > 0.5 else RGBColor(210, 218, 230)

    installed_fonts = get_installed_fonts()
    fonts = resolve_fonts(theme.get("fonts", {}), spec, rules, installed_fonts, change_records)

    safe_c = profile.get("safe_content_box") or {
        "left_in": round(slide_w * 0.055, 3),
        "top_in": round(slide_h * 0.17, 3),
        "width_in": round(slide_w * 0.89, 3),
        "height_in": round(slide_h * 0.72, 3),
    }
    safe_t = profile.get("safe_title_box") or {
        "left_in": round(slide_w * 0.055, 3),
        "top_in": round(slide_h * 0.04, 3),
        "width_in": round(slide_w * 0.89, 3),
        "height_in": round(slide_h * 0.105, 3),
    }

    ladder_cfg = rules.get("typography_ladder_pt", {})
    body_ladder = ladder_cfg.get("body_l0", {}).get("steps", [17, 16, 15, 14, 13, 12])
    body_min = float(ladder_cfg.get("body_l0", {}).get("min", 12))
    title_ladder = ladder_cfg.get("slide_title", {}).get("steps", [24, 22, 20, 18])
    title_min = float(ladder_cfg.get("slide_title", {}).get("min", 16))
    cover_ladder = ladder_cfg.get("cover_title", {}).get("steps", [34, 30, 26, 24])
    cover_min = float(ladder_cfg.get("cover_title", {}).get("min", 22))

    footer_text = str(spec.get("footer_text") or "").strip()
    show_slide_numbers = bool(spec.get("show_slide_numbers", True))
    raster_dir = manifest_path.parent / "rasterized_figs"

    slides_spec = spec.get("slides", [])
    slide_records: list[dict[str, Any]] = []
    fig_records: list[dict[str, Any]] = []
    overflow_warnings: list[dict[str, Any]] = []

    for s_idx, s_spec in enumerate(slides_spec, 1):
        role = str(s_spec.get("layout_role") or ("cover" if s_idx == 1 else "title_content")).lower()
        layout_idx = select_layout_idx(s_spec, prs, role_map, s_idx, change_records)
        layout = prs.slide_layouts[layout_idx]
        slide = prs.slides.add_slide(layout)
        used_phs: set[int] = set()
        used_native_ph_count = 0

        # 1. Title
        title_str = str(s_spec.get("title") or "").strip()
        if title_str:
            title_ph = find_placeholder(slide, (PP_PLACEHOLDER.CENTER_TITLE, PP_PLACEHOLDER.TITLE), used_phs)
            if title_ph is not None:
                used_phs.add(title_ph.placeholder_format.idx)
                used_native_ph_count += 1
                tw, th = title_ph.width / EMU_PER_INCH, title_ph.height / EMU_PER_INCH
                t_tf = title_ph.text_frame
            else:
                tw, th = safe_t["width_in"], safe_t["height_in"]
                tb = slide.shapes.add_textbox(Inches(safe_t["left_in"]), Inches(safe_t["top_in"]), Inches(tw), Inches(th))
                t_tf = tb.text_frame
                change_records.append(
                    {
                        "slide_number": s_idx,
                        "category": "placeholder_fallback",
                        "action": f"Layout '{layout.name}' lacked TITLE placeholder; created title textbox in safe title zone.",
                    }
                )
            t_tf.clear()
            t_tf.word_wrap = True
            t_lad = cover_ladder if role in ("cover", "section") else title_ladder
            t_min = cover_min if role in ("cover", "section") else title_min
            t_pt, t_over, _ = choose_fitted_font_pt([{"text": title_str, "level": 0}], tw, th, t_lad, t_min, line_spacing=1.12, space_after_pt=0)
            p = t_tf.paragraphs[0]
            p.alignment = PP_ALIGN.CENTER if role in ("cover", "section") else PP_ALIGN.LEFT
            r = p.add_run()
            r.text = title_str
            set_run_fonts(r, fonts["title_latin"], fonts["title_cjk"], t_pt, accent_rgb if role != "cover" else accent_rgb, bold=True)
            if t_over:
                overflow_warnings.append({"slide_number": s_idx, "slot": "title", "chosen_font_pt": t_pt, "advice": "Shorten slide title to 1-2 crisp lines."})

        # 2. Subtitle (cover / section)
        subtitle_str = str(s_spec.get("subtitle") or "").strip()
        if subtitle_str:
            sub_ph = find_placeholder(slide, (PP_PLACEHOLDER.SUBTITLE, PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT), used_phs)
            if sub_ph is not None:
                used_phs.add(sub_ph.placeholder_format.idx)
                used_native_ph_count += 1
                sw, sh = sub_ph.width / EMU_PER_INCH, sub_ph.height / EMU_PER_INCH
                s_tf = sub_ph.text_frame
            else:
                sw, sh = safe_c["width_in"] * 0.85, 1.1
                tb = slide.shapes.add_textbox(
                    Inches(safe_c["left_in"] + safe_c["width_in"] * 0.075),
                    Inches(slide_h * 0.54),
                    Inches(sw),
                    Inches(sh),
                )
                s_tf = tb.text_frame
            s_tf.clear()
            s_tf.word_wrap = True
            for li, line in enumerate(subtitle_str.splitlines()):
                p = s_tf.paragraphs[0] if li == 0 else s_tf.add_paragraph()
                p.alignment = PP_ALIGN.CENTER if role in ("cover", "section") else PP_ALIGN.LEFT
                p.space_after = Pt(4)
                r = p.add_run()
                r.text = line.strip()
                set_run_fonts(r, fonts["body_latin"], fonts["body_cjk"], 16.0 if li == 0 else 14.0, text_rgb, bold=(li == 0))

        # 3. Callout geometry reservation (bottom takeaway strip, strictly above footer)
        callout_str = str(s_spec.get("callout") or "").strip()
        callout_h = 0.50 if callout_str else 0.0
        content_left = safe_c["left_in"]
        content_top = safe_c["top_in"]
        content_w = safe_c["width_in"]
        safe_bottom_limit = min(safe_c["top_in"] + safe_c["height_in"], slide_h - 0.46)
        callout_top = safe_bottom_limit - callout_h if callout_str else safe_bottom_limit
        max_content_bottom = (callout_top - 0.14) if callout_str else safe_bottom_limit
        content_h = max(1.5, max_content_bottom - content_top)

        # 4. Body / Two-Column / Figures / Table
        left_col = s_spec.get("left_column")
        right_col = s_spec.get("right_column")
        bullets = normalize_bullets(s_spec.get("bullets"))
        figures = s_spec.get("figures") or []
        table_spec = s_spec.get("table")

        if left_col or right_col:
            # Find up to 2 content placeholders on the layout
            ph1 = find_placeholder(slide, (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT), used_phs)
            if ph1 is not None:
                used_phs.add(ph1.placeholder_format.idx)
            ph2 = find_placeholder(slide, (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT, PP_PLACEHOLDER.PICTURE), used_phs)
            if ph2 is not None:
                used_phs.add(ph2.placeholder_format.idx)

            # Sort left vs right if both placeholders exist
            col_phs = [p for p in (ph1, ph2) if p is not None]
            col_phs.sort(key=lambda p: p.left)
            gutter = 0.28
            half_w = (content_w - gutter) / 2.0

            def render_column(col_spec: dict[str, Any] | None, ph_obj: Any | None, fallback_box: tuple[float, float, float, float], col_label: str) -> None:
                nonlocal used_native_ph_count
                if not col_spec:
                    return
                c_figs = col_spec.get("figures") or []
                c_tbl = col_spec.get("table")
                c_bul = normalize_bullets(col_spec.get("bullets"))
                c_head = str(col_spec.get("heading") or "").strip() or None

                if ph_obj is not None:
                    ph_top = ph_obj.top / EMU_PER_INCH
                    clamped_h = max(1.0, min(ph_obj.height / EMU_PER_INCH, max_content_bottom - ph_top))
                    box = (
                        ph_obj.left / EMU_PER_INCH,
                        ph_top,
                        ph_obj.width / EMU_PER_INCH,
                        clamped_h,
                    )
                else:
                    box = fallback_box

                if c_figs and not c_bul and not c_tbl:
                    # Remove unused placeholder if it's text-only and place aspect-locked figure cleanly
                    if ph_obj is not None:
                        sp = ph_obj._element
                        if sp.getparent() is not None:
                            sp.getparent().remove(sp)
                    place_figures_in_box(slide, c_figs, box, fonts, caption_rgb, raster_dir, s_idx, fig_records, change_records)
                    change_records.append(
                        {
                            "slide_number": s_idx,
                            "category": "figure_container_fit",
                            "action": f"Placed {len(c_figs)} aspect-locked figure(s) inside {col_label} container ({round(box[2],2)}x{round(box[3],2)}in).",
                        }
                    )
                elif c_tbl and not c_bul:
                    if ph_obj is not None:
                        sp = ph_obj._element
                        if sp.getparent() is not None:
                            sp.getparent().remove(sp)
                    place_table_in_box(slide, c_tbl, box, fonts, accent_rgb, text_rgb, caption_rgb)
                elif c_bul or c_head:
                    if ph_obj is not None and ph_obj.has_text_frame:
                        used_native_ph_count += 1
                        tf = ph_obj.text_frame
                        set_placeholder_geometry(ph_obj, height_in=box[3])
                    else:
                        tb = slide.shapes.add_textbox(Inches(box[0]), Inches(box[1]), Inches(box[2]), Inches(box[3]))
                        tf = tb.text_frame
                        change_records.append(
                            {
                                "slide_number": s_idx,
                                "category": "placeholder_fallback",
                                "action": f"Created {col_label} text box inside safe content area.",
                            }
                        )
                    fit_info = populate_text_frame(tf, c_bul, box[2], box[3], fonts, text_rgb, accent_rgb, body_ladder, body_min, heading=c_head)
                    if fit_info["overflow_risk"]:
                        overflow_warnings.append(
                            {
                                "slide_number": s_idx,
                                "slot": col_label,
                                "chosen_font_pt": fit_info["chosen_font_pt"],
                                "est_h_in": fit_info["estimated_height_in"],
                                "box_h_in": fit_info["box_height_in"],
                                "advice": "Trim bullet text or split across two slides rather than shrinking below 12pt.",
                            }
                        )

            left_box = (content_left, content_top, half_w, content_h)
            right_box = (content_left + half_w + gutter, content_top, half_w, content_h)
            render_column(left_col, col_phs[0] if len(col_phs) >= 1 else None, left_box, "left_column")
            render_column(right_col, col_phs[1] if len(col_phs) >= 2 else None, right_box, "right_column")

        else:
            # Single-zone or combined bullets + figures / table
            body_ph = find_placeholder(slide, (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT), used_phs)
            if bullets and figures:
                # Auto split left bullets (44%) + right figures (54%) cleanly
                if body_ph is not None:
                    used_phs.add(body_ph.placeholder_format.idx)
                    bx = body_ph.left / EMU_PER_INCH
                    by = body_ph.top / EMU_PER_INCH
                    bw = body_ph.width / EMU_PER_INCH
                    bh = max(1.0, min(body_ph.height / EMU_PER_INCH, max_content_bottom - by))
                    left_w = bw * 0.44
                    set_placeholder_geometry(body_ph, width_in=left_w, height_in=bh)
                    used_native_ph_count += 1
                    fit_info = populate_text_frame(body_ph.text_frame, bullets, left_w, bh, fonts, text_rgb, accent_rgb, body_ladder, body_min)
                else:
                    bx, by, bw, bh = content_left, content_top, content_w, content_h
                    left_w = bw * 0.44
                    tb = slide.shapes.add_textbox(Inches(bx), Inches(by), Inches(left_w), Inches(bh))
                    fit_info = populate_text_frame(tb.text_frame, bullets, left_w, bh, fonts, text_rgb, accent_rgb, body_ladder, body_min)
                if fit_info["overflow_risk"]:
                    overflow_warnings.append({"slide_number": s_idx, "slot": "body_left", "chosen_font_pt": fit_info["chosen_font_pt"], "advice": "Condense bullets to fit left pane cleanly."})
                fig_box = (bx + left_w + 0.24, by, bw - left_w - 0.24, bh)
                place_figures_in_box(slide, figures, fig_box, fonts, caption_rgb, raster_dir, s_idx, fig_records, change_records)
            elif figures:
                pic_ph = find_placeholder(slide, (PP_PLACEHOLDER.PICTURE, PP_PLACEHOLDER.OBJECT, PP_PLACEHOLDER.BODY), used_phs)
                if pic_ph is not None:
                    box = (pic_ph.left / EMU_PER_INCH, pic_ph.top / EMU_PER_INCH, pic_ph.width / EMU_PER_INCH, min(pic_ph.height / EMU_PER_INCH, content_h))
                    used_phs.add(pic_ph.placeholder_format.idx)
                    sp = pic_ph._element
                    if sp.getparent() is not None:
                        sp.getparent().remove(sp)
                else:
                    box = (content_left, content_top, content_w, content_h)
                place_figures_in_box(slide, figures, box, fonts, caption_rgb, raster_dir, s_idx, fig_records, change_records)
            elif table_spec:
                if body_ph is not None:
                    box = (body_ph.left / EMU_PER_INCH, body_ph.top / EMU_PER_INCH, body_ph.width / EMU_PER_INCH, min(body_ph.height / EMU_PER_INCH, content_h))
                    used_phs.add(body_ph.placeholder_format.idx)
                    sp = body_ph._element
                    if sp.getparent() is not None:
                        sp.getparent().remove(sp)
                else:
                    box = (content_left, content_top, content_w, content_h)
                place_table_in_box(slide, table_spec, box, fonts, accent_rgb, text_rgb, caption_rgb)
            elif bullets:
                if body_ph is not None and body_ph.has_text_frame:
                    used_phs.add(body_ph.placeholder_format.idx)
                    used_native_ph_count += 1
                    bw = body_ph.width / EMU_PER_INCH
                    by = body_ph.top / EMU_PER_INCH
                    bh = max(1.0, min(body_ph.height / EMU_PER_INCH, max_content_bottom - by))
                    set_placeholder_geometry(body_ph, height_in=bh)
                    fit_info = populate_text_frame(body_ph.text_frame, bullets, bw, bh, fonts, text_rgb, accent_rgb, body_ladder, body_min)
                else:
                    tb = slide.shapes.add_textbox(Inches(content_left), Inches(content_top), Inches(content_w), Inches(content_h))
                    fit_info = populate_text_frame(tb.text_frame, bullets, content_w, content_h, fonts, text_rgb, accent_rgb, body_ladder, body_min)
                    change_records.append(
                        {
                            "slide_number": s_idx,
                            "category": "placeholder_fallback",
                            "action": f"Layout '{layout.name}' lacked BODY placeholder; created body textbox inside safe box.",
                        }
                    )
                if fit_info["overflow_risk"]:
                    overflow_warnings.append(
                        {
                            "slide_number": s_idx,
                            "slot": "body",
                            "chosen_font_pt": fit_info["chosen_font_pt"],
                            "est_h_in": fit_info["estimated_height_in"],
                            "box_h_in": fit_info["box_height_in"],
                            "advice": "Shorten bullets or split slide to prevent vertical overflow.",
                        }
                    )

        # 5. Callout takeaway bar
        if callout_str and role != "cover":
            c_top = callout_top
            bar = slide.shapes.add_textbox(Inches(content_left), Inches(c_top), Inches(content_w), Inches(callout_h))
            bar.fill.solid()
            bar.fill.fore_color.rgb = lighten_rgb(accent_rgb, 0.88)
            bar.line.color.rgb = accent_rgb
            bar.line.width = Pt(1.0)
            tf = bar.text_frame
            tf.word_wrap = True
            tf.vertical_anchor = MSO_ANCHOR.MIDDLE
            tf.margin_left = Inches(0.12)
            tf.margin_right = Inches(0.12)
            p = tf.paragraphs[0]
            r = p.add_run()
            r.text = callout_str
            set_run_fonts(r, fonts["body_latin"], fonts["body_cjk"], 12.0, accent_rgb, bold=True)

        # 6. Consistent footer & slide number on non-cover slides
        if role != "cover":
            if footer_text:
                f_ph = find_placeholder(slide, (PP_PLACEHOLDER.FOOTER,), used_phs)
                if f_ph is not None and f_ph.has_text_frame:
                    used_phs.add(f_ph.placeholder_format.idx)
                    f_tf = f_ph.text_frame
                else:
                    ftb = slide.shapes.add_textbox(Inches(content_left), Inches(slide_h - 0.36), Inches(content_w * 0.78), Inches(0.28))
                    f_tf = ftb.text_frame
                f_tf.clear()
                p = f_tf.paragraphs[0]
                p.alignment = PP_ALIGN.LEFT
                r = p.add_run()
                r.text = footer_text
                set_run_fonts(r, fonts["body_latin"], fonts["body_cjk"], 9.5, caption_rgb, bold=False)

            if show_slide_numbers:
                n_ph = find_placeholder(slide, (PP_PLACEHOLDER.SLIDE_NUMBER,), used_phs)
                if n_ph is not None and n_ph.has_text_frame:
                    used_phs.add(n_ph.placeholder_format.idx)
                    n_tf = n_ph.text_frame
                else:
                    ntb = slide.shapes.add_textbox(Inches(content_left + content_w - 0.75), Inches(slide_h - 0.36), Inches(0.75), Inches(0.28))
                    n_tf = ntb.text_frame
                n_tf.clear()
                p = n_tf.paragraphs[0]
                p.alignment = PP_ALIGN.RIGHT
                r = p.add_run()
                r.text = f"{s_idx} / {len(slides_spec)}"
                set_run_fonts(r, fonts["body_latin"], fonts["body_cjk"], 9.5, caption_rgb, bold=False)

        # Remove remaining empty unused placeholders to keep slides clean on export
        remove_unused_placeholders(slide, used_phs)

        # 7. Speaker notes
        notes_str = str(s_spec.get("notes") or "").strip()
        if notes_str:
            ns = slide.notes_slide
            ns.notes_text_frame.text = notes_str

        slide_records.append(
            {
                "slide_number": s_idx,
                "slide_id": s_spec.get("slide_id") or f"S{s_idx:02d}",
                "layout_idx": layout_idx,
                "layout_name": layout.name,
                "requested_role": role,
                "native_placeholders_used": used_native_ph_count,
                "title": title_str,
                "notes_present": bool(notes_str),
                "source_refs": s_spec.get("source_refs") or [],
            }
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_path))

    manifest = {
        "template_path": str(tpl_path),
        "output_pptx": str(out_path),
        "slide_dimensions_in": [round(slide_w, 3), round(slide_h, 3)],
        "total_slides": len(slide_records),
        "resolved_fonts": fonts,
        "slides": slide_records,
        "figures": fig_records,
        "overflow_warnings": overflow_warnings,
        "change_records": change_records,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[build_deck] built {len(slide_records)} slides -> {out_path}")
    print(f"  fonts={fonts}")
    print(f"  figures={len(fig_records)}, overflow_warnings={len(overflow_warnings)}, change_records={len(change_records)}")
    for w in overflow_warnings[:5]:
        print(f"  [OVERFLOW_WARN] slide={w['slide_number']} slot={w['slot']} pt={w['chosen_font_pt']} -> {w['advice']}")


if __name__ == "__main__":
    main()
