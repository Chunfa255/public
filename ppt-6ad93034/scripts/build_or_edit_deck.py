#!/usr/bin/env python3
"""Step 3: Build, non-destructively edit, or adapt native editable PPTX presentations
from a declarative deck_spec.json while preserving slide masters, layouts, aspect ratios,
pre-edit rollback snapshots, and slide-by-slide diff logs.
"""

from __future__ import annotations

import argparse
import datetime
import shutil
import sys
from pathlib import Path
from typing import Any

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE, PP_PLACEHOLDER
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt

from common import (
    atomic_write_json,
    compact_text,
    emu_to_in,
    ensure_dir,
    estimate_text_height_pt,
    has_python_pkg,
    in_to_emu,
    read_json,
    sha256_file,
)

CHROME_PLACEHOLDER_TYPES = {
    PP_PLACEHOLDER.DATE,
    PP_PLACEHOLDER.FOOTER,
    PP_PLACEHOLDER.SLIDE_NUMBER,
    PP_PLACEHOLDER.HEADER,
}

TITLE_PLACEHOLDER_TYPES = {
    PP_PLACEHOLDER.TITLE,
    PP_PLACEHOLDER.CENTER_TITLE,
}

CONTENT_PLACEHOLDER_TYPES = {
    PP_PLACEHOLDER.BODY,
    PP_PLACEHOLDER.OBJECT,
}


