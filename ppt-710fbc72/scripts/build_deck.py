#!/usr/bin/env python3
"""Step 3: Build an editable, template-faithful academic PPTX from deck_spec.json."""

from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import argparse
import hashlib
import io
import json
import math
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile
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
NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
}


def load_presentation_safe(path: Path) -> Any:
    """Open .pptx or .potx safely in python-pptx."""
    if path.suffix.lower() != ".potx":
        return Presentation(str(path))
    buf = io.BytesIO()
    with zipfile.ZipFile(path, "r") as zin, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "[Content_Types].xml":
                text = data.decode("utf-8", errors="replace")
                text = text.replace(
                    "application/vnd.openxmlformats-officedocument.presentationml.template.main+xml",
                    "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
                )
                data = text.encode("utf-8")
            zout.writestr(item, data)
    buf.seek(0)
    return Presentation(buf)


def hex_to_rgb(hex_str: str | None, fallback: tuple[int, int, int]) -> RGBColor:
    if not hex_str:
        return RGBColor(*fallback)
    s = hex_str.strip().lstrip("#")
    if len(s) == 6 and all(c in "0123456789abcdefABCDEF" for c in s):
        return RGBColor(int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    return RGBColor(*fallback)


def rgb_to_hex(rgb: RGBColor) -> str:
    return f"#{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"


def relative_luminance(rgb: RGBColor) -> float:
    def ch(c: int) -> float:
        v = c / 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    return 0.2126 * ch(rgb[0]) + 0.7152 * ch(rgb[1]) + 0.0722 * ch(rgb[2])


def contrast_ratio(c1: RGBColor, c2: RGBColor) -> float:
    l1, l2 = relative_luminance(c1), relative_luminance(c2)
    hi, lo = max(l1, l2), min(l1, l2)
    return round((hi + 0.05) / (lo + 0.05), 2)


def mix_rgb(base: RGBColor, target: RGBColor, weight_target: float) -> RGBColor:
    w = max(0.0, min(1.0, weight_target))
    r = int(round(base[0] * (1 - w) + target[0] * w))
    g = int(round(base[1] * (1 - w) + target[1] * w))
    b = int(round(base[2] * (1 - w) + target[2] * w))
    return RGBColor(max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b)))


def lighten_rgb(rgb: RGBColor, factor: float = 0.88) -> RGBColor:
    return mix_rgb(rgb, RGBColor(255, 255, 255), factor)


def darken_rgb(rgb: RGBColor, factor: float = 0.40) -> RGBColor:
    return mix_rgb(rgb, RGBColor(0, 0, 0), factor)


def ensure_contrast(fg: RGBColor, bg: RGBColor, min_ratio: float = 4.5) -> RGBColor:
    """Adjust foreground lightness step-by-step toward white or dark ink until WCAG contrast is met."""
    if contrast_ratio(fg, bg) >= min_ratio:
        return fg
    dark_bg = relative_luminance(bg) < 0.35
    target = RGBColor(248, 250, 252) if dark_bg else RGBColor(15, 23, 42)
    for step in (0.2, 0.35, 0.5, 0.65, 0.8, 0.92, 1.0):
        cand = mix_rgb(fg, target, step)
        if contrast_ratio(cand, bg) >= min_ratio:
            return cand
    return target


def resolve_slide_palette(eff_bg_hex: str | None, theme_colors: dict[str, str]) -> dict[str, Any]:
    """Compute WCAG-safe light/dark palette for a specific slide layout background."""
    bg_rgb = hex_to_rgb(eff_bg_hex or theme_colors.get("lt1"), (255, 255, 255))
    is_dark = relative_luminance(bg_rgb) < 0.32
    raw_accent = hex_to_rgb(theme_colors.get("accent1"), (27, 79, 138))

    if is_dark:
        base_text = hex_to_rgb(theme_colors.get("lt1"), (241, 245, 249))
        text_rgb = ensure_contrast(base_text, bg_rgb, 7.0)
        accent_text_rgb = ensure_contrast(raw_accent, bg_rgb, 4.8)
        caption_rgb = ensure_contrast(RGBColor(203, 213, 225), bg_rgb, 4.5)
        callout_bg = mix_rgb(bg_rgb, raw_accent, 0.22)
        if contrast_ratio(callout_bg, bg_rgb) < 1.15:
            callout_bg = mix_rgb(bg_rgb, RGBColor(255, 255, 255), 0.12)
        callout_text = ensure_contrast(text_rgb, callout_bg, 5.5)
        callout_border = accent_text_rgb
        tbl_header_bg = raw_accent if contrast_ratio(raw_accent, bg_rgb) >= 1.4 else mix_rgb(bg_rgb, raw_accent, 0.45)
        if contrast_ratio(tbl_header_bg, bg_rgb) < 1.3:
            tbl_header_bg = mix_rgb(bg_rgb, RGBColor(255, 255, 255), 0.22)
        tbl_header_fg = RGBColor(255, 255, 255) if contrast_ratio(RGBColor(255, 255, 255), tbl_header_bg) >= contrast_ratio(RGBColor(15, 23, 42), tbl_header_bg) else RGBColor(15, 23, 42)
        tbl_row_bg = mix_rgb(bg_rgb, RGBColor(255, 255, 255), 0.07)
        tbl_zebra_bg = mix_rgb(bg_rgb, RGBColor(255, 255, 255), 0.14)
        tbl_cell_fg = ensure_contrast(text_rgb, tbl_zebra_bg, 5.5)
    else:
        base_text = hex_to_rgb(theme_colors.get("dk1"), (31, 41, 55))
        text_rgb = ensure_contrast(base_text, bg_rgb, 7.0)
        accent_text_rgb = ensure_contrast(raw_accent, bg_rgb, 4.6)
        caption_rgb = ensure_contrast(RGBColor(82, 92, 108), bg_rgb, 4.6)
        callout_bg = lighten_rgb(raw_accent, 0.88)
        callout_text = ensure_contrast(accent_text_rgb, callout_bg, 4.8)
        callout_border = accent_text_rgb
        tbl_header_bg = raw_accent
        if relative_luminance(tbl_header_bg) < 0.35:
            # Ensure crisp white header text (>= 5.0:1) on dark/medium theme accents
            for frac in (0.0, 0.15, 0.28, 0.42):
                cand = darken_rgb(raw_accent, frac)
                if contrast_ratio(RGBColor(255, 255, 255), cand) >= 5.0:
                    tbl_header_bg = cand
                    break
            tbl_header_fg = RGBColor(255, 255, 255)
        else:
            tbl_header_fg = RGBColor(15, 23, 42)
        tbl_row_bg = RGBColor(255, 255, 255)
        tbl_zebra_bg = lighten_rgb(raw_accent, 0.91)
        tbl_cell_fg = ensure_contrast(text_rgb, tbl_zebra_bg, 5.5)

    return {
        "bg_rgb": bg_rgb,
        "bg_hex": rgb_to_hex(bg_rgb),
        "is_dark": is_dark,
        "text_rgb": text_rgb,
        "accent_rgb": raw_accent,
        "accent_text_rgb": accent_text_rgb,
        "caption_rgb": caption_rgb,
        "callout_bg": callout_bg,
        "callout_text": callout_text,
        "callout_border": callout_border,
        "tbl_header_bg": tbl_header_bg,
        "tbl_header_fg": tbl_header_fg,
        "tbl_row_bg": tbl_row_bg,
        "tbl_zebra_bg": tbl_zebra_bg,
        "tbl_cell_fg": tbl_cell_fg,
    }


def clear_existing_slides(prs: Presentation) -> int:
    """Safely remove sample slides and clean dangling section/custom-show XML refs while keeping masters/layouts/themes."""
    sld_id_lst = prs.slides._sldIdLst
    removed_ids: set[str] = set()
    removed_rel_ids: set[str] = set()
    removed = 0
    for sld_id in list(sld_id_lst):
        sid = sld_id.get("id")
        if sid:
            removed_ids.add(str(sid))
        r_id = sld_id.get(qn("r:id"))
        if r_id:
            removed_rel_ids.add(r_id)
        sld_id_lst.remove(sld_id)
        removed += 1

    # Prune dangling sldId references inside <p:custShowLst> or <p:extLst> (e.g., PowerPoint sectionLst)
    if removed_ids or removed_rel_ids:
        pres_el = prs._element
        for el in list(pres_el.iter()):
            tag_local = el.tag.split("}")[-1] if isinstance(el.tag, str) else ""
            if tag_local == "sldId" and el.getparent() is not sld_id_lst:
                if str(el.get("id") or "") in removed_ids:
                    parent = el.getparent()
                    if parent is not None:
                        parent.remove(el)
            elif tag_local == "sld" and el.getparent() is not None:
                p_local = el.getparent().tag.split("}")[-1] if isinstance(el.getparent().tag, str) else ""
                if p_local == "sldLst" and el.get(qn("r:id")) in removed_rel_ids:
                    el.getparent().remove(el)
    # python-pptx retains relationships while multiple XML references remain.
    for r_id in sorted(removed_rel_ids):
        prs.part.drop_rel(r_id)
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
    """Resolve Latin and CJK fonts, preserving template theme fonts when available and falling back cleanly."""
    fb = rules.get("font_fallbacks", {})
    equiv = fb.get("metric_equivalents", {})

    def pick(preferred: str | None, fallback_list: list[str], label: str) -> str:
        if preferred:
            if not installed_fonts or preferred in installed_fonts:
                return preferred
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


