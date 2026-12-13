#!/usr/bin/env python3
"""Build or edit an editable academic PPTX strictly inheriting a real PPTX template or starting deck."""

from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path
from typing import Any

from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import PP_PLACEHOLDER
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.util import Inches, Pt

EMU_PER_INCH = 914400.0

TITLE_TYPES = {PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE}
CONTENT_TYPES = {PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT, PP_PLACEHOLDER.PICTURE}


def safe_set_box(shp: Any, left: int | None = None, top: int | None = None, width: int | None = None, height: int | None = None) -> None:
    """Safely resize/move a python-pptx placeholder without zeroing inherited layout xfrm coordinates."""
    ol, ot, ow, oh = shp.left, shp.top, shp.width, shp.height
    shp.left = ol if left is None else int(left)
    shp.top = ot if top is None else int(top)
    shp.width = ow if width is None else int(width)
    shp.height = oh if height is None else int(height)


def parse_hex_color(hex_str: str | None, fallback: tuple[int, int, int]) -> RGBColor:
    if hex_str and isinstance(hex_str, str):
        s = hex_str.strip().lstrip("#")
        if re.fullmatch(r"[0-9A-Fa-f]{6}", s):
            return RGBColor(int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    return RGBColor(*fallback)


def extract_theme_colors(prs: Presentation) -> dict[str, str]:
    colors: dict[str, str] = {}
    try:
        ns_a = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
        for master in prs.slide_masters:
            for rel in master.part.rels.values():
                if "theme" in str(rel.reltype).lower():
                    from lxml import etree
                    root = etree.fromstring(rel.target_part.blob)
                    clr_scheme = root.find(f".//{ns_a}clrScheme")
                    if clr_scheme is not None:
                        for child in clr_scheme:
                            tag = child.tag.split("}")[-1]
                            srgb = child.find(f"{ns_a}srgbClr")
                            sys_clr = child.find(f"{ns_a}sysClr")
                            if srgb is not None and srgb.get("val"):
                                colors[tag] = "#" + srgb.get("val")
                            elif sys_clr is not None and sys_clr.get("lastClr"):
                                colors[tag] = "#" + sys_clr.get("lastClr")
                    break
    except Exception:
        pass
    return colors


def delete_slide_by_index(prs: Presentation, idx: int) -> None:
    """Safely remove a slide and its package relationship without corrupting OpenXML."""
    sldIdLst = prs.slides._sldIdLst
    sldIds = list(sldIdLst)
    if 0 <= idx < len(sldIds):
        sldId = sldIds[idx]
        rId = sldId.rId
        prs.part.drop_rel(rId)
        sldIdLst.remove(sldId)


def clear_all_slides(prs: Presentation) -> int:
    count = len(prs.slides)
    for i in range(count - 1, -1, -1):
        delete_slide_by_index(prs, i)
    return count


def classify_layout_roles(prs: Presentation) -> dict[str, int]:
    """Map semantic slide roles to best matching layout index in the supplied template."""
    roles: dict[str, int] = {}
    n_layouts = len(prs.slide_layouts)
    if n_layouts == 0:
        return roles

    scored: list[tuple[int, str, list[Any], int]] = []
    for idx, layout in enumerate(prs.slide_layouts):
        ph_types = [ph.placeholder_format.type for ph in layout.placeholders]
        # Count substantial content placeholders (excluding narrow/short subheaders)
        major_content = sum(
            1 for ph in layout.placeholders
            if ph.placeholder_format.type in CONTENT_TYPES and ph.height >= Inches(1.5)
        )
        scored.append((idx, (layout.name or "").lower(), ph_types, major_content))

    def find_first(pred) -> int | None:
        for idx, name, phs, mc in scored:
            if pred(idx, name, phs, mc):
                return idx
        return None

    roles["title"] = (
        find_first(lambda i, n, p, mc: ("title" in n and ("slide" in n or "cover" in n)) or (PP_PLACEHOLDER.CENTER_TITLE in p and PP_PLACEHOLDER.SUBTITLE in p))
        or find_first(lambda i, n, p, mc: PP_PLACEHOLDER.SUBTITLE in p and any(t in TITLE_TYPES for t in p))
        or 0
    )
    roles["section"] = (
        find_first(lambda i, n, p, mc: "section" in n or "divider" in n)
        or roles["title"]
    )
    roles["two_content"] = (
        find_first(lambda i, n, p, mc: ("two" in n or "2" in n) and mc >= 2)
        or find_first(lambda i, n, p, mc: "comparison" in n and mc >= 2)
        or find_first(lambda i, n, p, mc: mc >= 2)
        or min(1, n_layouts - 1)
    )
    roles["content"] = (
        find_first(lambda i, n, p, mc: "title and content" in n and mc >= 1)
        or find_first(lambda i, n, p, mc: any(t in TITLE_TYPES for t in p) and mc == 1 and "vertical" not in n and "caption" not in n)
        or find_first(lambda i, n, p, mc: any(t in TITLE_TYPES for t in p) and mc >= 1 and "vertical" not in n)
        or min(1, n_layouts - 1)
    )
    roles["title_only"] = (
        find_first(lambda i, n, p, mc: "title only" in n)
        or roles["content"]
    )
    roles["blank"] = (
        find_first(lambda i, n, p, mc: "blank" in n or len(p) == 0)
        or roles["content"]
    )
    roles["figure_focus"] = roles["two_content"] if roles["two_content"] != roles["title"] else roles["content"]
    roles["table_focus"] = roles["content"]
    roles["summary"] = roles["content"]
    return roles


def choose_layout_index(prs: Presentation, spec: dict[str, Any], role_map: dict[str, int]) -> int:
    n = len(prs.slide_layouts)
    if isinstance(spec.get("layout_index"), int) and 0 <= spec["layout_index"] < n:
        return spec["layout_index"]
    if isinstance(spec.get("layout_name"), str):
        target = spec["layout_name"].strip().lower()
        for i, l in enumerate(prs.slide_layouts):
            if (l.name or "").strip().lower() == target:
                return i
    role = str(spec.get("role") or spec.get("layout_role") or "content").strip().lower()
    if role in role_map:
        return role_map[role]
    if spec.get("figure") and spec.get("bullets"):
        return role_map.get("two_content", role_map.get("content", 0))
    return role_map.get("content", 0)


def estimate_font_size(
    lines: list[str],
    box_w_in: float,
    box_h_in: float,
    base_pt: float = 16.0,
    min_pt: float = 12.0,
) -> tuple[float, bool]:
    """Estimate readable font size fitting inside (box_w_in, box_h_in); flag if still overflowing."""
    if not lines:
        return base_pt, False
    for pt in [base_pt, base_pt - 1, base_pt - 2, base_pt - 3, base_pt - 4, min_pt]:
        pt = max(pt, min_pt)
        # Conservative char width (handles CJK wide chars ~1.0em and Latin ~0.55em)
        chars_per_line = max(8.0, (box_w_in * 72.0) / (pt * 0.62))
        total_lines = 0
        for ln in lines:
            # Weight CJK chars as 1.6x Latin width
            eff_len = sum(1.6 if ord(ch) > 127 else 1.0 for ch in ln)
            total_lines += max(1, math.ceil(eff_len / chars_per_line))
        est_height_pt = total_lines * (pt * 1.32) + len(lines) * (pt * 0.35)
        if est_height_pt <= box_h_in * 72.0 * 0.94:
            return round(pt, 1), False
    return round(min_pt, 1), True


def apply_font_if_mapped(font_obj: Any, font_map: dict[str, str]) -> None:
    if not font_map:
        return
    cur = font_obj.name
    if cur and cur in font_map:
        font_obj.name = font_map[cur]
    elif not cur and "_default" in font_map:
        font_obj.name = font_map["_default"]


def write_bullets_into_tf(
    tf: Any,
    bullets: list[Any],
    box_w_in: float,
    box_h_in: float,
    font_map: dict[str, str],
    base_pt: float = 15.0,
    min_pt: float = 12.0,
    text_color: RGBColor | None = None,
) -> tuple[float, bool]:
    tf.clear()
    tf.word_wrap = True
    flat_texts: list[str] = []
    parsed_items: list[tuple[int, str, str | None]] = []

    for b in bullets:
        if isinstance(b, str):
            parsed_items.append((0, b.strip(), None))
            flat_texts.append(b.strip())
        elif isinstance(b, dict):
            lvl = int(b.get("level", 0))
            lead = str(b.get("lead", "")).strip() or None
            txt = str(b.get("text", "")).strip()
            parsed_items.append((lvl, txt, lead))
            flat_texts.append(f"{lead}: {txt}" if lead else txt)

    chosen_pt, overflow = estimate_font_size(flat_texts, box_w_in, box_h_in, base_pt=base_pt, min_pt=min_pt)

    for idx, (lvl, txt, lead) in enumerate(parsed_items):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.level = max(0, min(lvl, 2))
        p.space_after = Pt(6 if lvl == 0 else 3)
        pt_here = max(min_pt, chosen_pt - (1.5 if lvl > 0 else 0.0))

        if lead:
            r_lead = p.add_run()
            r_lead.text = lead + " — "
            r_lead.font.bold = True
            r_lead.font.size = Pt(pt_here)
            if text_color:
                r_lead.font.color.rgb = text_color
            apply_font_if_mapped(r_lead.font, font_map)

        r_txt = p.add_run()
        r_txt.text = txt
        r_txt.font.size = Pt(pt_here)
        if text_color:
            r_txt.font.color.rgb = text_color
        apply_font_if_mapped(r_txt.font, font_map)

    return chosen_pt, overflow


def fit_picture_in_box(
    slide: Any,
    img_path: Path,
    left: int,
    top: int,
    width: int,
    height: int,
    caption: str | None,
    font_map: dict[str, str],
    caption_color: RGBColor,
) -> dict[str, Any]:
    """Insert an image preserving exact aspect ratio, centered inside (left, top, width, height) with caption strip."""
    cap_h = int(Inches(0.62 if caption and len(caption) > 58 else (0.42 if caption else 0.0)))
    avail_h = max(int(Inches(0.8)), height - cap_h - int(Inches(0.08)))
    avail_w = max(int(Inches(0.8)), width)

    with Image.open(img_path) as im:
        iw, ih = im.size
    ar = iw / max(ih, 1)
    box_ar = avail_w / max(avail_h, 1)

    if ar >= box_ar:
        pic_w = avail_w
        pic_h = int(pic_w / ar)
    else:
        pic_h = avail_h
        pic_w = int(pic_h * ar)

    pic_left = left + (avail_w - pic_w) // 2
    pic_top = top + (avail_h - pic_h) // 2
    slide.shapes.add_picture(str(img_path), pic_left, pic_top, width=pic_w, height=pic_h)

    if caption:
        cap_top = pic_top + pic_h + int(Inches(0.05))
        tb = slide.shapes.add_textbox(left, cap_top, width, cap_h)
        tf = tb.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        p.alignment = PP_ALIGN.CENTER
        r = p.add_run()
        r.text = caption
        r.font.size = Pt(10.5)
        r.font.italic = True
        r.font.color.rgb = caption_color
        apply_font_if_mapped(r.font, font_map)

    return {
        "image_path": str(img_path),
        "native_px": [iw, ih],
        "placed_in": [round(pic_w / EMU_PER_INCH, 3), round(pic_h / EMU_PER_INCH, 3)],
        "aspect_preserved": True,
    }


def add_native_table(
    slide: Any,
    table_spec: dict[str, Any],
    left: int,
    top: int,
    width: int,
    height: int,
    theme_colors: dict[str, str],
    font_map: dict[str, str],
) -> dict[str, Any]:
    headers = [str(h) for h in table_spec.get("headers", [])]
    rows = [[str(c) for c in r] for r in table_spec.get("rows", [])]
    if not headers and rows:
        headers = rows[0]
        rows = rows[1:]
    ncols = max(len(headers), max((len(r) for r in rows), default=0))
    nrows = (1 if headers else 0) + len(rows)
    if ncols == 0 or nrows == 0:
        return {"inserted": False, "reason": "empty_table"}

    accent = parse_hex_color(theme_colors.get("accent1"), (31, 78, 121))
    dark_txt = parse_hex_color(theme_colors.get("dk1"), (34, 34, 34))
    white = RGBColor(255, 255, 255)
    stripe = RGBColor(242, 245, 249)

    cap_h = int(Inches(0.50 if table_spec.get("caption") and len(str(table_spec.get("caption"))) > 60 else (0.38 if table_spec.get("caption") else 0.0)))
    tbl_h = max(int(Inches(1.0)), min(height - cap_h - int(Inches(0.08)), int(Inches(0.48 * nrows))))
    tbl_shape = slide.shapes.add_table(nrows, ncols, left, top, width, tbl_h)
    tbl = tbl_shape.table

    # Distribute column widths proportionally by max text length
    col_weights = []
    for c in range(ncols):
        vals = ([headers[c]] if c < len(headers) else []) + [r[c] for r in rows if c < len(r)]
        col_weights.append(max(4, min(32, max((len(v) for v in vals), default=6))))
    tot_w = sum(col_weights)
    for c, w_wt in enumerate(col_weights):
        tbl.columns[c].width = int(width * (w_wt / tot_w))

    body_pt = 11.5 if nrows <= 7 and ncols <= 6 else 10.5

    row_cursor = 0
    if headers:
        for c in range(ncols):
            cell = tbl.cell(0, c)
            cell.fill.solid()
            cell.fill.fore_color.rgb = accent
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            tf = cell.text_frame
            tf.word_wrap = True
            p = tf.paragraphs[0]
            p.alignment = PP_ALIGN.LEFT if c == 0 else PP_ALIGN.CENTER
            r = p.add_run()
            r.text = headers[c] if c < len(headers) else ""
            r.font.bold = True
            r.font.size = Pt(body_pt)
            r.font.color.rgb = white
            apply_font_if_mapped(r.font, font_map)
        row_cursor = 1

    for r_idx, row_vals in enumerate(rows):
        for c in range(ncols):
            cell = tbl.cell(row_cursor + r_idx, c)
            if r_idx % 2 == 1:
                cell.fill.solid()
                cell.fill.fore_color.rgb = stripe
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            tf = cell.text_frame
            tf.word_wrap = True
            p = tf.paragraphs[0]
            p.alignment = PP_ALIGN.LEFT if c == 0 else PP_ALIGN.CENTER
            r = p.add_run()
            r.text = row_vals[c] if c < len(row_vals) else ""
            r.font.size = Pt(body_pt)
            r.font.color.rgb = dark_txt
            apply_font_if_mapped(r.font, font_map)

    if table_spec.get("caption"):
        tb = slide.shapes.add_textbox(left, top + tbl_h + int(Inches(0.06)), width, cap_h)
        tf = tb.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        r = p.add_run()
        r.text = str(table_spec["caption"])
        r.font.size = Pt(10.5)
        r.font.italic = True
        r.font.color.rgb = RGBColor(90, 96, 106)
        apply_font_if_mapped(r.font, font_map)

    return {"inserted": True, "rows": nrows, "cols": ncols, "font_pt": body_pt}


def write_speaker_notes(slide: Any, notes_spec: Any) -> str:
    if not notes_spec:
        return ""
    if isinstance(notes_spec, str):
        text = notes_spec.strip()
    elif isinstance(notes_spec, dict):
        parts = []
        for label, key in (
            ("Transition", "transition"),
            ("Key Emphasis", "emphasis"),
            ("Conditions & Limitations", "conditions_or_limitations"),
            ("Q&A Backup Evidence", "qa_backup"),
            ("Timing", "timing"),
        ):
            val = notes_spec.get(key)
            if val:
                parts.append(f"[{label}] {val}")
        for k, v in notes_spec.items():
            if k not in ("transition", "emphasis", "conditions_or_limitations", "qa_backup", "timing") and v:
                parts.append(f"[{k}] {v}")
        text = "\n".join(parts).strip()
    else:
        text = str(notes_spec).strip()

    if text:
        notes_slide = slide.notes_slide
        tf = notes_slide.notes_text_frame
        tf.clear()
        tf.text = text
    return text


def resolve_figure_path(
    fig_spec: dict[str, Any],
    paper_index: dict[str, Any] | None,
) -> tuple[Path | None, str | None, str | None]:
    """Resolve figure image path and verified caption/kind from paper_index or explicit path."""
    explicit = fig_spec.get("image_path")
    if explicit and Path(explicit).exists():
        return Path(explicit), fig_spec.get("caption"), fig_spec.get("visual_kind")

    fig_ref = str(fig_spec.get("figure_id") or fig_spec.get("figure_ref") or "").strip().lower()
    if paper_index and fig_ref:
        for f in paper_index.get("figures", []):
            fid = str(f.get("figure_id", "")).strip().lower()
            fnum = str(f.get("figure_num", "")).strip().lower()
            if fig_ref == fid or fig_ref == fnum or fig_ref.endswith(f" {fnum}"):
                ip = f.get("image_path")
                cap = fig_spec.get("caption") or f"{f['figure_id']} (p.{f['page']}, {f.get('visual_kind', 'figure')}): {f.get('caption', '')[:140]}"
                if ip and Path(ip).exists():
                    return Path(ip), cap, f.get("visual_kind")
                return None, cap, f.get("visual_kind")
    return None, fig_spec.get("caption"), fig_spec.get("visual_kind")


def populate_slide(
    slide: Any,
    spec: dict[str, Any],
    slide_w: int,
    slide_h: int,
    theme_colors: dict[str, str],
    font_map: dict[str, str],
    paper_index: dict[str, Any] | None,
) -> dict[str, Any]:
    warnings: list[str] = []
    adaptations: list[str] = []

    dk_txt = parse_hex_color(theme_colors.get("dk1"), (30, 35, 42))
    muted = RGBColor(95, 103, 114)

    # Identify placeholders on this slide
    title_ph = None
    subtitle_ph = None
    body_phs: list[Any] = []
    footer_ph = None

    for ph in slide.placeholders:
        ptype = ph.placeholder_format.type
        if ptype in TITLE_TYPES and title_ph is None:
            title_ph = ph
        elif ptype == PP_PLACEHOLDER.SUBTITLE and subtitle_ph is None:
            subtitle_ph = ph
        elif ptype in CONTENT_TYPES and ph.height >= Inches(1.5):
            body_phs.append(ph)
        elif ptype == PP_PLACEHOLDER.FOOTER:
            footer_ph = ph

    body_phs.sort(key=lambda s: (s.left, s.top))

    # 1. Title
    title_text = str(spec.get("title") or "").strip()
    if title_text:
        if title_ph is not None and title_ph.has_text_frame:
            tf = title_ph.text_frame
            tf.clear()
            tf.word_wrap = True
            p = tf.paragraphs[0]
            r = p.add_run()
            r.text = title_text
            # Guard long titles against clipping
            if len(title_text) > 72:
                r.font.size = Pt(20)
                adaptations.append("Reduced title font size to 20pt for long claim title (>72 chars)")
            elif len(title_text) > 52:
                r.font.size = Pt(22)
            apply_font_if_mapped(r.font, font_map)
        else:
            tb = slide.shapes.add_textbox(int(Inches(0.6)), int(Inches(0.35)), slide_w - int(Inches(1.2)), int(Inches(0.85)))
            tf = tb.text_frame
            tf.word_wrap = True
            p = tf.paragraphs[0]
            r = p.add_run()
            r.text = title_text
            r.font.bold = True
            r.font.size = Pt(24 if len(title_text) <= 55 else 20)
            r.font.color.rgb = dk_txt
            apply_font_if_mapped(r.font, font_map)
            adaptations.append("Layout lacked title placeholder; added safe top title textbox")

    # 2. Subtitle / metadata (for cover or section slides)
    subtitle_text = str(spec.get("subtitle") or "").strip()
    if subtitle_text:
        if subtitle_ph is not None and subtitle_ph.has_text_frame:
            tf = subtitle_ph.text_frame
            tf.clear()
            tf.word_wrap = True
            p = tf.paragraphs[0]
            r = p.add_run()
            r.text = subtitle_text
            apply_font_if_mapped(r.font, font_map)
        elif body_phs:
            tf = body_phs[0].text_frame
            tf.clear()
            tf.word_wrap = True
            p = tf.paragraphs[0]
            r = p.add_run()
            r.text = subtitle_text
            r.font.size = Pt(16)
            apply_font_if_mapped(r.font, font_map)

    # Safe content region fallback derived from template title/footer geometry
    safe_left = int(title_ph.left) if title_ph else int(Inches(0.5))
    safe_top = int(title_ph.top + title_ph.height + Inches(0.15)) if title_ph else int(Inches(1.3))
    safe_w = int(title_ph.width) if title_ph else (slide_w - int(Inches(1.0)))
    safe_bottom = int(footer_ph.top - Inches(0.12)) if footer_ph else (slide_h - int(Inches(0.65)))
    safe_h = max(int(Inches(2.5)), safe_bottom - safe_top)

    bullets = spec.get("bullets") or []
    right_bullets = spec.get("right_bullets") or []
    fig_spec = spec.get("figure")
    table_spec = spec.get("table")
    callout = str(spec.get("takeaway") or spec.get("callout") or "").strip()

    # Reserve bottom strip for key takeaway/citation bar if requested
    callout_h = int(Inches(0.46)) if callout else 0
    callout_top = safe_bottom - callout_h if callout else safe_bottom
    if callout:
        safe_h = max(int(Inches(2.0)), callout_top - safe_top - int(Inches(0.12)))
        # Shrink template body placeholders safely without losing inherited x/y/width
        for bp in body_phs:
            max_bp_h = callout_top - bp.top - int(Inches(0.12))
            if max_bp_h > int(Inches(1.2)) and bp.height > max_bp_h:
                safe_set_box(bp, height=max_bp_h)

    fig_info = None
    table_info = None

    # 3. Content allocation respecting template placeholders
    has_visual = bool(fig_spec or table_spec)
    if bullets and has_visual:
        if len(body_phs) >= 2:
            left_box = body_phs[0]
            right_box = body_phs[1]
            # Text in left placeholder
            pt_used, ovf = write_bullets_into_tf(
                left_box.text_frame, bullets,
                left_box.width / EMU_PER_INCH,
                (left_box.height - callout_h) / EMU_PER_INCH,
                font_map, base_pt=15.0, min_pt=12.0,
            )
            if ovf:
                warnings.append(f"Left text placeholder dense/near-overflow even at {pt_used}pt; trim bullets.")
            # Clear empty prompt text in right placeholder and place visual inside its exact bounds
            rx, ry, rw, rh = right_box.left, right_box.top, right_box.width, right_box.height - callout_h
            if right_box.has_text_frame:
                right_box.text_frame.clear()
        else:
            # Single body placeholder: split cleanly inside template body bounds
            if body_phs:
                bx, by, bw, bh = body_phs[0].left, body_phs[0].top, body_phs[0].width, body_phs[0].height
                safe_set_box(body_phs[0], left=bx, top=by, width=int(bw * 0.44), height=bh)
                pt_used, ovf = write_bullets_into_tf(
                    body_phs[0].text_frame, bullets,
                    body_phs[0].width / EMU_PER_INCH, bh / EMU_PER_INCH,
                    font_map, base_pt=14.5, min_pt=12.0,
                )
                if ovf:
                    warnings.append(f"Split left text zone dense at {pt_used}pt; shorten phrasing.")
                rx = bx + int(bw * 0.47)
                ry = by
                rw = int(bw * 0.53)
                rh = bh
                adaptations.append("Split single template body placeholder (44% bullets / 53% visual) inside template margins")
            else:
                lw = int(safe_w * 0.44)
                tb = slide.shapes.add_textbox(safe_left, safe_top, lw, safe_h)
                pt_used, ovf = write_bullets_into_tf(
                    tb.text_frame, bullets, lw / EMU_PER_INCH, safe_h / EMU_PER_INCH,
                    font_map, base_pt=14.5, min_pt=12.0, text_color=dk_txt,
                )
                if ovf:
                    warnings.append(f"Left bullets dense at {pt_used}pt.")
                rx, ry, rw, rh = safe_left + int(safe_w * 0.47), safe_top, int(safe_w * 0.53), safe_h

        if fig_spec:
            img_p, cap, vkind = resolve_figure_path(fig_spec, paper_index)
            if img_p:
                fig_info = fit_picture_in_box(slide, img_p, rx, ry, rw, rh, cap, font_map, muted)
                fig_info["visual_kind"] = vkind
            else:
                warnings.append(f"Figure image not extracted/found for {fig_spec.get('figure_id') or fig_spec.get('image_path')}; inserted explicit provenance notice.")
                tb = slide.shapes.add_textbox(rx, ry, rw, rh)
                tf = tb.text_frame
                tf.word_wrap = True
                p = tf.paragraphs[0]
                r = p.add_run()
                r.text = f"[Source figure unavailable as raster crop — cite original paper: {cap or fig_spec.get('figure_id')}]"
                r.font.size = Pt(12)
                r.font.italic = True
                r.font.color.rgb = muted
        elif table_spec:
            table_info = add_native_table(slide, table_spec, rx, ry, rw, rh, theme_colors, font_map)

    elif bullets and right_bullets:
        if len(body_phs) >= 2:
            write_bullets_into_tf(body_phs[0].text_frame, bullets, body_phs[0].width / EMU_PER_INCH, (body_phs[0].height - callout_h) / EMU_PER_INCH, font_map)
            write_bullets_into_tf(body_phs[1].text_frame, right_bullets, body_phs[1].width / EMU_PER_INCH, (body_phs[1].height - callout_h) / EMU_PER_INCH, font_map)
        else:
            half_w = int(safe_w * 0.48)
            if body_phs:
                safe_set_box(body_phs[0], width=half_w)
                write_bullets_into_tf(body_phs[0].text_frame, bullets, half_w / EMU_PER_INCH, safe_h / EMU_PER_INCH, font_map)
            else:
                tb1 = slide.shapes.add_textbox(safe_left, safe_top, half_w, safe_h)
                write_bullets_into_tf(tb1.text_frame, bullets, half_w / EMU_PER_INCH, safe_h / EMU_PER_INCH, font_map, text_color=dk_txt)
            tb2 = slide.shapes.add_textbox(safe_left + int(safe_w * 0.52), safe_top, half_w, safe_h)
            write_bullets_into_tf(tb2.text_frame, right_bullets, half_w / EMU_PER_INCH, safe_h / EMU_PER_INCH, font_map, text_color=dk_txt)
            adaptations.append("Created balanced 2-column layout inside template safe zone")

    elif has_visual and not bullets:
        if body_phs:
            rx, ry, rw, rh = body_phs[0].left, body_phs[0].top, body_phs[0].width, body_phs[0].height - callout_h
            for bp in body_phs:
                if bp.has_text_frame:
                    bp.text_frame.clear()
        else:
            rx, ry, rw, rh = safe_left, safe_top, safe_w, safe_h
        if fig_spec:
            img_p, cap, vkind = resolve_figure_path(fig_spec, paper_index)
            if img_p:
                fig_info = fit_picture_in_box(slide, img_p, rx, ry, rw, rh, cap, font_map, muted)
                fig_info["visual_kind"] = vkind
            else:
                warnings.append(f"Figure image not found for {fig_spec.get('figure_id')}.")
        elif table_spec:
            table_info = add_native_table(slide, table_spec, rx, ry, rw, rh, theme_colors, font_map)

    elif bullets:
        if body_phs:
            bp = body_phs[0]
            pt_used, ovf = write_bullets_into_tf(
                bp.text_frame, bullets, bp.width / EMU_PER_INCH, (bp.height - callout_h) / EMU_PER_INCH,
                font_map, base_pt=16.0, min_pt=12.0,
            )
            if ovf:
                warnings.append(f"Body placeholder dense at {pt_used}pt; reduce text density.")
        else:
            tb = slide.shapes.add_textbox(safe_left, safe_top, safe_w, safe_h)
            pt_used, ovf = write_bullets_into_tf(
                tb.text_frame, bullets, safe_w / EMU_PER_INCH, safe_h / EMU_PER_INCH,
                font_map, base_pt=16.0, min_pt=12.0, text_color=dk_txt,
            )
            if ovf:
                warnings.append(f"Content box dense at {pt_used}pt.")

    # 4. Bottom takeaway / source provenance strip
    if callout:
        accent = parse_hex_color(theme_colors.get("accent1"), (31, 78, 121))
        ctop = callout_top
        tb = slide.shapes.add_textbox(safe_left, ctop, safe_w, callout_h)
        tf = tb.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        r = p.add_run()
        r.text = callout
        r.font.size = Pt(11.5)
        r.font.bold = True
        r.font.color.rgb = accent
        apply_font_if_mapped(r.font, font_map)

    # 5. Footer provenance if placeholder exists and footer requested
    if spec.get("footer") and footer_ph is not None and footer_ph.has_text_frame:
        tf = footer_ph.text_frame
        tf.clear()
        p = tf.paragraphs[0]
        r = p.add_run()
        r.text = str(spec["footer"])
        r.font.size = Pt(9.5)
        apply_font_if_mapped(r.font, font_map)

    # 6. Separate Speaker Notes
    notes_written = write_speaker_notes(slide, spec.get("speaker_notes"))

    return {
        "title": title_text,
        "role": spec.get("role", "content"),
        "layout_name": slide.slide_layout.name if slide.slide_layout else None,
        "has_notes": bool(notes_written),
        "notes_chars": len(notes_written),
        "figure": fig_info,
        "table": table_info,
        "sources": spec.get("sources", []),
        "adaptations": adaptations,
        "warnings": warnings,
    }


def apply_edit_operations(
    prs: Presentation,
    plan: dict[str, Any],
    theme_colors: dict[str, str],
    font_map: dict[str, str],
    paper_index: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Apply targeted slide edits to an existing starting deck and record slide-level diff."""
    role_map = classify_layout_roles(prs)
    diffs: list[dict[str, Any]] = []
    manifest: list[dict[str, Any]] = []

    # Optional deletions first (descending slide numbers so indices stay valid)
    del_nums = sorted({int(x) for x in plan.get("delete_slides", []) if int(x) >= 1}, reverse=True)
    for snum in del_nums:
        if 1 <= snum <= len(prs.slides):
            delete_slide_by_index(prs, snum - 1)
            diffs.append({"slide_number": snum, "action": "deleted", "reason": "Removed per deck_plan.delete_slides"})

    # In-place updates
    for upd in plan.get("update_slides", []):
        snum = int(upd["slide_number"])
        if not (1 <= snum <= len(prs.slides)):
            diffs.append({"slide_number": snum, "action": "skipped_out_of_range"})
            continue
        slide = prs.slides[snum - 1]
        changed_fields: list[str] = []
        if "title" in upd and upd["title"] is not None:
            for sh in slide.shapes:
                if sh.is_placeholder and sh.placeholder_format.type in TITLE_TYPES and sh.has_text_frame:
                    sh.text_frame.clear()
                    sh.text_frame.paragraphs[0].add_run().text = str(upd["title"])
                    changed_fields.append("title")
                    break
        if "bullets" in upd and isinstance(upd["bullets"], list):
            for sh in slide.shapes:
                if sh.is_placeholder and sh.placeholder_format.type in CONTENT_TYPES and sh.has_text_frame:
                    write_bullets_into_tf(
                        sh.text_frame, upd["bullets"],
                        sh.width / EMU_PER_INCH, sh.height / EMU_PER_INCH, font_map,
                    )
                    changed_fields.append("bullets")
                    break
        if "speaker_notes" in upd:
            write_speaker_notes(slide, upd["speaker_notes"])
            changed_fields.append("speaker_notes")
        diffs.append({
            "slide_number": snum,
            "action": "updated",
            "changed_fields": changed_fields,
            "reason": upd.get("reason", "Targeted revision"),
            "sources": upd.get("sources", []),
        })

    # Appended new slides
    for spec in plan.get("append_slides", []):
        l_idx = choose_layout_index(prs, spec, role_map)
        slide = prs.slides.add_slide(prs.slide_layouts[l_idx])
        info = populate_slide(slide, spec, prs.slide_width, prs.slide_height, theme_colors, font_map, paper_index)
        info["slide_number"] = len(prs.slides)
        manifest.append(info)
        diffs.append({
            "slide_number": len(prs.slides),
            "action": "appended",
            "title": info["title"],
            "sources": spec.get("sources", []),
        })

    return manifest, diffs


def main() -> None:
    parser = argparse.ArgumentParser(description="Build or edit academic PPTX from deck_plan.json and real template/starting deck.")
    parser.add_argument("--plan", required=True, help="Path to deck_plan.json")
    parser.add_argument("--template", help="Path to target-template.pptx (for create mode)")
    parser.add_argument("--starting-deck", help="Path to starting-deck.pptx (for edit/adapt mode)")
    parser.add_argument("--paper-index", help="Optional path to paper_index.json for automatic figure resolution")
    parser.add_argument("--font-map", help="Optional JSON string or path mapping missing template fonts to installed fonts")
    parser.add_argument("--out", required=True, help="Output PPTX path (e.g. /app/output/presentation.pptx)")
    parser.add_argument("--report", default="/app/work/build_report.json", help="Output build_report.json path")
    args = parser.parse_args()

    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    paper_index = json.loads(Path(args.paper_index).read_text(encoding="utf-8")) if args.paper_index and Path(args.paper_index).exists() else None

    font_map: dict[str, str] = {}
    if args.font_map:
        p_fm = Path(args.font_map)
        font_map = json.loads(p_fm.read_text(encoding="utf-8")) if p_fm.exists() else json.loads(args.font_map)

    mode = str(plan.get("mode") or ("edit" if args.starting_deck and not plan.get("slides") else "create")).lower()
    change_records: list[str] = []

    if mode in ("edit", "adapt") and args.starting_deck and Path(args.starting_deck).exists():
        prs = Presentation(args.starting_deck)
        source_pptx = args.starting_deck
        change_records.append(f"Loaded starting deck '{args.starting_deck}' ({len(prs.slides)} initial slides) for targeted editing.")
    elif args.template and Path(args.template).exists():
        prs = Presentation(args.template)
        source_pptx = args.template
        if not plan.get("keep_existing_slides", False):
            removed = clear_all_slides(prs)
            if removed:
                change_records.append(f"Cleared {removed} sample/placeholder slides from template '{args.template}' while preserving Slide Master, layouts, theme, and footers.")
        else:
            change_records.append(f"Loaded template '{args.template}' preserving existing slides.")
    else:
        prs = Presentation()
        prs.slide_width = Inches(13.333)
        prs.slide_height = Inches(7.5)
        source_pptx = None
        change_records.append("No template PPTX supplied; initialized standard 16:9 widescreen presentation.")

    theme_colors = extract_theme_colors(prs)
    role_map = classify_layout_roles(prs)
    manifest: list[dict[str, Any]] = []
    deck_diff: list[dict[str, Any]] = []

    if mode in ("edit", "adapt") and (plan.get("update_slides") or plan.get("delete_slides") or plan.get("append_slides")):
        manifest, deck_diff = apply_edit_operations(prs, plan, theme_colors, font_map, paper_index)
    else:
        slides_spec = plan.get("slides") or []
        for idx, spec in enumerate(slides_spec, start=1):
            l_idx = choose_layout_index(prs, spec, role_map)
            slide = prs.slides.add_slide(prs.slide_layouts[l_idx])
            info = populate_slide(slide, spec, prs.slide_width, prs.slide_height, theme_colors, font_map, paper_index)
            info["slide_number"] = idx
            info["layout_index"] = l_idx
            manifest.append(info)

    if font_map:
        change_records.append(f"Applied explicit font compatibility mapping: {font_map}")

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_path))

    all_warnings = [
        {"slide_number": m["slide_number"], "warning": w}
        for m in manifest for w in m.get("warnings", [])
    ]

    report = {
        "status": "completed",
        "mode": mode,
        "source_pptx": source_pptx,
        "output_pptx": str(out_path),
        "total_slides": len(prs.slides),
        "slide_size_in": [round(prs.slide_width / EMU_PER_INCH, 3), round(prs.slide_height / EMU_PER_INCH, 3)],
        "theme_colors": theme_colors,
        "font_map_applied": font_map,
        "slides_manifest": manifest,
        "deck_diff": deck_diff,
        "change_records": change_records,
        "warnings": all_warnings,
    }
    rep_path = Path(args.report)
    rep_path.parent.mkdir(parents=True, exist_ok=True)
    rep_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    print(json.dumps({
        "status": "completed",
        "output_pptx": str(out_path),
        "total_slides": len(prs.slides),
        "warnings_count": len(all_warnings),
        "warnings": all_warnings[:10],
        "report_path": str(rep_path),
    }, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