def parse_hex_color(hex_str: str | None, fallback: tuple[int, int, int]) -> RGBColor:
    if hex_str and isinstance(hex_str, str):
        s = hex_str.strip().lstrip("#")
        if len(s) == 6:
            try:
                return RGBColor(int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
            except ValueError:
                pass
    return RGBColor(*fallback)


def remove_slide_by_index(prs: Presentation, zero_based_idx: int) -> None:
    sld_id_lst = prs.slides._sldIdLst
    sld_ids = list(sld_id_lst)
    if zero_based_idx < 0 or zero_based_idx >= len(sld_ids):
        return
    sld_id = sld_ids[zero_based_idx]
    r_id = sld_id.rId
    prs.part.drop_rel(r_id)
    sld_id_lst.remove(sld_id)


def clear_all_slides(prs: Presentation) -> int:
    count = len(prs.slides)
    for idx in range(count - 1, -1, -1):
        remove_slide_by_index(prs, idx)
    return count


def capture_slide_snapshot(slide: Any, slide_number: int) -> dict[str, Any]:
    title_txt = ""
    texts: list[str] = []
    shapes_map: dict[str, str] = {}
    image_count = 0
    table_count = 0
    for sh in slide.shapes:
        if sh.has_text_frame:
            t = sh.text_frame.text.strip()
            shapes_map[sh.name] = compact_text(t, 200)
            if t:
                texts.append(t)
            if not title_txt and (sh == slide.shapes.title or (sh.is_placeholder and sh.placeholder_format.idx == 0)):
                title_txt = compact_text(t, 160)
        if sh.shape_type == 13:
            image_count += 1
        if sh.has_table:
            table_count += 1
    notes = ""
    if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
        notes = slide.notes_slide.notes_text_frame.text.strip()
    return {
        "slide_number": slide_number,
        "layout_name": slide.slide_layout.name,
        "title": title_txt,
        "text_preview": compact_text(" | ".join(texts), 300),
        "image_count": image_count,
        "table_count": table_count,
        "speaker_notes_preview": compact_text(notes, 200),
        "shapes": shapes_map,
    }


def choose_layout(prs: Presentation, slide_spec: dict[str, Any]) -> Any:
    layouts = prs.slide_layouts
    if not layouts:
        raise RuntimeError("Template presentation has no slide layouts.")

    lay_idx = slide_spec.get("layout_index")
    if isinstance(lay_idx, int) and 0 <= lay_idx < len(layouts):
        return layouts[lay_idx]

    lay_name = str(slide_spec.get("layout_name") or "").strip().lower()
    if lay_name:
        for lay in layouts:
            if lay.name.strip().lower() == lay_name:
                return lay
        for lay in layouts:
            if lay_name in lay.name.strip().lower():
                return lay

    role = str(slide_spec.get("narrative_role") or "").lower()
    has_two_cols = bool(slide_spec.get("right_bullets")) or (
        bool(slide_spec.get("bullets")) and bool(slide_spec.get("figure") or slide_spec.get("table"))
    )

    if role in ("title", "cover", "closing", "ending"):
        for lay in layouts:
            if "title slide" in lay.name.lower() or "cover" in lay.name.lower() or "封面" in lay.name:
                return lay
        return layouts[0]

    if role in ("section", "divider"):
        for lay in layouts:
            if "section" in lay.name.lower() or "过渡" in lay.name or "章节" in lay.name:
                return lay

    if has_two_cols:
        for lay in layouts:
            nm = lay.name.lower()
            if "two" in nm or "comparison" in nm or "两栏" in nm or "对比" in nm:
                return lay
            body_phs = [p for p in lay.placeholders if p.placeholder_format.type in CONTENT_PLACEHOLDER_TYPES]
            if len(body_phs) >= 2:
                return lay

    # Default to a content layout with title + body placeholder
    for lay in layouts:
        nm = lay.name.lower()
        if "title and content" in nm or "content" in nm or "内容" in nm:
            return lay
    for lay in layouts:
        phs = list(lay.placeholders)
        has_title = any(p.placeholder_format.type in TITLE_PLACEHOLDER_TYPES for p in phs)
        has_body = any(p.placeholder_format.type in CONTENT_PLACEHOLDER_TYPES for p in phs)
        if has_title and has_body:
            return lay
    return layouts[min(1, len(layouts) - 1)]


def normalize_bullet_item(item: Any) -> tuple[str, str, int]:
    if isinstance(item, dict):
        return (
            str(item.get("bold_prefix") or "").strip(),
            str(item.get("text") or "").strip(),
            int(item.get("level") or 0),
        )
    return ("", str(item or "").strip(), 0)


def choose_fitted_font_pt(
    items: list[tuple[str, str, int]],
    box_w_in: float,
    box_h_in: float,
    preferred_pt: float,
    min_pt: float,
    space_after_pt: float = 5.0,
) -> tuple[float, bool]:
    avail_h_pt = max(18.0, box_h_in * 72.0)
    pt = preferred_pt
    while pt >= min_pt:
        paras = [((f"{bp} {txt}" if bp else txt), max(min_pt, pt - lvl * 1.5), space_after_pt) for bp, txt, lvl in items]
        est_h, _ = estimate_text_height_pt(paras, box_w_in)
        if est_h <= avail_h_pt * 0.96:
            return pt, False
        pt = round(pt - 1.0, 1)
    return min_pt, True


def capture_existing_text_style(text_frame: Any) -> dict[str, Any]:
    style: dict[str, Any] = {"font_name": None, "font_size_pt": None, "color_rgb": None}
    for para in text_frame.paragraphs:
        if para.font:
            if not style["font_name"] and para.font.name:
                style["font_name"] = para.font.name
            if not style["font_size_pt"] and para.font.size:
                style["font_size_pt"] = round(para.font.size.pt, 1)
            try:
                if not style["color_rgb"] and para.font.color and para.font.color.rgb:
                    style["color_rgb"] = para.font.color.rgb
            except Exception:
                pass
        for run in para.runs:
            if run.font:
                if not style["font_name"] and run.font.name:
                    style["font_name"] = run.font.name
                if not style["font_size_pt"] and run.font.size:
                    style["font_size_pt"] = round(run.font.size.pt, 1)
                try:
                    if not style["color_rgb"] and run.font.color and run.font.color.rgb:
                        style["color_rgb"] = run.font.color.rgb
                except Exception:
                    pass
    return style


def write_bullets_to_frame(
    text_frame: Any,
    raw_bullets: list[Any],
    box_w_in: float,
    box_h_in: float,
    preferred_pt: float = 16.0,
    min_pt: float = 12.0,
    preserve_style: dict[str, Any] | None = None,
    space_after_pt: float = 6.0,
) -> dict[str, Any]:
    items = [normalize_bullet_item(b) for b in raw_bullets]
    items = [it for it in items if it[0] or it[1]]
    if not items:
        return {"written": 0, "font_pt": preferred_pt, "tight_fit": False}

    base_pref = (preserve_style or {}).get("font_size_pt") or preferred_pt
    chosen_pt, tight = choose_fitted_font_pt(items, box_w_in, box_h_in, base_pref, min_pt, space_after_pt)

    text_frame.clear()
    text_frame.word_wrap = True
    font_name = (preserve_style or {}).get("font_name")
    color_rgb = (preserve_style or {}).get("color_rgb")

    for idx, (bold_prefix, txt, level) in enumerate(items):
        p = text_frame.paragraphs[0] if idx == 0 else text_frame.add_paragraph()
        p.level = max(0, min(3, level))
        p.space_after = Pt(space_after_pt)
        lvl_pt = max(min_pt, chosen_pt - level * 1.5)

        if bold_prefix:
            r1 = p.add_run()
            need_space = bool(txt) and not bold_prefix.endswith(("：", " "))
            r1.text = bold_prefix + (" " if need_space else "")
            r1.font.bold = True
            r1.font.size = Pt(lvl_pt)
            if font_name:
                r1.font.name = font_name
            if color_rgb:
                r1.font.color.rgb = color_rgb

        if txt:
            r2 = p.add_run()
            r2.text = txt
            r2.font.size = Pt(lvl_pt)
            if font_name:
                r2.font.name = font_name
            if color_rgb:
                r2.font.color.rgb = color_rgb

    return {"written": len(items), "font_pt": chosen_pt, "tight_fit": tight}


def write_single_text(
    text_frame: Any,
    text: str,
    box_w_in: float,
    box_h_in: float,
    preferred_pt: float,
    min_pt: float,
    bold: bool = False,
    preserve_style: dict[str, Any] | None = None,
) -> bool:
    base_pref = (preserve_style or {}).get("font_size_pt") or preferred_pt
    chosen_pt, tight = choose_fitted_font_pt([("", text, 0)], box_w_in, box_h_in, base_pref, min_pt, 2.0)
    text_frame.clear()
    text_frame.word_wrap = True
    p = text_frame.paragraphs[0]
    r = p.add_run()
    r.text = text
    r.font.size = Pt(chosen_pt)
    if bold:
        r.font.bold = True
    font_name = (preserve_style or {}).get("font_name")
    color_rgb = (preserve_style or {}).get("color_rgb")
    if font_name:
        r.font.name = font_name
    if color_rgb:
        r.font.color.rgb = color_rgb
    return tight


def get_image_size_px(img_path: Path) -> tuple[int, int] | None:
    if not has_python_pkg("PIL"):
        return None
    try:
        from PIL import Image

        with Image.open(img_path) as im:
            return im.size
    except Exception:
        return None


def insert_figure_in_box(
    slide: Any,
    fig_spec: dict[str, Any],
    box_in: list[float],
    exceptions: list[dict[str, Any]],
    slide_id: str,
    search_roots: list[Path],
) -> bool:
    raw_path = str(fig_spec.get("path") or "").strip()
    if not raw_path:
        exceptions.append(
            {
                "category": "missing_figure",
                "severity": "warning",
                "slide_id": slide_id,
                "message": f"Slide {slide_id} declared a figure without a file path; skipped instead of fabricating a placeholder.",
                "mitigation": "Documented in exceptions and speaker notes.",
            }
        )
        return False

    img_path = Path(raw_path)
    if not img_path.exists():
        for root in search_roots:
            cand = (root / raw_path).resolve()
            if cand.exists():
                img_path = cand
                break
    if not img_path.exists():
        exceptions.append(
            {
                "category": "missing_figure",
                "severity": "warning",
                "slide_id": slide_id,
                "message": f"Figure file not found: {raw_path}; skipped without fabricating placeholder.",
                "mitigation": "Verify path against evidence_index.json.",
            }
        )
        return False

    left, top, width, height = box_in
    caption = str(fig_spec.get("caption") or "").strip()
    cap_h = 0.58 if caption else 0.0
    img_zone_h = max(0.8, height - cap_h - (0.08 if caption else 0.0))

    px = get_image_size_px(img_path)
    if px and px[0] > 0 and px[1] > 0:
        img_ar = px[0] / px[1]
        box_ar = width / img_zone_h
        if img_ar > box_ar:
            disp_w = width
            disp_h = width / img_ar
        else:
            disp_h = img_zone_h
            disp_w = img_zone_h * img_ar
        disp_l = left + (width - disp_w) / 2.0
        disp_t = top + (img_zone_h - disp_h) / 2.0
        slide.shapes.add_picture(
            str(img_path),
            Inches(disp_l),
            Inches(disp_t),
            width=Inches(disp_w),
            height=Inches(disp_h),
        )
        cap_top = disp_t + disp_h + 0.06
    else:
        pic = slide.shapes.add_picture(str(img_path), Inches(left), Inches(top), width=Inches(width))
        if emu_to_in(pic.height) > img_zone_h:
            scale = img_zone_h / emu_to_in(pic.height)
            pic.height = Inches(img_zone_h)
            pic.width = Inches(emu_to_in(pic.width) * scale)
        cap_top = top + emu_to_in(pic.height) + 0.06

    if caption:
        tb = slide.shapes.add_textbox(Inches(left), Inches(cap_top), Inches(width), Inches(cap_h))
        tf = tb.text_frame
        tf.word_wrap = True
        tf.margin_left = Inches(0.04)
        tf.margin_right = Inches(0.04)
        tf.margin_top = Inches(0.02)
        tf.margin_bottom = Inches(0.02)
        p = tf.paragraphs[0]
        p.alignment = PP_ALIGN.CENTER
        r = p.add_run()
        r.text = caption
        r.font.size = Pt(10.5)
        r.font.italic = True
        r.font.color.rgb = RGBColor(85, 95, 110)

    return True


def insert_table_in_box(
    slide: Any,
    tbl_spec: dict[str, Any],
    box_in: list[float],
    accent_rgb: RGBColor,
) -> bool:
    headers = [str(h) for h in tbl_spec.get("headers") or []]
    rows = [[str(c) for c in r] for r in tbl_spec.get("rows") or []]
    if not headers and not rows:
        return False

    n_cols = max(len(headers), max((len(r) for r in rows), default=0))
    if n_cols == 0:
        return False
    all_rows: list[list[str]] = []
    if headers:
        all_rows.append(headers + [""] * (n_cols - len(headers)))
    for r in rows:
        all_rows.append(r + [""] * (n_cols - len(r)))
    n_rows = len(all_rows)

    left, top, width, height = box_in
    caption = str(tbl_spec.get("caption") or "").strip()
    cap_h = 0.48 if caption else 0.0
    avail_tbl_h = max(1.2, height - cap_h - (0.14 if caption else 0.0))

    # Explicit per-row height keeps PowerPoint/LibreOffice rendered height deterministic
    row_h_in = min(0.58, max(0.36, avail_tbl_h / max(1, n_rows)))
    actual_tbl_h = round(row_h_in * n_rows, 3)
    cell_font_pt = 12.0 if row_h_in >= 0.42 and n_cols <= 5 else (10.5 if row_h_in >= 0.36 else 9.5)

    shape = slide.shapes.add_table(n_rows, n_cols, Inches(left), Inches(top), Inches(width), Inches(actual_tbl_h))
    tbl = shape.table
    for c_idx in range(n_cols):
        tbl.columns[c_idx].width = Inches(width / n_cols)
    for r_idx in range(n_rows):
        tbl.rows[r_idx].height = Inches(row_h_in)

    for r_idx, row_vals in enumerate(all_rows):
        is_header = bool(headers) and r_idx == 0
        for c_idx, val in enumerate(row_vals):
            cell = tbl.cell(r_idx, c_idx)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.margin_left = Inches(0.06)
            cell.margin_right = Inches(0.06)
            cell.margin_top = Inches(0.03)
            cell.margin_bottom = Inches(0.03)
            cell.fill.solid()
            if is_header:
                cell.fill.fore_color.rgb = accent_rgb
            elif r_idx % 2 == 1:
                cell.fill.fore_color.rgb = RGBColor(246, 248, 252)
            else:
                cell.fill.fore_color.rgb = RGBColor(255, 255, 255)

            tf = cell.text_frame
            tf.word_wrap = True
            p = tf.paragraphs[0]
            p.alignment = PP_ALIGN.LEFT if c_idx == 0 else PP_ALIGN.CENTER
            r = p.add_run()
            r.text = val
            r.font.size = Pt(cell_font_pt)
            if is_header:
                r.font.bold = True
                r.font.color.rgb = RGBColor(255, 255, 255)
            else:
                r.font.color.rgb = RGBColor(32, 38, 46)

    if caption:
        cap_top = top + actual_tbl_h + 0.12
        tb = slide.shapes.add_textbox(Inches(left), Inches(cap_top), Inches(width), Inches(cap_h))
        tf = tb.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        p.alignment = PP_ALIGN.CENTER
        r = p.add_run()
        r.text = caption
        r.font.size = Pt(10.0)
        r.font.italic = True
        r.font.color.rgb = RGBColor(85, 95, 110)

    return True


def add_callout_banner(
    slide: Any,
    text: str,
    slide_w_in: float,
    slide_h_in: float,
    accent_rgb: RGBColor,
) -> None:
    margin_x = 0.6
    box_h = 0.48
    top = slide_h_in - 0.92
    box_w = slide_w_in - 2 * margin_x
    rect = slide.shapes.add_shape(
        MSO_SHAPE.ROUNDED_RECTANGLE,
        Inches(margin_x),
        Inches(top),
        Inches(box_w),
        Inches(box_h),
    )
    rect.fill.solid()
    rect.fill.fore_color.rgb = RGBColor(238, 244, 252)
    rect.line.color.rgb = accent_rgb
    rect.line.width = Pt(1.0)
    tf = rect.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf.margin_left = Inches(0.14)
    tf.margin_right = Inches(0.14)
    tf.margin_top = Inches(0.04)
    tf.margin_bottom = Inches(0.04)
    p = tf.paragraphs[0]
    r = p.add_run()
    r.text = text
    r.font.size = Pt(11.5)
    r.font.bold = True
    r.font.color.rgb = RGBColor(28, 45, 72)


def prune_unused_placeholders(slide: Any, used_shape_ids: set[int]) -> None:
    """Remove untouched empty content/subtitle/picture placeholders cleanly from XML."""
    for sh in list(slide.shapes):
        if not sh.is_placeholder:
            continue
        if sh.shape_id in used_shape_ids:
            continue
        try:
            ph_type = sh.placeholder_format.type
        except Exception:
            continue
        if ph_type in CHROME_PLACEHOLDER_TYPES:
            continue
        if sh.has_text_frame and sh.text_frame.text.strip():
            continue
        if sh.shape_type == 13 or sh.has_table:
            continue
        sp = sh._element
        parent = sp.getparent()
        if parent is not None:
            parent.remove(sp)


def populate_new_slide(
    prs: Presentation,
    slide: Any,
    spec: dict[str, Any],
    accent_rgb: RGBColor,
    exceptions: list[dict[str, Any]],
    search_roots: list[Path],
) -> None:
    slide_id = str(spec.get("slide_id") or "S??")
    slide_w = emu_to_in(prs.slide_width)
    slide_h = emu_to_in(prs.slide_height)
    used_ids: set[int] = set()

    # Categorize placeholders on this slide
    title_ph = None
    subtitle_ph = None
    content_phs: list[Any] = []
    picture_phs: list[Any] = []
    for ph in slide.placeholders:
        try:
            pt = ph.placeholder_format.type
        except Exception:
            continue
        if pt in TITLE_PLACEHOLDER_TYPES and title_ph is None:
            title_ph = ph
        elif pt == PP_PLACEHOLDER.SUBTITLE and subtitle_ph is None:
            subtitle_ph = ph
        elif pt in CONTENT_PLACEHOLDER_TYPES:
            content_phs.append(ph)
        elif pt == PP_PLACEHOLDER.PICTURE:
            picture_phs.append(ph)
    content_phs.sort(key=lambda s: (s.left, s.top))

    has_callout = bool(spec.get("callout"))
    bottom_reserve = 1.05 if has_callout else 0.55
    content_top = 1.45
    content_h = max(2.2, slide_h - content_top - bottom_reserve)

    # 1. Title
    title_text = str(spec.get("title") or "").strip()
    if title_text:
        if title_ph is not None:
            used_ids.add(title_ph.shape_id)
            pref_pt = 32.0 if str(spec.get("narrative_role") or "").lower() in ("title", "cover") else 24.0
            write_single_text(
                title_ph.text_frame,
                title_text,
                emu_to_in(title_ph.width),
                emu_to_in(title_ph.height),
                preferred_pt=pref_pt,
                min_pt=18.0,
                bold=True,
                preserve_style=capture_existing_text_style(title_ph.text_frame),
            )
        else:
            tb = slide.shapes.add_textbox(Inches(0.6), Inches(0.4), Inches(slide_w - 1.2), Inches(0.85))
            used_ids.add(tb.shape_id)
            write_single_text(tb.text_frame, title_text, slide_w - 1.2, 0.85, 24.0, 18.0, bold=True)
            exceptions.append(
                {
                    "category": "slot_fallback",
                    "severity": "info",
                    "slide_id": slide_id,
                    "message": "Layout lacked a title placeholder; added safe-margin native textbox.",
                    "mitigation": "Kept within master slide margins.",
                }
            )

    # 2. Subtitle
    subtitle_text = str(spec.get("subtitle") or "").strip()
    if subtitle_text:
        if subtitle_ph is not None:
            used_ids.add(subtitle_ph.shape_id)
            write_single_text(
                subtitle_ph.text_frame,
                subtitle_text,
                emu_to_in(subtitle_ph.width),
                emu_to_in(subtitle_ph.height),
                preferred_pt=16.0,
                min_pt=12.0,
                preserve_style=capture_existing_text_style(subtitle_ph.text_frame),
            )
        elif str(spec.get("narrative_role") or "").lower() in ("title", "cover"):
            tb = slide.shapes.add_textbox(Inches(0.8), Inches(slide_h * 0.52), Inches(slide_w - 1.6), Inches(1.2))
            used_ids.add(tb.shape_id)
            write_single_text(tb.text_frame, subtitle_text, slide_w - 1.6, 1.2, 16.0, 12.0)

    bullets = spec.get("bullets") or []
    right_bullets = spec.get("right_bullets") or []
    fig_spec = spec.get("figure")
    tbl_spec = spec.get("table")
    has_visual = bool(fig_spec or tbl_spec)
    has_two_zones = bool(bullets and (right_bullets or has_visual))

    # 3. Main bullets
    if bullets:
        if content_phs:
            ph = content_phs[0]
            used_ids.add(ph.shape_id)
            orig_l, orig_t, orig_w, orig_h = ph.left, ph.top, ph.width, ph.height
            new_w, new_h = orig_w, orig_h
            # If template only has 1 wide content placeholder AND we also need a right-side visual/column, shrink placeholder width cleanly
            if has_two_zones and len(content_phs) == 1 and not picture_phs:
                full_w = emu_to_in(orig_w)
                if full_w > slide_w * 0.58:
                    new_w = Inches(round(full_w * 0.48, 3))
            if has_callout and (emu_to_in(orig_t) + emu_to_in(orig_h)) > (slide_h - 1.0):
                new_h = Inches(max(1.8, (slide_h - 1.04) - emu_to_in(orig_t)))
            if new_w != orig_w or new_h != orig_h:
                # Write all four coordinates explicitly so OOXML xfrm preserves inherited left/top
                ph.left, ph.top, ph.width, ph.height = orig_l, orig_t, new_w, new_h

            res = write_bullets_to_frame(
                ph.text_frame,
                bullets,
                emu_to_in(ph.width),
                emu_to_in(ph.height),
                preferred_pt=16.0,
                min_pt=12.0,
                preserve_style=capture_existing_text_style(ph.text_frame),
            )
            if res["tight_fit"]:
                exceptions.append(
                    {
                        "category": "tight_text_fit",
                        "severity": "warning",
                        "slide_id": slide_id,
                        "message": "Body bullets approached placeholder height even at 12pt; consider tightening copy.",
                        "mitigation": "Auto-fitted to minimum readable 12pt.",
                    }
                )
        else:
            box_w = (slide_w - 1.5) * 0.48 if has_two_zones else (slide_w - 1.2)
            tb = slide.shapes.add_textbox(Inches(0.6), Inches(content_top), Inches(box_w), Inches(content_h))
            used_ids.add(tb.shape_id)
            write_bullets_to_frame(tb.text_frame, bullets, box_w, content_h, preferred_pt=15.5, min_pt=12.0)

    # 4. Right column bullets
    if right_bullets:
        if len(content_phs) >= 2:
            ph2 = content_phs[1]
            used_ids.add(ph2.shape_id)
            if has_callout and (emu_to_in(ph2.top) + emu_to_in(ph2.height)) > (slide_h - 1.0):
                ol2, ot2, ow2, _ = ph2.left, ph2.top, ph2.width, ph2.height
                ph2.left, ph2.top, ph2.width, ph2.height = ol2, ot2, ow2, Inches(max(1.8, (slide_h - 1.04) - emu_to_in(ot2)))
            write_bullets_to_frame(
                ph2.text_frame,
                right_bullets,
                emu_to_in(ph2.width),
                emu_to_in(ph2.height),
                preferred_pt=16.0,
                min_pt=12.0,
                preserve_style=capture_existing_text_style(ph2.text_frame),
            )
        else:
            left_x = 0.6 + (slide_w - 1.5) * 0.51
            box_w = (slide_w - 1.5) * 0.49
            tb = slide.shapes.add_textbox(Inches(left_x), Inches(content_top), Inches(box_w), Inches(content_h))
            used_ids.add(tb.shape_id)
            write_bullets_to_frame(tb.text_frame, right_bullets, box_w, content_h, preferred_pt=15.5, min_pt=12.0)

    # Helper to compute visual zone box
    def resolve_visual_box(custom_box: Any) -> list[float]:
        if isinstance(custom_box, list) and len(custom_box) == 4:
            return [float(x) for x in custom_box]
        if picture_phs:
            ph = picture_phs[0]
            w, h = emu_to_in(ph.width), emu_to_in(ph.height)
            if w > 1.0 and h > 1.0:
                if has_callout and (emu_to_in(ph.top) + h) > (slide_h - 1.0):
                    h = max(1.6, (slide_h - 1.04) - emu_to_in(ph.top))
                return [emu_to_in(ph.left), emu_to_in(ph.top), w, h]
        if bullets and len(content_phs) >= 2 and not right_bullets:
            ph2 = content_phs[1]
            w, h = emu_to_in(ph2.width), emu_to_in(ph2.height)
            if w > 1.0 and h > 1.0:
                if has_callout and (emu_to_in(ph2.top) + h) > (slide_h - 1.0):
                    h = max(1.6, (slide_h - 1.04) - emu_to_in(ph2.top))
                return [emu_to_in(ph2.left), emu_to_in(ph2.top), w, h]
        if bullets:
            left_x = 0.6 + (slide_w - 1.5) * 0.51
            box_w = (slide_w - 1.5) * 0.49
            return [round(left_x, 3), content_top, round(box_w, 3), round(content_h, 3)]
        if content_phs and not bullets:
            ph = content_phs[0]
            w, h = emu_to_in(ph.width), emu_to_in(ph.height)
            if w > 1.0 and h > 1.0:
                if has_callout and (emu_to_in(ph.top) + h) > (slide_h - 1.0):
                    h = max(1.8, (slide_h - 1.04) - emu_to_in(ph.top))
                return [emu_to_in(ph.left), emu_to_in(ph.top), w, h]
        return [0.65, content_top, round(slide_w - 1.3, 3), round(content_h, 3)]

    # 5. Figure
    if isinstance(fig_spec, dict):
        vbox = resolve_visual_box(fig_spec.get("box_in"))
        insert_figure_in_box(slide, fig_spec, vbox, exceptions, slide_id, search_roots)

    # 6. Table
    if isinstance(tbl_spec, dict):
        tbox = resolve_visual_box(tbl_spec.get("box_in"))
        if isinstance(fig_spec, dict) and not tbl_spec.get("box_in"):
            # Place table below figure or in second half if both exist on same slide
            tbox = [0.6, round(content_top + content_h * 0.52, 3), round(slide_w - 1.2, 3), round(content_h * 0.46, 3)]
        insert_table_in_box(slide, tbl_spec, tbox, accent_rgb)

    # 7. Callout banner
    if has_callout:
        add_callout_banner(slide, str(spec["callout"]).strip(), slide_w, slide_h, accent_rgb)

    # 8. Speaker notes
    notes_text = str(spec.get("speaker_notes") or "").strip()
    if notes_text:
        slide.notes_slide.notes_text_frame.text = notes_text

    # 9. Clean up untouched empty placeholders so no "Click to add text" leaks out
    prune_unused_placeholders(slide, used_ids)


def apply_targeted_edit_to_slide(
    prs: Presentation,
    slide: Any,
    spec: dict[str, Any],
    accent_rgb: RGBColor,
    exceptions: list[dict[str, Any]],
    search_roots: list[Path],
) -> None:
    """Non-destructively update only the requested slots on an existing slide."""
    slide_id = str(spec.get("slide_id") or "S??")
    slide_w = emu_to_in(prs.slide_width)
    slide_h = emu_to_in(prs.slide_height)

    # 1. Explicit slot_edits (highest precision)
    for se in spec.get("slot_edits") or []:
        target_sh = None
        if "placeholder_idx" in se and se["placeholder_idx"] is not None:
            for sh in slide.shapes:
                if sh.is_placeholder and sh.placeholder_format.idx == int(se["placeholder_idx"]):
                    target_sh = sh
                    break
        if target_sh is None and se.get("shape_name"):
            for sh in slide.shapes:
                if sh.name == se["shape_name"]:
                    target_sh = sh
                    break
        if target_sh is not None and target_sh.has_text_frame:
            st = capture_existing_text_style(target_sh.text_frame)
            if se.get("bullets"):
                write_bullets_to_frame(
                    target_sh.text_frame,
                    se["bullets"],
                    emu_to_in(target_sh.width),
                    emu_to_in(target_sh.height),
                    preserve_style=st,
                )
            elif "text" in se:
                write_single_text(
                    target_sh.text_frame,
                    str(se["text"]),
                    emu_to_in(target_sh.width),
                    emu_to_in(target_sh.height),
                    preferred_pt=st.get("font_size_pt") or 16.0,
                    min_pt=11.0,
                    preserve_style=st,
                )

    # 2. Title update
    if spec.get("title"):
        t_sh = slide.shapes.title
        if t_sh is None:
            for sh in slide.shapes:
                if sh.is_placeholder and sh.placeholder_format.idx == 0:
                    t_sh = sh
                    break
        if t_sh is not None and t_sh.has_text_frame:
            st = capture_existing_text_style(t_sh.text_frame)
            write_single_text(
                t_sh.text_frame,
                str(spec["title"]),
                emu_to_in(t_sh.width),
                emu_to_in(t_sh.height),
                preferred_pt=st.get("font_size_pt") or 24.0,
                min_pt=18.0,
                bold=True,
                preserve_style=st,
            )

    # 3. Body bullets update
    if spec.get("bullets"):
        body_sh = None
        for sh in slide.shapes:
            if sh == slide.shapes.title:
                continue
            if sh.is_placeholder:
                try:
                    if sh.placeholder_format.type in CONTENT_PLACEHOLDER_TYPES:
                        body_sh = sh
                        break
                except Exception:
                    pass
        if body_sh is None:
            # Pick the largest non-title text shape
            candidates = [s for s in slide.shapes if s.has_text_frame and s != slide.shapes.title]
            if candidates:
                body_sh = max(candidates, key=lambda s: s.width * s.height)
        if body_sh is not None:
            st = capture_existing_text_style(body_sh.text_frame)
            write_bullets_to_frame(
                body_sh.text_frame,
                spec["bullets"],
                emu_to_in(body_sh.width),
                emu_to_in(body_sh.height),
                preferred_pt=st.get("font_size_pt") or 16.0,
                min_pt=12.0,
                preserve_style=st,
            )

    # 4. Figure replacement / insertion
    if isinstance(spec.get("figure"), dict):
        fig = spec["figure"]
        box_in = fig.get("box_in")
        if not box_in:
            # Reuse existing picture bbox if replacing a picture
            old_pics = [s for s in slide.shapes if s.shape_type == 13]
            if old_pics:
                op = old_pics[0]
                box_in = [emu_to_in(op.left), emu_to_in(op.top), emu_to_in(op.width), emu_to_in(op.height)]
                sp = op._element
                if sp.getparent() is not None:
                    sp.getparent().remove(sp)
            else:
                box_in = [round(slide_w * 0.52, 3), 1.45, round(slide_w * 0.43, 3), round(slide_h - 2.1, 3)]
        insert_figure_in_box(slide, fig, box_in, exceptions, slide_id, search_roots)

    # 5. Table insertion
    if isinstance(spec.get("table"), dict):
        tbl = spec["table"]
        tbox = tbl.get("box_in") or [0.65, 1.55, round(slide_w - 1.3, 3), round(slide_h - 2.3, 3)]
        insert_table_in_box(slide, tbl, tbox, accent_rgb)

    # 6. Callout
    if spec.get("callout"):
        add_callout_banner(slide, str(spec["callout"]), slide_w, slide_h, accent_rgb)

    # 7. Speaker notes
    if "speaker_notes" in spec and spec["speaker_notes"] is not None:
        slide.notes_slide.notes_text_frame.text = str(spec["speaker_notes"])


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate, non-destructively edit, or adapt academic PPTX.")
    parser.add_argument("--spec", help="Path to deck_spec.json.")
    parser.add_argument("--profile", default="/app/work/case_profile.json", help="Path to case_profile.json.")
    parser.add_argument("--out-pptx", default="/app/output/presentation.pptx", help="Output editable PPTX path.")
    parser.add_argument("--work-dir", default="/app/work", help="Working directory for snapshots and diff_log.json.")
    parser.add_argument("--rollback", default=None, help="Restore a previously saved snapshot PPTX to --out-pptx.")
    args = parser.parse_args()

    out_pptx = Path(args.out_pptx)
    work_dir = ensure_dir(Path(args.work_dir))
    snap_dir = ensure_dir(work_dir / "snapshots")

    if args.rollback:
        snap = Path(args.rollback)
        if not snap.exists():
            print(f"[build_or_edit_deck] ERROR: rollback snapshot not found: {snap}", file=sys.stderr)
            return 2
        ensure_dir(out_pptx.parent)
        shutil.copy2(snap, out_pptx)
        print(f"[build_or_edit_deck] rolled_back={snap.as_posix()} -> {out_pptx.as_posix()}")
        return 0

    if not args.spec:
        print("[build_or_edit_deck] ERROR: --spec is required unless --rollback is used.", file=sys.stderr)
        return 2

    spec = read_json(Path(args.spec))
    profile = read_json(Path(args.profile)) if Path(args.profile).exists() else {}

    mode = str(spec.get("mode") or profile.get("mode") or "generate").lower()
    template_path_str = spec.get("template_path") or profile.get("template_path")
    starting_path_str = spec.get("starting_deck_path") or profile.get("starting_deck_path")

    template_path = Path(template_path_str) if template_path_str else None
    starting_path = Path(starting_path_str) if starting_path_str else None

    search_roots: list[Path] = [Path(args.spec).resolve().parent, work_dir, work_dir / "extracted_figures"]
    if profile.get("input_dir"):
        inp = Path(profile["input_dir"])
        search_roots.extend([inp, inp / "artifacts", inp / "figures"])

    theme_colors = ((profile.get("template_info") or {}).get("theme") or {}).get("colors") or {}
    accent_rgb = parse_hex_color(theme_colors.get("accent1") or theme_colors.get("dk2"), (31, 78, 121))

    exceptions: list[dict[str, Any]] = list(spec.get("exceptions") or [])
    diff_entries: list[dict[str, Any]] = []
    snapshot_saved: str | None = None
    master_preserved = True

    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

    # Capture starting deck baseline if present
    starting_before_map: dict[int, dict[str, Any]] = {}
    if starting_path and starting_path.exists():
        snap_file = snap_dir / f"pre_{mode}_{ts}.pptx"
        shutil.copy2(starting_path, snap_file)
        snapshot_saved = snap_file.as_posix()
        orig_prs = Presentation(str(starting_path))
        for idx, sl in enumerate(orig_prs.slides, start=1):
            starting_before_map[idx] = capture_slide_snapshot(sl, idx)

    if mode == "edit" and starting_path and starting_path.exists():
        prs = Presentation(str(starting_path))
        orig_sld_ids = list(prs.slides._sldIdLst)
        orig_slides_by_1idx = {i + 1: prs.slides[i] for i in range(len(prs.slides))}
        orig_sld_el_by_1idx = {i + 1: orig_sld_ids[i] for i in range(len(orig_sld_ids))}

        desired_order_els: list[Any] = []
        kept_or_edited_1idxs: set[int] = set()

        for sl_spec in spec.get("slides") or []:
            action = str(sl_spec.get("action") or "keep").lower()
            src_idx = sl_spec.get("source_slide_index")
            sid = str(sl_spec.get("slide_id") or f"S{len(diff_entries) + 1:02d}")
            reason = str(sl_spec.get("edit_reason") or "")

            if action == "delete" and isinstance(src_idx, int) and src_idx in orig_slides_by_1idx:
                diff_entries.append(
                    {
                        "slide_id": sid,
                        "action": "delete",
                        "source_slide_index": src_idx,
                        "output_slide_number": None,
                        "before": starting_before_map.get(src_idx),
                        "after": None,
                        "reason": reason or "Deleted per deck spec.",
                    }
                )
                continue

            if action == "keep" and isinstance(src_idx, int) and src_idx in orig_slides_by_1idx:
                kept_or_edited_1idxs.add(src_idx)
                desired_order_els.append(orig_sld_el_by_1idx[src_idx])
                snap_obj = starting_before_map.get(src_idx)
                diff_entries.append(
                    {
                        "slide_id": sid,
                        "action": "keep",
                        "source_slide_index": src_idx,
                        "output_slide_number": len(desired_order_els),
                        "before": snap_obj,
                        "after": snap_obj,
                        "unchanged": True,
                        "reason": reason or "Preserved verbatim without touching XML.",
                    }
                )
                continue

            if action == "edit" and isinstance(src_idx, int) and src_idx in orig_slides_by_1idx:
                kept_or_edited_1idxs.add(src_idx)
                slide_obj = orig_slides_by_1idx[src_idx]
                apply_targeted_edit_to_slide(prs, slide_obj, sl_spec, accent_rgb, exceptions, search_roots)
                desired_order_els.append(orig_sld_el_by_1idx[src_idx])
                after_snap = capture_slide_snapshot(slide_obj, len(desired_order_els))
                diff_entries.append(
                    {
                        "slide_id": sid,
                        "action": "edit",
                        "source_slide_index": src_idx,
                        "output_slide_number": len(desired_order_els),
                        "before": starting_before_map.get(src_idx),
                        "after": after_snap,
                        "unchanged": False,
                        "reason": reason or "Targeted slot edit.",
                    }
                )
                continue

            if action in ("add", "create"):
                layout = choose_layout(prs, sl_spec)
                new_slide = prs.slides.add_slide(layout)
                populate_new_slide(prs, new_slide, sl_spec, accent_rgb, exceptions, search_roots)
                new_el = prs.slides._sldIdLst[-1]
                desired_order_els.append(new_el)
                after_snap = capture_slide_snapshot(new_slide, len(desired_order_els))
                diff_entries.append(
                    {
                        "slide_id": sid,
                        "action": "add",
                        "source_slide_index": None,
                        "output_slide_number": len(desired_order_els),
                        "before": None,
                        "after": after_snap,
                        "unchanged": False,
                        "reason": reason or "Added new slide inheriting deck master layout.",
                    }
                )

        # Remove any original slides that were deleted or omitted from desired order
        sld_id_lst = prs.slides._sldIdLst
        keep_el_set = set(desired_order_els)
        for el in list(sld_id_lst):
            if el not in keep_el_set:
                prs.part.drop_rel(el.rId)
                sld_id_lst.remove(el)

        # Reorder remaining slides cleanly without modifying slide XML
        for el in desired_order_els:
            sld_id_lst.remove(el)
            sld_id_lst.append(el)

    else:
        # generate or adapt mode
        if template_path and template_path.exists():
            prs = Presentation(str(template_path))
            clear_all_slides(prs)
            master_preserved = True
        elif starting_path and starting_path.exists():
            prs = Presentation(str(starting_path))
            clear_all_slides(prs)
            master_preserved = True
            exceptions.append(
                {
                    "category": "template_fallback",
                    "severity": "info",
                    "slide_id": "DECK",
                    "message": "target-template.pptx was not provided; inherited master from starting-deck.pptx.",
                    "mitigation": "Preserved starting deck master and layouts.",
                }
            )
        else:
            prs = Presentation()
            prs.slide_width = Inches(13.333)
            prs.slide_height = Inches(7.5)
            master_preserved = False
            exceptions.append(
                {
                    "category": "missing_template",
                    "severity": "warning",
                    "slide_id": "DECK",
                    "message": "No target-template.pptx found; fell back to standard 16:9 Presentation.",
                    "mitigation": "Documented honestly in exceptions.",
                }
            )

        out_num = 0
        for sl_spec in spec.get("slides") or []:
            action = str(sl_spec.get("action") or "create").lower()
            sid = str(sl_spec.get("slide_id") or f"S{out_num + 1:02d}")
            src_idx = sl_spec.get("source_slide_index")
            if action == "delete":
                diff_entries.append(
                    {
                        "slide_id": sid,
                        "action": "delete",
                        "source_slide_index": src_idx,
                        "output_slide_number": None,
                        "before": starting_before_map.get(src_idx) if isinstance(src_idx, int) else None,
                        "after": None,
                        "reason": str(sl_spec.get("edit_reason") or "Excluded during adaptation."),
                    }
                )
                continue

            layout = choose_layout(prs, sl_spec)
            new_slide = prs.slides.add_slide(layout)
            out_num += 1
            populate_new_slide(prs, new_slide, sl_spec, accent_rgb, exceptions, search_roots)
            after_snap = capture_slide_snapshot(new_slide, out_num)
            diff_entries.append(
                {
                    "slide_id": sid,
                    "action": "adapt" if mode == "adapt" and src_idx else action,
                    "source_slide_index": src_idx,
                    "output_slide_number": out_num,
                    "before": starting_before_map.get(src_idx) if isinstance(src_idx, int) else None,
                    "after": after_snap,
                    "unchanged": False,
                    "reason": str(sl_spec.get("edit_reason") or f"{mode} slide"),
                }
            )

    ensure_dir(out_pptx.parent)
    prs.save(str(out_pptx))

    diff_log = {
        "case_id": spec.get("case_id") or profile.get("case_id") or "UNKNOWN_CASE",
        "mode": mode,
        "timestamp": ts,
        "change_summary": spec.get("change_summary") or "",
        "template_used": template_path.as_posix() if template_path and template_path.exists() else None,
        "starting_deck_used": starting_path.as_posix() if starting_path and starting_path.exists() else None,
        "snapshot_before_edit": snapshot_saved,
        "baseline_snapshot": profile.get("baseline_snapshot_path"),
        "output_pptx": out_pptx.as_posix(),
        "output_sha256": sha256_file(out_pptx),
        "output_slide_count": len(prs.slides),
        "master_preserved": master_preserved,
        "slide_diffs": diff_entries,
        "build_exceptions": exceptions,
    }
    diff_path = work_dir / "diff_log.json"
    atomic_write_json(diff_path, diff_log)

    print(
        f"[build_or_edit_deck] mode={mode} slides={len(prs.slides)} "
        f"master_preserved={master_preserved} exceptions={len(exceptions)} "
        f"out={out_pptx.as_posix()}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