SUBSCRIPT_MAP = str.maketrans("₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎", "0123456789+-=()")
SUPERSCRIPT_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾", "0123456789+-=()")
SCRIPT_SPLIT_RE = re.compile(r"([₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎]+|[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾]+)")


def set_run_fonts(
    run: Any,
    latin_font: str,
    cjk_font: str,
    size_pt: float,
    color: RGBColor | None = None,
    bold: bool = False,
    baseline: int = 0,
) -> None:
    run.font.name = latin_font
    run.font.size = Pt(size_pt)
    run.font.bold = bold
    if color is not None:
        run.font.color.rgb = color
    rPr = run._r.get_or_add_rPr()
    if baseline != 0:
        rPr.set("baseline", str(baseline))
    for tag, typeface in (("a:latin", latin_font), ("a:ea", cjk_font), ("a:cs", latin_font)):
        node = rPr.find(qn(tag))
        if node is None:
            node = OxmlElement(tag)
            rPr.append(node)
        node.set("typeface", typeface)


def add_styled_text(
    paragraph: Any,
    text: str,
    latin_font: str,
    cjk_font: str,
    size_pt: float,
    color: RGBColor | None = None,
    bold: bool = False,
) -> None:
    """Emit text runs converting Unicode sub/superscript glyphs into native OOXML baseline shifts (prevents missing-glyph tofu boxes)."""
    if not text:
        return
    parts = SCRIPT_SPLIT_RE.split(text)
    for part in parts:
        if not part:
            continue
        r = paragraph.add_run()
        if part[0] in "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎":
            r.text = part.translate(SUBSCRIPT_MAP)
            set_run_fonts(r, latin_font, cjk_font, size_pt, color, bold=bold, baseline=-25000)
        elif part[0] in "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾":
            r.text = part.translate(SUPERSCRIPT_MAP)
            set_run_fonts(r, latin_font, cjk_font, size_pt, color, bold=bold, baseline=30000)
        else:
            r.text = part
            set_run_fonts(r, latin_font, cjk_font, size_pt, color, bold=bold, baseline=0)


def suppress_native_bullet(paragraph: Any, indent_level: int = 0, has_custom_bullet: bool = False) -> None:
    """Disable inherited PowerPoint XML bullet so custom colored bullets never double-render."""
    pPr = paragraph._p.get_or_add_pPr()
    for tag in ("a:buChar", "a:buAutoNum", "a:buBlip", "a:buFont", "a:buNone"):
        existing = pPr.find(qn(tag))
        if existing is not None:
            pPr.remove(existing)
    pPr.append(OxmlElement("a:buNone"))
    if has_custom_bullet:
        base_mar = int((0.18 + indent_level * 0.22) * EMU_PER_INCH)
        hang = int(-0.16 * EMU_PER_INCH)
        pPr.set("marL", str(base_mar))
        pPr.set("indent", str(hang))
    else:
        pPr.set("marL", "0")
        pPr.set("indent", "0")


def visual_char_units(text: str, bold: bool = False) -> float:
    """Estimate character width in em units across CJK, uppercase/lowercase Latin, digits, and punctuation."""
    units = 0.0
    for ch in text:
        if CJK_RE.match(ch):
            units += 1.04
        elif ch.isspace():
            units += 0.28
        elif ch in "ilI1.,;:'|!":
            units += 0.32
        elif ch in "WMmw@#%&":
            units += 0.78
        elif ch.isupper():
            units += 0.65
        elif ch.isdigit():
            units += 0.56
        else:
            units += 0.52
    return units * (1.06 if bold else 1.0)


def estimate_lines_needed(items: list[dict[str, Any]], box_w_in: float, font_pt: float, bold_all: bool = False) -> int:
    usable_w_pt = max(36.0, (box_w_in - 0.18) * 72.0)
    total_lines = 0
    for item in items:
        lvl = int(item.get("level", 0))
        indent_pt = lvl * 16.0 + (12.0 if not item.get("_is_heading") else 0.0)
        eff_w = max(36.0, usable_w_pt - indent_pt)
        prefix = (item.get("bold_prefix") or "").strip()
        txt = (item.get("text") or "").strip()
        full = f"{prefix} {txt}".strip() if prefix else txt
        if not full:
            continue
        is_b = bold_all or bool(item.get("_is_heading"))
        for sub_line in full.splitlines() or [full]:
            char_w_pt = visual_char_units(sub_line, bold=is_b) * font_pt
            total_lines += max(1, math.ceil(char_w_pt / eff_w))
    return total_lines


def choose_fitted_font_pt(
    items: list[dict[str, Any]],
    box_w_in: float,
    box_h_in: float,
    ladder: list[float],
    min_pt: float,
    line_spacing: float = 1.18,
    space_after_pt: float = 5.0,
    bold_all: bool = False,
) -> tuple[float, bool, float]:
    """Return (chosen_font_pt, overflow_risk, estimated_height_in)."""
    usable_h_pt = max(24.0, (box_h_in - 0.12) * 72.0)
    para_count = sum(1 for it in items if (it.get("text") or it.get("bold_prefix") or "").strip())
    best_pt = min_pt
    best_est_h = 0.0
    for pt in ladder:
        if pt < min_pt:
            continue
        lines = estimate_lines_needed(items, box_w_in, pt, bold_all=bold_all)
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
    spacing_cfg: dict[str, Any] | None = None,
    sub_min_pt: float | None = None,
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

    sp_cfg = spacing_cfg or {}
    ls_def = float(sp_cfg.get("line_spacing_default", 1.16))
    ls_cmp = float(sp_cfg.get("line_spacing_compact", 1.08))
    sa_l0 = float(sp_cfg.get("space_after_pt_l0", 5.0))
    sa_l1 = float(sp_cfg.get("space_after_pt_l1", 2.5))
    lvl1_min = float(sub_min_pt) if sub_min_pt is not None else max(11.0, min_pt - 1.0)

    chosen_pt, overflow, est_h = choose_fitted_font_pt(all_items, box_w_in, box_h_in, ladder, min_pt, line_spacing=ls_def, space_after_pt=sa_l0)
    line_sp = ls_cmp if overflow else ls_def

    for idx, item in enumerate(all_items):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.alignment = align
        lvl = max(0, min(2, int(item.get("level", 0))))
        p.level = lvl
        p.line_spacing = line_sp
        p.space_after = Pt(sa_l0 if lvl == 0 else sa_l1)

        is_heading = bool(item.get("_is_heading"))
        pt_here = min(chosen_pt + 1.5, ladder[0] + 1.0) if is_heading else max(lvl1_min, chosen_pt - lvl * 1.5)
        if lvl == 0:
            pt_here = max(min_pt, pt_here)

        prefix = item.get("bold_prefix", "").strip()
        txt = item.get("text", "").strip()
        bullet_marker = "" if (is_heading or align == PP_ALIGN.CENTER) else ("• " if lvl == 0 else ("◦ " if lvl == 1 else "▪ "))
        suppress_native_bullet(p, indent_level=lvl, has_custom_bullet=bool(bullet_marker))

        if is_heading:
            add_styled_text(p, txt, fonts["title_latin"], fonts["title_cjk"], pt_here, accent_color, bold=True)
        else:
            if bullet_marker:
                add_styled_text(p, bullet_marker, fonts["body_latin"], fonts["body_cjk"], pt_here, accent_color, bold=True)
            if prefix:
                add_styled_text(p, prefix + (" " if txt else ""), fonts["body_latin"], fonts["body_cjk"], pt_here, text_color, bold=True)
            if txt:
                add_styled_text(p, txt, fonts["body_latin"], fonts["body_cjk"], pt_here, text_color, bold=False)

    return {
        "chosen_font_pt": chosen_pt,
        "overflow_risk": overflow,
        "estimated_height_in": est_h,
        "box_height_in": round(box_h_in, 3),
    }


def add_zone_heading(slide: Any, heading: str, bx: float, by: float, bw: float, fonts: dict[str, str], accent_color: RGBColor) -> float:
    """Place a crisp column/zone heading and return the consumed vertical height (in inches)."""
    h_in = 0.36
    tb = slide.shapes.add_textbox(Inches(bx), Inches(by), Inches(bw), Inches(h_in))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = Inches(0.04)
    tf.margin_right = Inches(0.04)
    tf.margin_top = Inches(0.02)
    tf.margin_bottom = Inches(0.02)
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.LEFT
    suppress_native_bullet(p, 0, False)
    add_styled_text(p, heading, fonts["title_latin"], fonts["title_cjk"], 15.0, accent_color, bold=True)
    return h_in + 0.04


def rasterize_if_needed(
    src_path: Path,
    raster_dir: Path,
    pdf_page: int = 1,
    crop_bbox: list[float] | None = None,
    change_records: list[dict[str, Any]] | None = None,
    slide_num: int = 0,
) -> tuple[Path | None, str | None]:
    if not src_path.is_file():
        return None, f"figure_not_found: {src_path}"
    ext = src_path.suffix.lower()
    if ext in (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"):
        if crop_bbox and change_records is not None:
            change_records.append(
                {
                    "slide_number": slide_num,
                    "category": "crop_bbox_ignored_non_pdf",
                    "action": f"crop_bbox is PDF-only (in PDF points) and was ignored for raster image '{src_path.name}'.",
                }
            )
        return src_path, None
    raster_dir.mkdir(parents=True, exist_ok=True)
    uid = hashlib.md5(json.dumps([str(src_path.resolve()), pdf_page, crop_bbox], sort_keys=True).encode("utf-8")).hexdigest()[:8]
    if ext == ".pdf":
        try:
            try:
                import pymupdf as fitz  # type: ignore
            except ImportError:
                import fitz  # type: ignore

            doc = fitz.open(str(src_path))
            p_idx = max(0, min(len(doc) - 1, pdf_page - 1))
            page = doc[p_idx]
            clip = None
            if isinstance(crop_bbox, list) and len(crop_bbox) == 4:
                clip = fitz.Rect(*[float(v) for v in crop_bbox])
            pix = page.get_pixmap(dpi=240, clip=clip, alpha=False)
            out_png = raster_dir / f"{src_path.stem}_p{p_idx + 1}_{uid}.png"
            pix.save(str(out_png))
            doc.close()
            return out_png, None
        except Exception as exc:
            return None, f"pdf_figure_rasterize_failed: {exc}"
    if ext == ".svg":
        out_png = raster_dir / f"{src_path.stem}_{uid}.png"
        rsvg = shutil.which("rsvg-convert")
        if rsvg:
            proc = subprocess.run([rsvg, "-d", "240", "-p", "240", "-o", str(out_png), str(src_path)], capture_output=True, text=True, check=False)
            if proc.returncode == 0 and out_png.is_file():
                return out_png, None
        ink = shutil.which("inkscape")
        if ink:
            proc = subprocess.run([ink, str(src_path), "--export-type=png", f"--export-filename={out_png}", "--export-dpi=240"], capture_output=True, text=True, check=False)
            if proc.returncode == 0 and out_png.is_file():
                return out_png, None
        try:
            import cairosvg  # type: ignore

            cairosvg.svg2png(url=str(src_path), write_to=str(out_png), scale=2.0)
            if out_png.is_file():
                return out_png, None
        except Exception:
            pass
        return None, f"svg_rasterize_unavailable: {src_path}"
    if ext == ".webp":
        try:
            out_png = raster_dir / f"{src_path.stem}_{uid}.png"
            with Image.open(src_path) as im:
                im.convert("RGBA").save(out_png)
            return out_png, None
        except Exception as exc:
            return None, f"webp_convert_failed: {exc}"
    return None, f"unsupported_figure_ext: {ext}"


def estimate_caption_height_in(caption: str, cell_w_in: float, font_pt: float = 10.0) -> float:
    if not caption:
        return 0.0
    usable_w_pt = max(48.0, (cell_w_in - 0.08) * 72.0)
    lines = max(1, math.ceil((visual_char_units(caption) * font_pt) / usable_w_pt))
    lines = min(lines, 4)
    return round(max(0.32, (lines * font_pt * 1.24 + 8.0) / 72.0), 3)


def choose_optimal_figure_grid(ars: list[float], bw: float, bh: float, gutter: float) -> tuple[int, int]:
    """Choose (cols, rows) maximizing the minimum rendered figure area without stretching."""
    n = len(ars)
    if n <= 1:
        return 1, 1
    candidates: list[tuple[int, int]] = []
    for cols in range(1, min(n, 4) + 1):
        rows = math.ceil(n / cols)
        candidates.append((cols, rows))

    best_grid = (min(n, 2), math.ceil(n / min(n, 2)))
    best_score = -1.0
    for cols, rows in candidates:
        cw = (bw - gutter * (cols - 1)) / cols
        ch = (bh - gutter * (rows - 1)) / rows
        img_h = max(0.35, ch - 0.38)
        if cw <= 0.4 or img_h <= 0.35:
            continue
        areas = []
        for ar in ars:
            ar_s = ar if ar > 0.05 else 1.33
            if cw / img_h > ar_s:
                rh = img_h
                rw = rh * ar_s
            else:
                rw = cw
                rh = rw / ar_s
            areas.append(rw * rh)
        score = min(areas)
        if score > best_score:
            best_score = score
            best_grid = (cols, rows)
    return best_grid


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
    gutter_in: float = 0.20,
) -> None:
    if not figures:
        return
    bx, by, bw, bh = box

    resolved_figs: list[tuple[dict[str, Any], Path | None, str | None, tuple[int, int] | None]] = []
    ars: list[float] = []
    for fig in figures:
        raw_path = Path(str(fig.get("path", "")))
        pdf_page = int(fig.get("pdf_page", 1))
        crop_bbox = fig.get("crop_bbox")
        img_path, err = rasterize_if_needed(
            raw_path, raster_dir, pdf_page=pdf_page, crop_bbox=crop_bbox, change_records=change_records, slide_num=slide_num
        )
        sz = None
        if img_path is not None and not err:
            try:
                with Image.open(img_path) as im:
                    sz = im.size
            except Exception as exc:
                err = f"image_open_failed: {exc}"
                img_path = None
        if sz and sz[1] > 0:
            ars.append(sz[0] / sz[1])
        else:
            ars.append(1.5)
        resolved_figs.append((fig, img_path, err, sz))

    cols, rows = choose_optimal_figure_grid(ars, bw, bh, gutter_in)
    cell_w = (bw - gutter_in * (cols - 1)) / cols
    cell_h = (bh - gutter_in * (rows - 1)) / rows

    for idx, (fig, img_path, err, sz) in enumerate(resolved_figs):
        r = idx // cols
        c = idx % cols
        cx = bx + c * (cell_w + gutter_in)
        cy = by + r * (cell_h + gutter_in)
        caption = str(fig.get("caption") or "").strip()
        cap_pt = 10.0 if cols <= 2 else 9.5
        cap_h = min(cell_h * 0.34, estimate_caption_height_in(caption, cell_w, cap_pt)) if caption else 0.0
        img_box_h = max(0.4, cell_h - cap_h - (0.05 if caption else 0.0))

        raw_path = Path(str(fig.get("path", "")))
        if err or img_path is None or sz is None:
            tb = slide.shapes.add_textbox(Inches(cx), Inches(cy), Inches(cell_w), Inches(cell_h))
            tf = tb.text_frame
            tf.word_wrap = True
            tf.vertical_anchor = MSO_ANCHOR.MIDDLE
            p = tf.paragraphs[0]
            p.alignment = PP_ALIGN.CENTER
            suppress_native_bullet(p, 0, False)
            run = p.add_run()
            run.text = f"Source figure unavailable: {fig.get('fig_id') or raw_path.name} (file missing or unreadable)"
            set_run_fonts(run, fonts["body_latin"], fonts["body_cjk"], 11.0, caption_color, bold=True)
            change_records.append({"slide_number": slide_num, "category": "figure_missing", "action": err or "unknown_figure_error"})
            continue

        nat_w, nat_h = sz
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
            suppress_native_bullet(p, 0, False)
            add_styled_text(p, caption, fonts["body_latin"], fonts["body_cjk"], cap_pt, caption_color, bold=False)


def compute_weighted_col_widths(headers: list[str], rows_data: list[list[str]], num_cols: int, total_w: float) -> list[float]:
    """Allocate table column widths proportionally to content width with safe min/max clamps."""
    weights = [4.0] * num_cols
    for ci in range(num_cols):
        max_u = 4.0
        if ci < len(headers):
            max_u = max(max_u, visual_char_units(headers[ci], bold=True))
        for r in rows_data:
            if ci < len(r):
                max_u = max(max_u, visual_char_units(r[ci]))
        weights[ci] = min(max_u, 28.0)
    avg = sum(weights) / max(1, num_cols)
    clamped = [max(avg * 0.58, min(avg * 2.1, w)) for w in weights]
    s = sum(clamped) or 1.0
    return [total_w * (w / s) for w in clamped]


def place_table_in_box(
    slide: Any,
    table_spec: dict[str, Any],
    box: tuple[float, float, float, float],
    fonts: dict[str, str],
    palette: dict[str, Any],
    slide_num: int,
    overflow_warnings: list[dict[str, Any]],
    table_cfg: dict[str, Any] | None = None,
) -> None:
    headers = [str(h) for h in (table_spec.get("headers") or [])]
    rows_data = [[str(c) for c in (r or [])] for r in (table_spec.get("rows") or [])]
    if not headers and not rows_data:
        return
    num_cols = max(len(headers), max((len(r) for r in rows_data), default=0))
    if num_cols == 0:
        return
    total_rows = (1 if headers else 0) + len(rows_data)
    bx, by, bw, bh = box
    caption = str(table_spec.get("caption") or "").strip()
    tcfg = table_cfg or {}
    cap_pt = float(tcfg.get("caption_pt", 10.0))
    cap_h = estimate_caption_height_in(caption, bw, cap_pt) if caption else 0.0
    avail_tbl_h = max(0.65, bh - cap_h - (0.06 if caption else 0.0))

    col_widths = compute_weighted_col_widths(headers, rows_data, num_cols, bw)
    cell_default = float(tcfg.get("cell_default", 12.0))
    cell_min = float(tcfg.get("cell_min", 10.0))
    hdr_max = float(tcfg.get("header_default", 13.0))
    cell_pt = cell_default if total_rows <= 6 and num_cols <= 5 else (max(cell_min, cell_default - 1.0) if total_rows <= 9 and num_cols <= 6 else cell_min)

    # Estimate wrapped vertical height of table
    all_rows = ([headers] if headers else []) + rows_data
    est_row_heights: list[float] = []
    for ri, rvals in enumerate(all_rows):
        max_lines = 1
        pt_row = min(hdr_max, cell_pt + 0.5) if (headers and ri == 0) else cell_pt
        for ci in range(num_cols):
            val = rvals[ci] if ci < len(rvals) else ""
            usable_pt = max(24.0, (col_widths[ci] - 0.12) * 72.0)
            lines = max(1, math.ceil((visual_char_units(val, bold=(headers and ri == 0)) * pt_row) / usable_pt))
            max_lines = max(max_lines, lines)
        est_row_heights.append(max(0.28, (max_lines * pt_row * 1.25 + 10.0) / 72.0))

    est_total_h = sum(est_row_heights)
    if est_total_h > avail_tbl_h + 0.12 and cell_pt > cell_min:
        cell_pt = cell_min
        est_row_heights = [h * 0.88 for h in est_row_heights]
        est_total_h = sum(est_row_heights)

    if est_total_h > avail_tbl_h + 0.15:
        overflow_warnings.append(
            {
                "slide_number": slide_num,
                "slot": "table",
                "chosen_font_pt": cell_pt,
                "est_h_in": round(est_total_h, 3),
                "box_h_in": round(avail_tbl_h, 3),
                "advice": "Table has dense wrapped rows; condense cell labels or split into two tables.",
            }
        )

    tbl_h = min(avail_tbl_h, max(0.65, est_total_h))
    shape = slide.shapes.add_table(total_rows, num_cols, Inches(bx), Inches(by), Inches(bw), Inches(tbl_h))
    tbl = shape.table
    for ci, cw in enumerate(col_widths):
        tbl.columns[ci].width = Inches(cw)

    # Scale row heights so actual sum never silently exceeds avail_tbl_h and overlaps caption
    row_floor = min(0.26, max(0.16, avail_tbl_h / max(1, total_rows)))
    scale_h = tbl_h / max(0.01, sum(est_row_heights))
    for ri, eh in enumerate(est_row_heights):
        tbl.rows[ri].height = Inches(max(row_floor, eh * min(1.0, scale_h)))
    actual_tbl_h = sum(r.height / EMU_PER_INCH for r in tbl.rows)
    shape.height = Inches(actual_tbl_h)

    row_cursor = 0
    if headers:
        for ci in range(num_cols):
            cell = tbl.cell(0, ci)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.margin_left = Inches(0.06)
            cell.margin_right = Inches(0.06)
            cell.margin_top = Inches(0.025)
            cell.margin_bottom = Inches(0.025)
            cell.fill.solid()
            cell.fill.fore_color.rgb = palette["tbl_header_bg"]
            cell.text_frame.word_wrap = True
            p = cell.text_frame.paragraphs[0]
            p.alignment = PP_ALIGN.CENTER if ci > 0 else PP_ALIGN.LEFT
            suppress_native_bullet(p, 0, False)
            add_styled_text(p, headers[ci] if ci < len(headers) else "", fonts["title_latin"], fonts["title_cjk"], min(hdr_max, cell_pt + 0.5), palette["tbl_header_fg"], bold=True)
        row_cursor = 1

    for ri, rdata in enumerate(rows_data):
        bg = palette["tbl_zebra_bg"] if ri % 2 == 1 else palette["tbl_row_bg"]
        for ci in range(num_cols):
            cell = tbl.cell(row_cursor + ri, ci)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.margin_left = Inches(0.06)
            cell.margin_right = Inches(0.06)
            cell.margin_top = Inches(0.025)
            cell.margin_bottom = Inches(0.025)
            cell.fill.solid()
            cell.fill.fore_color.rgb = bg
            cell.text_frame.word_wrap = True
            p = cell.text_frame.paragraphs[0]
            p.alignment = PP_ALIGN.CENTER if ci > 0 else PP_ALIGN.LEFT
            suppress_native_bullet(p, 0, False)
            add_styled_text(p, rdata[ci] if ci < len(rdata) else "", fonts["body_latin"], fonts["body_cjk"], cell_pt, palette["tbl_cell_fg"], bold=(ci == 0))

    if caption:
        cap_top = by + actual_tbl_h + 0.05
        cap_box_h = min(cap_h, max(0.24, (by + bh) - cap_top))
        if cap_top + cap_box_h <= by + bh + 0.18:
            tb = slide.shapes.add_textbox(Inches(bx), Inches(cap_top), Inches(bw), Inches(cap_box_h))
            tf = tb.text_frame
            tf.word_wrap = True
            tf.margin_left = Inches(0.03)
            tf.margin_right = Inches(0.03)
            tf.margin_top = Inches(0.01)
            tf.margin_bottom = Inches(0.01)
            p = tf.paragraphs[0]
            p.alignment = PP_ALIGN.CENTER
            suppress_native_bullet(p, 0, False)
            add_styled_text(p, caption, fonts["body_latin"], fonts["body_cjk"], cap_pt, palette["caption_rgb"], bold=False)


def remove_unused_placeholders(slide: Any, used_ph_idxs: set[int]) -> int:
    """Remove ALL unpopulated placeholders (including empty date/footer stubs) so exports stay clean."""
    removed = 0
    for sh in list(slide.placeholders):
        ph_idx = sh.placeholder_format.idx
        if ph_idx in used_ph_idxs:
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


def is_usable_box(ph: Any, min_w: float = 0.45, min_h: float = 0.18) -> bool:
    try:
        return (ph.width / EMU_PER_INCH) >= min_w and (ph.height / EMU_PER_INCH) >= min_h
    except Exception:
        return False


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


def live_extract_bg_hex(layout: Any, master: Any, theme_colors: dict[str, str], clr_map: dict[str, str]) -> str | None:
    """Fallback XML background lookup (including p:clrMapOvr/a:overrideClrMapping) when --profile was not supplied."""
    eff_map = dict(clr_map)
    try:
        l_root = ET.fromstring(layout.part.blob)
        ovr = l_root.find(".//p:clrMapOvr/a:overrideClrMapping", NS)
        if ovr is not None:
            eff_map.update(ovr.attrib)
    except Exception:
        pass
    for part_obj in (layout, master):
        try:
            root = ET.fromstring(part_obj.part.blob)
            bg = root.find(".//p:cSld/p:bg", NS)
            if bg is None:
                continue
            for node in bg.iter():
                tag = node.tag.split("}")[-1] if isinstance(node.tag, str) else ""
                if tag == "srgbClr" and node.attrib.get("val"):
                    return "#" + node.attrib["val"].upper()
                if tag == "schemeClr" and node.attrib.get("val"):
                    key = eff_map.get(node.attrib["val"], node.attrib["val"])
                    if key in theme_colors:
                        return theme_colors[key]
        except Exception:
            continue
    bg1_key = eff_map.get("bg1", "lt1")
    return theme_colors.get(bg1_key) or theme_colors.get("lt1") or "#FFFFFF"


def render_zone_content(
    slide: Any,
    box: tuple[float, float, float, float],
    ph_obj: Any | None,
    bullets: list[dict[str, Any]],
    figures: list[dict[str, Any]],
    table_spec: dict[str, Any] | None,
    heading: str | None,
    fonts: dict[str, str],
    palette: dict[str, Any],
    body_ladder: list[float],
    body_min: float,
    raster_dir: Path,
    slide_num: int,
    slot_label: str,
    fig_records: list[dict[str, Any]],
    overflow_warnings: list[dict[str, Any]],
    change_records: list[dict[str, Any]],
    spacing_cfg: dict[str, Any] | None = None,
    table_cfg: dict[str, Any] | None = None,
    sub_min_pt: float | None = None,
) -> int:
    """Render any combination of heading, bullets, figures, and table inside `box` without silently dropping content.
    Returns count of native placeholders populated (0 or 1).
    """
    bx, by, bw, bh = box
    used_native = 0
    gutter_fig = float((spacing_cfg or {}).get("figure_gutter_in", 0.20))

    def drop_ph() -> None:
        if ph_obj is not None:
            sp = ph_obj._element
            if sp.getparent() is not None:
                sp.getparent().remove(sp)

    has_b = bool(bullets)
    has_f = bool(figures)
    has_t = bool(table_spec)

    # Pure bullets/heading
    if (has_b or heading) and not has_f and not has_t:
        if ph_obj is not None and ph_obj.has_text_frame and is_usable_box(ph_obj, 0.8, 0.5):
            used_native = 1
            set_placeholder_geometry(ph_obj, left_in=bx, top_in=by, width_in=bw, height_in=bh)
            tf = ph_obj.text_frame
        else:
            drop_ph()
            tb = slide.shapes.add_textbox(Inches(bx), Inches(by), Inches(bw), Inches(bh))
            tf = tb.text_frame
            change_records.append(
                {
                    "slide_number": slide_num,
                    "category": "placeholder_fallback",
                    "action": f"Created {slot_label} text box inside safe content area.",
                }
            )
        fit_info = populate_text_frame(tf, bullets, bw, bh, fonts, palette["text_rgb"], palette["accent_text_rgb"], body_ladder, body_min, heading=heading, spacing_cfg=spacing_cfg, sub_min_pt=sub_min_pt)
        if fit_info["overflow_risk"]:
            overflow_warnings.append(
                {
                    "slide_number": slide_num,
                    "slot": slot_label,
                    "chosen_font_pt": fit_info["chosen_font_pt"],
                    "est_h_in": fit_info["estimated_height_in"],
                    "box_h_in": fit_info["box_height_in"],
                    "advice": "Trim bullet text or split across two slides rather than shrinking below 12pt.",
                }
            )
        return used_native

    # If heading accompanies visual/table/mixed content, place heading cleanly at top
    cur_y, cur_h = by, bh
    if heading and not has_b:
        dh = add_zone_heading(slide, heading, bx, cur_y, bw, fonts, palette["accent_text_rgb"])
        cur_y += dh
        cur_h = max(0.8, cur_h - dh)

    # Pure figures (with optional heading already placed)
    if has_f and not has_b and not has_t:
        drop_ph()
        place_figures_in_box(slide, figures, (bx, cur_y, bw, cur_h), fonts, palette["caption_rgb"], raster_dir, slide_num, fig_records, change_records, gutter_in=gutter_fig)
        change_records.append(
            {
                "slide_number": slide_num,
                "category": "figure_container_fit",
                "action": f"Placed {len(figures)} aspect-locked figure(s) inside {slot_label} ({round(bw,2)}x{round(cur_h,2)}in).",
            }
        )
        return 0

    # Pure table (with optional heading already placed)
    if has_t and not has_b and not has_f:
        drop_ph()
        place_table_in_box(slide, table_spec, (bx, cur_y, bw, cur_h), fonts, palette, slide_num, overflow_warnings, table_cfg=table_cfg)
        return 0

    # Mixed combinations: partition cleanly!
    gap = 0.20
    if has_b and has_f and not has_t:
        if bw >= 7.2:
            left_w = bw * 0.44
            if ph_obj is not None and ph_obj.has_text_frame and is_usable_box(ph_obj, 0.8, 0.5):
                used_native = 1
                set_placeholder_geometry(ph_obj, left_in=bx, top_in=by, width_in=left_w, height_in=bh)
                tf = ph_obj.text_frame
            else:
                drop_ph()
                tf = slide.shapes.add_textbox(Inches(bx), Inches(by), Inches(left_w), Inches(bh)).text_frame
            fit_info = populate_text_frame(tf, bullets, left_w, bh, fonts, palette["text_rgb"], palette["accent_text_rgb"], body_ladder, body_min, heading=heading, spacing_cfg=spacing_cfg, sub_min_pt=sub_min_pt)
            fig_box = (bx + left_w + gap, by, bw - left_w - gap, bh)
        else:
            top_h = max(0.65, min(bh * 0.40, max(0.65, bh - 1.1)))
            drop_ph()
            tf = slide.shapes.add_textbox(Inches(bx), Inches(by), Inches(bw), Inches(top_h)).text_frame
            fit_info = populate_text_frame(tf, bullets, bw, top_h, fonts, palette["text_rgb"], palette["accent_text_rgb"], body_ladder, body_min, heading=heading, spacing_cfg=spacing_cfg, sub_min_pt=sub_min_pt)
            fig_box = (bx, by + top_h + 0.10, bw, max(0.65, bh - top_h - 0.10))
        if fit_info["overflow_risk"]:
            overflow_warnings.append({"slide_number": slide_num, "slot": f"{slot_label}_bullets", "chosen_font_pt": fit_info["chosen_font_pt"], "advice": "Condense bullets to fit alongside figure cleanly."})
        place_figures_in_box(slide, figures, fig_box, fonts, palette["caption_rgb"], raster_dir, slide_num, fig_records, change_records, gutter_in=gutter_fig)
        return used_native

    if has_b and has_t and not has_f:
        n_cols = len((table_spec.get("headers") or []) or ((table_spec.get("rows") or [[]])[0] or []))
        if bw >= 7.2 and len(bullets) <= 3 and n_cols >= 4:
            top_h = max(0.8, min(bh * 0.34, 1.85))
            if ph_obj is not None and ph_obj.has_text_frame and is_usable_box(ph_obj, 0.8, 0.5):
                used_native = 1
                set_placeholder_geometry(ph_obj, left_in=bx, top_in=by, width_in=bw, height_in=top_h)
                tf = ph_obj.text_frame
            else:
                drop_ph()
                tf = slide.shapes.add_textbox(Inches(bx), Inches(by), Inches(bw), Inches(top_h)).text_frame
            fit_info = populate_text_frame(tf, bullets, bw, top_h, fonts, palette["text_rgb"], palette["accent_text_rgb"], body_ladder, body_min, heading=heading, spacing_cfg=spacing_cfg, sub_min_pt=sub_min_pt)
            tbl_box = (bx, by + top_h + 0.12, bw, max(0.8, bh - top_h - 0.12))
        elif bw >= 7.2:
            left_w = bw * 0.40
            if ph_obj is not None and ph_obj.has_text_frame and is_usable_box(ph_obj, 0.8, 0.5):
                used_native = 1
                set_placeholder_geometry(ph_obj, left_in=bx, top_in=by, width_in=left_w, height_in=bh)
                tf = ph_obj.text_frame
            else:
                drop_ph()
                tf = slide.shapes.add_textbox(Inches(bx), Inches(by), Inches(left_w), Inches(bh)).text_frame
            fit_info = populate_text_frame(tf, bullets, left_w, bh, fonts, palette["text_rgb"], palette["accent_text_rgb"], body_ladder, body_min, heading=heading, spacing_cfg=spacing_cfg, sub_min_pt=sub_min_pt)
            tbl_box = (bx + left_w + gap, by, bw - left_w - gap, bh)
        else:
            top_h = max(0.65, min(bh * 0.38, max(0.65, bh - 1.1)))
            drop_ph()
            tf = slide.shapes.add_textbox(Inches(bx), Inches(by), Inches(bw), Inches(top_h)).text_frame
            fit_info = populate_text_frame(tf, bullets, bw, top_h, fonts, palette["text_rgb"], palette["accent_text_rgb"], body_ladder, body_min, heading=heading, spacing_cfg=spacing_cfg, sub_min_pt=sub_min_pt)
            tbl_box = (bx, by + top_h + 0.10, bw, max(0.65, bh - top_h - 0.10))
        if fit_info["overflow_risk"]:
            overflow_warnings.append({"slide_number": slide_num, "slot": f"{slot_label}_bullets", "chosen_font_pt": fit_info["chosen_font_pt"], "advice": "Condense bullets to fit cleanly alongside table."})
        place_table_in_box(slide, table_spec, tbl_box, fonts, palette, slide_num, overflow_warnings, table_cfg=table_cfg)
        return used_native

    # Figures + Table (with optional bullets)
    drop_ph()
    if has_b:
        top_h = max(0.65, min(cur_h * 0.28, 1.35))
        tf = slide.shapes.add_textbox(Inches(bx), Inches(cur_y), Inches(bw), Inches(top_h)).text_frame
        fit_info = populate_text_frame(tf, bullets, bw, top_h, fonts, palette["text_rgb"], palette["accent_text_rgb"], body_ladder, body_min, heading=heading, spacing_cfg=spacing_cfg, sub_min_pt=sub_min_pt)
        if fit_info["overflow_risk"]:
            overflow_warnings.append({"slide_number": slide_num, "slot": f"{slot_label}_bullets", "chosen_font_pt": fit_info["chosen_font_pt"], "advice": "Slide combines bullets, figure, and table; consider splitting into two slides."})
        cur_y += top_h + 0.10
        cur_h = max(0.8, cur_h - top_h - 0.10)
    half_w = (bw - gap) / 2.0
    place_figures_in_box(slide, figures, (bx, cur_y, half_w, cur_h), fonts, palette["caption_rgb"], raster_dir, slide_num, fig_records, change_records, gutter_in=gutter_fig)
    place_table_in_box(slide, table_spec, (bx + half_w + gap, cur_y, half_w, cur_h), fonts, palette, slide_num, overflow_warnings, table_cfg=table_cfg)
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Build editable academic PPTX from target template and deck_spec.json.")
    parser.add_argument("--template", required=True, help="Target PPTX/POTX template path")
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

    prs = load_presentation_safe(tpl_path)
    slide_w = prs.slide_width / EMU_PER_INCH
    slide_h = prs.slide_height / EMU_PER_INCH
    removed_sample_slides = clear_existing_slides(prs)

    change_records: list[dict[str, Any]] = []
    if removed_sample_slides > 0:
        change_records.append(
            {
                "slide_number": 0,
                "category": "template_cleanup",
                "action": f"Cleared {removed_sample_slides} template sample slide(s) and cleaned XML slide refs while preserving slide masters, layouts, and theme.",
            }
        )

    role_map: dict[str, list[int]] = profile.get("role_to_layout_indices") or {}
    if not role_map:
        for i, lay in enumerate(prs.slide_layouts):
            nl = lay.name.lower()
            if any(k in nl for k in ("title slide", "cover", "封面", "首页", "标题幻灯片")) or i == 0:
                role_map.setdefault("cover", []).append(i)
            elif any(k in nl for k in ("section", "divider", "章节", "过渡", "节标题", "目录", "致谢")):
                role_map.setdefault("section", []).append(i)
            elif any(k in nl for k in ("two", "comparison", "两栏", "双栏", "比较", "对比", "图文")):
                role_map.setdefault("two_column", []).append(i)
            elif any(k in nl for k in ("picture", "图片")):
                role_map.setdefault("picture_caption", []).append(i)
            elif any(k in nl for k in ("title only", "仅标题")):
                role_map.setdefault("title_only", []).append(i)
            elif any(k in nl for k in ("blank", "空白")):
                role_map.setdefault("blank", []).append(i)
            else:
                role_map.setdefault("title_content", []).append(i)

    theme = profile.get("theme", {})
    colors = theme.get("colors", {})
    clr_map = theme.get("clr_map", {})
    layout_profiles = {int(lp["layout_idx"]): lp for lp in profile.get("layouts", []) if "layout_idx" in lp}
    master_decor = profile.get("master_decor_shapes", [])
    footer_clearance = float(profile.get("footer_clearance_in") or 0.48)
    footer_bar_top_in = profile.get("footer_bar_top_in")
    fallback_footer_top = min(slide_h - 0.36, float(footer_bar_top_in) - 0.32) if footer_bar_top_in is not None else (slide_h - 0.36)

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
    spacing_cfg = rules.get("spacing", {})
    margin_r = spacing_cfg.get("safe_margin_fallback_ratio", {})
    body_ladder = ladder_cfg.get("body_l0", {}).get("steps", [17, 16, 15, 14, 13, 12])
    body_min = float(ladder_cfg.get("body_l0", {}).get("min", 12))
    sub_min = float(ladder_cfg.get("body_l1", {}).get("min", 11))
    title_ladder = ladder_cfg.get("slide_title", {}).get("steps", [24, 22, 20, 18])
    title_min = float(ladder_cfg.get("slide_title", {}).get("min", 16))
    cover_ladder = ladder_cfg.get("cover_title", {}).get("steps", [34, 30, 26, 24])
    cover_min = float(ladder_cfg.get("cover_title", {}).get("min", 22))
    section_ladder = ladder_cfg.get("section_title", {}).get("steps", [30, 26, 24])
    section_min = float(ladder_cfg.get("section_title", {}).get("min", 20))
    subtitle_pt_primary = float(ladder_cfg.get("cover_subtitle", {}).get("default", 16))
    footer_pt = float(ladder_cfg.get("footer", {}).get("default", 9.5))
    fig_gutter_cfg = float(spacing_cfg.get("figure_gutter_in", 0.22))
    table_cfg = {
        "header_default": float(ladder_cfg.get("table_header", {}).get("default", 13)),
        "cell_default": float(ladder_cfg.get("table_cell", {}).get("default", 12)),
        "cell_min": float(ladder_cfg.get("table_cell", {}).get("min", 10)),
        "caption_pt": float(ladder_cfg.get("caption", {}).get("default", 10)),
    }
    if not profile.get("safe_content_box") and margin_r:
        ml = float(margin_r.get("left", 0.055))
        mr = float(margin_r.get("right", 0.055))
        mt = float(margin_r.get("top", 0.16))
        mb = float(margin_r.get("bottom", 0.085))
        safe_c = {
            "left_in": round(slide_w * ml, 3),
            "top_in": round(slide_h * mt, 3),
            "width_in": round(slide_w * (1.0 - ml - mr), 3),
            "height_in": round(slide_h * (1.0 - mt - mb), 3),
        }

    footer_text = str(spec.get("footer_text") or "").strip()
    show_slide_numbers = bool(spec.get("show_slide_numbers", True))
    raster_dir = manifest_path.parent / "rasterized_figs"

    slides_spec = spec.get("slides", [])
    slide_records: list[dict[str, Any]] = []
    fig_records: list[dict[str, Any]] = []
    overflow_warnings: list[dict[str, Any]] = []

    # Check if master has a bottom-left or bottom-right logo to avoid when placing fallback footers
    footer_left_offset = safe_c["left_in"]
    footer_right_limit = safe_c["left_in"] + safe_c["width_in"]
    for d in master_decor:
        if d.get("zone") == "footer":
            dl, dt, dw, dh = d["box_in"]
            if dw < slide_w * 0.28:
                if dl < slide_w * 0.25:
                    footer_left_offset = max(footer_left_offset, dl + dw + 0.12)
                elif dl + dw > slide_w * 0.75:
                    footer_right_limit = min(footer_right_limit, dl - 0.12)

    for s_idx, s_spec in enumerate(slides_spec, 1):
        layout_idx = select_layout_idx(s_spec, prs, role_map, s_idx, change_records)
        lp = layout_profiles.get(layout_idx, {})
        role = str(s_spec.get("layout_role") or lp.get("role") or ("cover" if s_idx == 1 else "title_content")).lower()
        layout = prs.slide_layouts[layout_idx]
        slide = prs.slides.add_slide(layout)
        used_phs: set[int] = set()
        used_native_ph_count = 0

        # Resolve per-layout WCAG-safe color palette (supports dark themes & dark cover + light body)
        eff_bg = lp.get("effective_bg_hex") or live_extract_bg_hex(layout, prs.slide_masters[0], colors, clr_map)
        palette = resolve_slide_palette(eff_bg, colors)

        # 1. Title
        title_str = str(s_spec.get("title") or "").strip()
        actual_title_top_in = 0.0
        actual_title_bottom_in = 0.0
        if title_str:
            title_ph = find_placeholder(slide, (PP_PLACEHOLDER.CENTER_TITLE, PP_PLACEHOLDER.TITLE), used_phs)
            if title_ph is not None and is_usable_box(title_ph, 1.5, 0.35):
                used_phs.add(title_ph.placeholder_format.idx)
                used_native_ph_count += 1
                tw, th = title_ph.width / EMU_PER_INCH, title_ph.height / EMU_PER_INCH
                actual_title_top_in = title_ph.top / EMU_PER_INCH
                actual_title_bottom_in = (title_ph.top + title_ph.height) / EMU_PER_INCH
                t_tf = title_ph.text_frame
            else:
                tw, th = safe_t["width_in"], safe_t["height_in"]
                tb = slide.shapes.add_textbox(Inches(safe_t["left_in"]), Inches(safe_t["top_in"]), Inches(tw), Inches(th))
                actual_title_top_in = safe_t["top_in"]
                actual_title_bottom_in = safe_t["top_in"] + th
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
            t_lad = cover_ladder if role == "cover" else (section_ladder if role == "section" else title_ladder)
            t_min = cover_min if role == "cover" else (section_min if role == "section" else title_min)
            t_pt, t_over, _ = choose_fitted_font_pt([{"text": title_str, "level": 0}], tw, th, t_lad, t_min, line_spacing=1.12, space_after_pt=0, bold_all=True)
            p = t_tf.paragraphs[0]
            p.alignment = PP_ALIGN.CENTER if role in ("cover", "section") else PP_ALIGN.LEFT
            suppress_native_bullet(p, 0, False)
            title_color = palette["text_rgb"] if (palette["is_dark"] and role in ("cover", "section")) else palette["accent_text_rgb"]
            add_styled_text(p, title_str, fonts["title_latin"], fonts["title_cjk"], t_pt, title_color, bold=True)
            if t_over:
                overflow_warnings.append({"slide_number": s_idx, "slot": "title", "chosen_font_pt": t_pt, "advice": "Shorten slide title to 1-2 crisp lines."})

        # 2. Subtitle (cover / section)
        subtitle_str = str(s_spec.get("subtitle") or "").strip()
        if subtitle_str:
            sub_ph = find_placeholder(slide, (PP_PLACEHOLDER.SUBTITLE, PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT), used_phs)
            if sub_ph is not None and is_usable_box(sub_ph, 1.5, 0.35):
                used_phs.add(sub_ph.placeholder_format.idx)
                used_native_ph_count += 1
                sw, sh = sub_ph.width / EMU_PER_INCH, sub_ph.height / EMU_PER_INCH
                s_tf = sub_ph.text_frame
            else:
                sw, sh = safe_c["width_in"] * 0.85, 1.15
                sub_top = min(slide_h - sh - 0.35, max(slide_h * 0.54, actual_title_bottom_in + 0.22))
                tb = slide.shapes.add_textbox(
                    Inches(safe_c["left_in"] + safe_c["width_in"] * 0.075),
                    Inches(sub_top),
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
                suppress_native_bullet(p, 0, False)
                sub_pt = subtitle_pt_primary if li == 0 else max(13.0, subtitle_pt_primary - 2.0)
                add_styled_text(p, line.strip(), fonts["body_latin"], fonts["body_cjk"], sub_pt, palette["text_rgb"], bold=(li == 0))

        # 3. Callout geometry reservation (strictly clear of top OR bottom titles and above footer)
        callout_str = str(s_spec.get("callout") or "").strip()
        callout_h = 0.50 if (callout_str and role != "cover") else 0.0
        content_left = safe_c["left_in"]
        content_top = safe_c["top_in"]
        safe_bottom_limit = min(safe_c["top_in"] + safe_c["height_in"], fallback_footer_top - 0.08, slide_h - max(0.46, footer_clearance))
        if role not in ("cover", "section") and actual_title_bottom_in > 0:
            if actual_title_top_in < slide_h * 0.45:
                content_top = max(content_top, actual_title_bottom_in + 0.12)
            else:
                # Bottom-titled layout (e.g., PowerPoint Picture with Caption): place primary visual above title
                safe_bottom_limit = min(safe_bottom_limit, actual_title_top_in - 0.10)
        callout_top = safe_bottom_limit - callout_h if callout_h > 0 else safe_bottom_limit
        max_content_bottom = (callout_top - 0.14) if callout_h > 0 else safe_bottom_limit
        content_w = safe_c["width_in"]
        content_h = max(0.8, max_content_bottom - content_top)

        # 4. Body / Two-Column / Picture-Caption / Figures / Table
        left_col = dict(s_spec["left_column"]) if isinstance(s_spec.get("left_column"), dict) else None
        right_col = dict(s_spec["right_column"]) if isinstance(s_spec.get("right_column"), dict) else None
        bullets = normalize_bullets(s_spec.get("bullets"))
        figures = list(s_spec.get("figures") or [])
        table_spec = s_spec.get("table")
        slide_heading = str(s_spec.get("heading") or "").strip() or None

        # Never silently drop top-level content when combined with left_column/right_column
        if (left_col or right_col) and (bullets or figures or table_spec or slide_heading):
            if left_col and not right_col:
                right_col = {}
                if slide_heading:
                    right_col["heading"] = slide_heading
                if bullets:
                    right_col["bullets"] = bullets
                if figures:
                    right_col["figures"] = figures
                if table_spec:
                    right_col["table"] = table_spec
                change_records.append({"slide_number": s_idx, "category": "mixed_top_level_routed", "action": "Routed top-level slide content into empty right_column to prevent silent drop."})
            elif right_col and not left_col:
                left_col = {}
                if slide_heading:
                    left_col["heading"] = slide_heading
                if bullets:
                    left_col["bullets"] = bullets
                if figures:
                    left_col["figures"] = figures
                if table_spec:
                    left_col["table"] = table_spec
                change_records.append({"slide_number": s_idx, "category": "mixed_top_level_routed", "action": "Routed top-level slide content into empty left_column to prevent silent drop."})
            else:
                if bullets:
                    left_col["bullets"] = normalize_bullets(left_col.get("bullets")) + bullets
                if slide_heading and not left_col.get("heading"):
                    left_col["heading"] = slide_heading
                if figures:
                    right_col["figures"] = list(right_col.get("figures") or []) + figures
                if table_spec and not right_col.get("table"):
                    right_col["table"] = table_spec
                change_records.append({"slide_number": s_idx, "category": "mixed_top_level_merged", "action": "Merged top-level bullets/figures/table into columns to prevent silent content loss."})
            bullets, figures, table_spec, slide_heading = [], [], None, None

        rendered_figs: list[dict[str, Any]] = []
        rendered_tables: list[dict[str, Any]] = []

        if left_col or right_col:
            # Collect ONLY usable column placeholders (>= 1.5 x 1.0 in) BEFORE touching used_phs
            # (prevents short Comparison subheader placeholders from leaking or starving the real right column)
            cand_phs = [
                ph for ph in slide.placeholders
                if ph.placeholder_format.idx not in used_phs
                and ph.placeholder_format.type in (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT, PP_PLACEHOLDER.PICTURE)
                and is_usable_box(ph, 1.5, 1.0)
            ]
            cand_phs.sort(key=lambda p: (p.left, p.top))
            col_phs = cand_phs[:2]

            gutter = max(0.22, fig_gutter_cfg)
            half_w = (content_w - gutter) / 2.0
            left_box = (content_left, content_top, half_w, content_h)
            right_box = (content_left + half_w + gutter, content_top, half_w, content_h)

            both_cols = bool(left_col and right_col)
            # Determine if native placeholders truly represent two non-overlapping columns
            valid_two_ph = (
                len(col_phs) >= 2
                and (col_phs[0].width / EMU_PER_INCH) <= content_w * 0.58
                and (col_phs[1].width / EMU_PER_INCH) <= content_w * 0.58
                and ((col_phs[0].left + col_phs[0].width) / EMU_PER_INCH) <= (col_phs[1].left / EMU_PER_INCH) + 0.05
            )

            col_assignments = [
                (left_col, col_phs[0] if len(col_phs) >= 1 else None, left_box, "left_column"),
                (right_col, col_phs[1] if valid_two_ph else None, right_box, "right_column"),
            ]

            for col_spec, ph_obj, fb_box, col_label in col_assignments:
                if not col_spec:
                    continue
                if ph_obj is not None and (not both_cols or valid_two_ph):
                    ph_top = max(ph_obj.top / EMU_PER_INCH, content_top)
                    clamped_h = max(0.8, min(ph_obj.height / EMU_PER_INCH, max_content_bottom - ph_top))
                    ph_w = ph_obj.width / EMU_PER_INCH
                    if both_cols and ph_w > content_w * 0.58:
                        box = fb_box
                    else:
                        box = (ph_obj.left / EMU_PER_INCH, ph_top, ph_w, clamped_h)
                else:
                    # Single full-width placeholder on a 2-column fallback: clamp cleanly to fb_box (left_box)
                    box = fb_box

                c_figs = col_spec.get("figures") or []
                c_tbl = col_spec.get("table")
                if c_figs:
                    rendered_figs.extend(c_figs)
                if isinstance(c_tbl, dict):
                    rendered_tables.append(c_tbl)

                used_n = render_zone_content(
                    slide=slide,
                    box=box,
                    ph_obj=ph_obj,
                    bullets=normalize_bullets(col_spec.get("bullets")),
                    figures=c_figs,
                    table_spec=c_tbl,
                    heading=str(col_spec.get("heading") or "").strip() or None,
                    fonts=fonts,
                    palette=palette,
                    body_ladder=body_ladder,
                    body_min=body_min,
                    raster_dir=raster_dir,
                    slide_num=s_idx,
                    slot_label=col_label,
                    fig_records=fig_records,
                    overflow_warnings=overflow_warnings,
                    change_records=change_records,
                    spacing_cfg=spacing_cfg,
                    table_cfg=table_cfg,
                    sub_min_pt=sub_min,
                )
                if used_n and ph_obj is not None:
                    used_phs.add(ph_obj.placeholder_format.idx)
                used_native_ph_count += used_n

        elif bullets or figures or table_spec or slide_heading:
            # Special dedicated handling for Picture-with-Caption layouts having BOTH PICTURE and BODY placeholders
            pic_ph = find_placeholder(slide, (PP_PLACEHOLDER.PICTURE,), used_phs)
            body_ph_cap = find_placeholder(slide, (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT), used_phs)
            if pic_ph is not None and is_usable_box(pic_ph, 1.5, 1.0) and figures and bullets and not table_spec and body_ph_cap is not None and is_usable_box(body_ph_cap, 1.5, 0.50):
                p_top = pic_ph.top / EMU_PER_INCH
                p_h = max(0.80, min(pic_ph.height / EMU_PER_INCH, max_content_bottom - p_top))
                p_box = (pic_ph.left / EMU_PER_INCH, p_top, pic_ph.width / EMU_PER_INCH, p_h)
                sp_p = pic_ph._element
                if sp_p.getparent() is not None:
                    sp_p.getparent().remove(sp_p)
                place_figures_in_box(slide, figures, p_box, fonts, palette["caption_rgb"], raster_dir, s_idx, fig_records, change_records, gutter_in=fig_gutter_cfg)
                rendered_figs.extend(figures)
                b_top = body_ph_cap.top / EMU_PER_INCH
                b_limit = max_content_bottom if (callout_h > 0 and b_top < callout_top) else (fallback_footer_top - 0.06)
                b_h = max(0.50, min(body_ph_cap.height / EMU_PER_INCH, b_limit - b_top))
                b_box = (body_ph_cap.left / EMU_PER_INCH, b_top, body_ph_cap.width / EMU_PER_INCH, b_h)
                used_n = render_zone_content(
                    slide=slide,
                    box=b_box,
                    ph_obj=body_ph_cap,
                    bullets=bullets,
                    figures=[],
                    table_spec=None,
                    heading=slide_heading,
                    fonts=fonts,
                    palette=palette,
                    body_ladder=body_ladder,
                    body_min=body_min,
                    raster_dir=raster_dir,
                    slide_num=s_idx,
                    slot_label="caption_body",
                    fig_records=fig_records,
                    overflow_warnings=overflow_warnings,
                    change_records=change_records,
                    spacing_cfg=spacing_cfg,
                    table_cfg=table_cfg,
                    sub_min_pt=sub_min,
                )
                if used_n:
                    used_phs.add(body_ph_cap.placeholder_format.idx)
                used_native_ph_count += used_n
            else:
                wanted = (PP_PLACEHOLDER.PICTURE, PP_PLACEHOLDER.OBJECT, PP_PLACEHOLDER.BODY) if (figures and not bullets and not table_spec) else (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT)
                body_ph = find_placeholder(slide, wanted, used_phs)
                if body_ph is not None and is_usable_box(body_ph, 1.5, 0.65):
                    by = body_ph.top / EMU_PER_INCH
                    bh = max(0.65, min(body_ph.height / EMU_PER_INCH, max_content_bottom - by))
                    box = (body_ph.left / EMU_PER_INCH, by, body_ph.width / EMU_PER_INCH, bh)
                else:
                    body_ph = None
                    box = (content_left, content_top, content_w, content_h)
                if figures:
                    rendered_figs.extend(figures)
                if isinstance(table_spec, dict):
                    rendered_tables.append(table_spec)
                used_n = render_zone_content(
                    slide=slide,
                    box=box,
                    ph_obj=body_ph,
                    bullets=bullets,
                    figures=figures,
                    table_spec=table_spec,
                    heading=slide_heading,
                    fonts=fonts,
                    palette=palette,
                    body_ladder=body_ladder,
                    body_min=body_min,
                    raster_dir=raster_dir,
                    slide_num=s_idx,
                    slot_label="body",
                    fig_records=fig_records,
                    overflow_warnings=overflow_warnings,
                    change_records=change_records,
                    spacing_cfg=spacing_cfg,
                    table_cfg=table_cfg,
                    sub_min_pt=sub_min,
                )
                if used_n and body_ph is not None:
                    used_phs.add(body_ph.placeholder_format.idx)
                used_native_ph_count += used_n

        # 5. Callout takeaway bar (aligned with audit_output.py min_body_font_pt >= 11.0pt)
        if callout_h > 0:
            bar = slide.shapes.add_textbox(Inches(content_left), Inches(callout_top), Inches(content_w), Inches(callout_h))
            bar.fill.solid()
            bar.fill.fore_color.rgb = palette["callout_bg"]
            bar.line.color.rgb = palette["callout_border"]
            bar.line.width = Pt(1.0)
            tf = bar.text_frame
            tf.word_wrap = True
            tf.vertical_anchor = MSO_ANCHOR.MIDDLE
            tf.margin_left = Inches(0.12)
            tf.margin_right = Inches(0.12)
            p = tf.paragraphs[0]
            suppress_native_bullet(p, 0, False)
            c_pt, _, _ = choose_fitted_font_pt([{"text": callout_str, "level": 0}], content_w - 0.16, callout_h, [12.0, 11.5, 11.0], 11.0, line_spacing=1.1, space_after_pt=0, bold_all=True)
            add_styled_text(p, callout_str, fonts["body_latin"], fonts["body_cjk"], c_pt, palette["callout_text"], bold=True)

        # 6. Consistent footer & slide number on non-cover slides
        if role != "cover":
            if footer_text:
                f_ph = find_placeholder(slide, (PP_PLACEHOLDER.FOOTER,), used_phs)
                if f_ph is not None and f_ph.has_text_frame and is_usable_box(f_ph, 1.0, 0.18):
                    used_phs.add(f_ph.placeholder_format.idx)
                    f_tf = f_ph.text_frame
                else:
                    f_w = max(2.0, (footer_right_limit - footer_left_offset) - 0.90)
                    ftb = slide.shapes.add_textbox(Inches(footer_left_offset), Inches(fallback_footer_top), Inches(f_w), Inches(0.28))
                    f_tf = ftb.text_frame
                f_tf.clear()
                f_tf.word_wrap = True
                p = f_tf.paragraphs[0]
                p.alignment = PP_ALIGN.LEFT
                suppress_native_bullet(p, 0, False)
                r = p.add_run()
                r.text = footer_text
                set_run_fonts(r, fonts["body_latin"], fonts["body_cjk"], footer_pt, palette["caption_rgb"], bold=False)

            if show_slide_numbers:
                n_ph = find_placeholder(slide, (PP_PLACEHOLDER.SLIDE_NUMBER,), used_phs)
                if n_ph is not None and n_ph.has_text_frame and is_usable_box(n_ph, 0.40, 0.18):
                    used_phs.add(n_ph.placeholder_format.idx)
                    n_tf = n_ph.text_frame
                else:
                    ntb = slide.shapes.add_textbox(Inches(footer_right_limit - 0.78), Inches(fallback_footer_top), Inches(0.78), Inches(0.28))
                    n_tf = ntb.text_frame
                n_tf.clear()
                p = n_tf.paragraphs[0]
                p.alignment = PP_ALIGN.RIGHT
                suppress_native_bullet(p, 0, False)
                r = p.add_run()
                r.text = f"{s_idx} / {len(slides_spec)}"
                set_run_fonts(r, fonts["body_latin"], fonts["body_cjk"], footer_pt, palette["caption_rgb"], bold=False)

        # Remove ALL remaining unused placeholders (preventing empty date/footer/prompt stubs)
        remove_unused_placeholders(slide, used_phs)

        # 7. Speaker notes
        notes_str = str(s_spec.get("notes") or s_spec.get("speaker_notes") or "").strip()
        if notes_str:
            ns = slide.notes_slide
            if ns and ns.notes_text_frame:
                ns.notes_text_frame.text = notes_str

        # Collect figure/table refs strictly from actually rendered zones
        fig_ref_ids = [str(f.get("fig_id") or Path(str(f.get("path", ""))).stem) for f in rendered_figs if isinstance(f, dict)]
        tbl_ref_ids = [str(t_obj.get("caption") or "Table") for t_obj in rendered_tables if isinstance(t_obj, dict)]

        slide_records.append(
            {
                "slide_number": s_idx,
                "slide_id": s_spec.get("slide_id") or f"S{s_idx:02d}",
                "layout_idx": layout_idx,
                "layout_name": layout.name,
                "requested_role": role,
                "effective_bg_hex": palette["bg_hex"],
                "is_dark_bg": palette["is_dark"],
                "native_placeholders_used": used_native_ph_count,
                "title": title_str,
                "claim": str(s_spec.get("claim") or title_str),
                "narrative_role": str(s_spec.get("narrative_role") or role),
                "duration_seconds": s_spec.get("duration_seconds"),
                "figure_refs": fig_ref_ids,
                "table_refs": tbl_ref_ids,
                "notes_present": bool(notes_str),
                "source_refs": s_spec.get("source_refs") or [],
                "source_quotes": s_spec.get("source_quotes") or [],
            }
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_path))

    manifest = {
        "template_path": str(tpl_path),
        "output_pptx": str(out_path),
        "slide_dimensions_in": [round(slide_w, 3), round(slide_h, 3)],
        "total_slides": len(slide_records),
        "theme_name": theme.get("theme_name"),
        "resolved_fonts": fonts,
        "slides": slide_records,
        "figures": fig_records,
        "overflow_warnings": overflow_warnings,
        "change_records": change_records,
        "spec_uncertainty": spec.get("uncertainty") or [],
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
