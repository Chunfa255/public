#!/usr/bin/env python3
"""Step 5b: Non-blocking (advisory) XML, visual PNG, contrast, placeholder, and contract auditor."""

from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import argparse
import io
import json
import math
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageStat  # type: ignore
from pptx import Presentation  # type: ignore
from pptx.dml.color import RGBColor  # type: ignore
from pptx.enum.dml import MSO_FILL  # type: ignore
from pptx.enum.shapes import MSO_SHAPE_TYPE  # type: ignore

EMU_PER_INCH = 914400.0
CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]")
PROMPT_STUB_RE = re.compile(r"^(click to add|单击此处添加|点击添加)", re.I)
FORBIDDEN_TOKEN_RE = re.compile(
    r"(?:\b(?:TODO|TBD|FIXME|XXX)\b|(?:\[|<)\s*placeholder\s*(?:\]|>)|^\s*placeholder\s*$|\bplaceholder\s+(?:text|figure|image|title|content)\b|\blorem\s+ipsum\b|\[insert\s+[^\]]+\]|click\s+to\s+add|单击此处添加|点击添加)",
    re.I,
)
FIG_REF_RE = re.compile(r"(?:\b(?:Fig(?:ure)?|Table)\.?\s*[S]?\d+|(?:图|表)\s*[S]?\d+)", re.I)
NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
}


def load_presentation_safe(path: Path) -> Any:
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


def hex_to_rgb(hex_str: str | None, fallback: tuple[int, int, int] = (255, 255, 255)) -> RGBColor:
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


def extract_theme_signature(prs: Any) -> dict[str, Any]:
    sig: dict[str, Any] = {"theme_name": None, "colors": {}, "clr_map": {}, "fonts": {}}
    try:
        master = prs.slide_masters[0]
        try:
            m_xml = ET.fromstring(master.part.blob)
            cmap = m_xml.find(".//p:clrMap", NS)
            if cmap is not None:
                sig["clr_map"] = dict(cmap.attrib)
        except Exception:
            pass
        for rel in master.part.rels.values():
            if "theme" in str(rel.reltype).lower():
                root = ET.fromstring(rel.target_part.blob)
                sig["theme_name"] = root.attrib.get("name")
                clr_scheme = root.find(".//a:clrScheme", NS)
                if clr_scheme is not None:
                    for child in clr_scheme:
                        tag = child.tag.split("}")[-1]
                        srgb = child.find("a:srgbClr", NS)
                        sys_clr = child.find("a:sysClr", NS)
                        if srgb is not None and srgb.attrib.get("val"):
                            sig["colors"][tag] = "#" + srgb.attrib["val"].upper()
                        elif sys_clr is not None:
                            val = sys_clr.attrib.get("lastClr") or sys_clr.attrib.get("val")
                            if val:
                                sig["colors"][tag] = "#" + val.upper() if len(val) == 6 else val
                f_scheme = root.find(".//a:fontScheme", NS)
                if f_scheme is not None:
                    for grp in ("majorFont", "minorFont"):
                        lat = f_scheme.find(f"a:{grp}/a:latin", NS)
                        if lat is not None and lat.attrib.get("typeface"):
                            sig["fonts"][grp] = lat.attrib["typeface"]
                break
    except Exception:
        pass
    return sig


def resolve_effective_bg_rgb(slide: Any, theme_sig: dict[str, Any]) -> RGBColor:
    colors = theme_sig.get("colors") or {}
    eff_map = dict(theme_sig.get("clr_map") or {})
    # Merge layout/slide <p:clrMapOvr><a:overrideClrMapping .../> before resolving bg or bg1
    for ovr_obj in (slide.slide_layout, slide):
        try:
            r_ovr = ET.fromstring(ovr_obj.part.blob)
            ovr = r_ovr.find(".//p:clrMapOvr/a:overrideClrMapping", NS)
            if ovr is not None:
                eff_map.update(ovr.attrib)
        except Exception:
            pass
    for part_obj in (slide, slide.slide_layout, slide.slide_layout.slide_master):
        try:
            root = ET.fromstring(part_obj.part.blob)
            bg = root.find(".//p:cSld/p:bg", NS)
            if bg is None:
                continue
            for node in bg.iter():
                tag = node.tag.split("}")[-1] if isinstance(node.tag, str) else ""
                if tag == "srgbClr" and node.attrib.get("val"):
                    return hex_to_rgb(node.attrib["val"])
                if tag == "schemeClr" and node.attrib.get("val"):
                    key = eff_map.get(node.attrib["val"], node.attrib["val"])
                    if key in colors:
                        return hex_to_rgb(colors[key])
        except Exception:
            continue
    bg1_key = eff_map.get("bg1", "lt1")
    return hex_to_rgb(colors.get(bg1_key) or colors.get("lt1"), (255, 255, 255))


def normalize_fig_ref(raw: str) -> str:
    s = raw.lower().replace("figure", "fig")
    s = re.sub(r"[\s.]+", "", s)
    return s


def visual_char_units(text: str) -> float:
    u = 0.0
    for ch in text:
        if CJK_RE.match(ch):
            u += 1.04
        elif ch.isspace():
            u += 0.28
        elif ch.isupper():
            u += 0.65
        else:
            u += 0.52
    return u


def estimate_text_frame_overflow(sh: Any, bw: float, bh: float) -> tuple[bool, float]:
    """Independent XML check for vertical overflow of a text shape."""
    usable_w_pt = max(36.0, (bw - 0.16) * 72.0)
    usable_h_pt = max(18.0, (bh - 0.08) * 72.0)
    est_h_pt = 0.0
    for p in sh.text_frame.paragraphs:
        txt = p.text.strip()
        if not txt:
            continue
        pt = 14.0
        for r in p.runs:
            if r.text.strip() and r.font.size is not None:
                pt = r.font.size.pt
                break
        lines = 0
        for sub in txt.splitlines() or [txt]:
            lines += max(1, math.ceil((visual_char_units(sub) * pt) / usable_w_pt))
        est_h_pt += lines * pt * 1.15 + 3.0
    return (est_h_pt > usable_h_pt * 1.18), round(est_h_pt / 72.0, 2)


def box_overlap_ratio(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    min_area = min((ax1 - ax0) * (ay1 - ay0), (bx1 - bx0) * (by1 - by0))
    return inter / min_area if min_area > 0 else 0.0


def audit_pptx_xml(
    pptx_path: Path,
    template_path: Path | None,
    manifest: dict[str, Any] | None,
    thresholds: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    slide_picture_boxes: list[dict[str, Any]] = []

    prs = Presentation(str(pptx_path))
    w_in = prs.slide_width / EMU_PER_INCH
    h_in = prs.slide_height / EMU_PER_INCH
    out_theme = extract_theme_signature(prs)

    tpl_match = True
    theme_match = True
    tpl_layouts: set[str] = set()
    tpl_sample_titles: set[str] = set()
    if template_path and template_path.is_file():
        tpl = load_presentation_safe(template_path)
        tw, th = tpl.slide_width / EMU_PER_INCH, tpl.slide_height / EMU_PER_INCH
        tpl_match = abs(w_in - tw) < 0.02 and abs(h_in - th) < 0.02
        tpl_layouts = {lay.name for lay in tpl.slide_layouts}
        tpl_theme = extract_theme_signature(tpl)
        if tpl_theme.get("colors") and out_theme.get("colors") != tpl_theme.get("colors"):
            theme_match = False
            errors.append(
                {
                    "slide": 0,
                    "code": "theme_inheritance_mismatch",
                    "message": "Output PPTX theme color scheme differs from target template; verify Presentation(template_path) inheritance.",
                }
            )
        if not tpl_match:
            errors.append(
                {
                    "slide": 0,
                    "code": "template_dimension_mismatch",
                    "message": f"Output {w_in:.2f}x{h_in:.2f}in differs from template {tw:.2f}x{th:.2f}in.",
                }
            )
        for s_old in tpl.slides:
            if s_old.shapes.title and s_old.shapes.title.has_text_frame:
                tt = s_old.shapes.title.text_frame.text.strip()
                if len(tt) >= 8:
                    tpl_sample_titles.add(tt)

    oob_tol = float(thresholds.get("out_of_bounds_tol_in", 0.06))
    ov_warn = float(thresholds.get("overlap_area_warn_ratio", 0.05))
    ov_err = float(thresholds.get("overlap_area_error_ratio", 0.15))
    min_body_pt = float(thresholds.get("min_body_font_pt", 11.0))
    min_cap_pt = float(thresholds.get("min_caption_font_pt", 9.0))
    ar_warn = float(thresholds.get("aspect_distortion_warn_pct", 3.0))
    ar_err = float(thresholds.get("aspect_distortion_error_pct", 6.0))
    jitter_warn = float(thresholds.get("title_anchor_jitter_warn_in", 0.18))
    min_contrast = float(thresholds.get("min_wcag_contrast_ratio", 4.5))

    non_blank_slides = 0
    master_inherited_slides = 0
    notes_present_count = 0
    max_dist_pct = 0.0
    title_tops: list[float] = []
    layouts_used: dict[str, int] = {}
    body_fig_refs: set[str] = set()
    caption_fig_labels: set[str] = set()
    manifest_overflow_slides = {int(ow.get("slide_number", 0)) for ow in (manifest.get("overflow_warnings") or [])} if manifest else set()

    for s_idx, slide in enumerate(prs.slides, 1):
        lname = slide.slide_layout.name
        layouts_used[lname] = layouts_used.get(lname, 0) + 1
        if (not tpl_layouts or lname in tpl_layouts) and theme_match:
            master_inherited_slides += 1
        if "blank" not in lname.lower() and "空白" not in lname:
            non_blank_slides += 1

        slide_bg_rgb = resolve_effective_bg_rgb(slide, out_theme)

        notes_txt = ""
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            notes_txt = slide.notes_slide.notes_text_frame.text.strip()
        if notes_txt:
            notes_present_count += 1
            m_tok = FORBIDDEN_TOKEN_RE.search(notes_txt)
            if m_tok:
                errors.append(
                    {
                        "slide": s_idx,
                        "code": "placeholder_token_leak",
                        "shape": "speaker_notes",
                        "message": f"Speaker notes contain unfinished placeholder token '{m_tok.group(0)}'.",
                    }
                )

        boxes: list[tuple[str, tuple[float, float, float, float]]] = []
        for sh in slide.shapes:
            x0 = (sh.left or 0) / EMU_PER_INCH
            y0 = (sh.top or 0) / EMU_PER_INCH
            bw = (sh.width or 0) / EMU_PER_INCH
            bh = (sh.height or 0) / EMU_PER_INCH
            x1 = x0 + bw
            y1 = y0 + bh

            if bw > w_in * 0.95 and bh > h_in * 0.95:
                continue

            if x0 < -oob_tol or y0 < -oob_tol or x1 > w_in + oob_tol or y1 > h_in + oob_tol:
                errors.append(
                    {
                        "slide": s_idx,
                        "code": "shape_out_of_bounds",
                        "shape": sh.name,
                        "message": f"Shape '{sh.name}' bbox=({x0:.2f},{y0:.2f},{x1:.2f},{y1:.2f})in exceeds slide ({w_in:.2f}x{h_in:.2f}in).",
                    }
                )

            if sh == slide.shapes.title:
                if s_idx > 1:
                    title_tops.append(y0)
                if sh.has_text_frame and sh.text_frame.text.strip() in tpl_sample_titles:
                    errors.append(
                        {
                            "slide": s_idx,
                            "code": "template_sample_slide_leak",
                            "shape": sh.name,
                            "message": f"Slide title matches leftover template sample title '{sh.text_frame.text.strip()[:50]}'.",
                        }
                    )

            is_pic_shape = sh.shape_type == MSO_SHAPE_TYPE.PICTURE or (getattr(sh, "is_placeholder", False) and hasattr(sh, "image"))
            if is_pic_shape:
                try:
                    nw, nh = sh.image.size
                    cl = float(getattr(sh, "crop_left", 0.0) or 0.0)
                    cr = float(getattr(sh, "crop_right", 0.0) or 0.0)
                    ct = float(getattr(sh, "crop_top", 0.0) or 0.0)
                    cb = float(getattr(sh, "crop_bottom", 0.0) or 0.0)
                    vis_w = max(1.0, nw * max(0.05, 1.0 - cl - cr))
                    vis_h = max(1.0, nh * max(0.05, 1.0 - ct - cb))
                    nat_ar = vis_w / vis_h
                    ren_ar = bw / bh if bh else 1.0
                    dist_pct = abs(ren_ar - nat_ar) / nat_ar * 100.0
                    max_dist_pct = max(max_dist_pct, dist_pct)
                    if dist_pct >= ar_err:
                        errors.append(
                            {
                                "slide": s_idx,
                                "code": "image_aspect_distortion",
                                "shape": sh.name,
                                "message": f"Picture '{sh.name}' distorted by {dist_pct:.1f}% (natural AR={nat_ar:.2f}, rendered AR={ren_ar:.2f}).",
                            }
                        )
                    elif dist_pct >= ar_warn:
                        warnings.append(
                            {
                                "slide": s_idx,
                                "code": "image_aspect_distortion_warn",
                                "shape": sh.name,
                                "message": f"Picture '{sh.name}' slight aspect distortion ({dist_pct:.1f}%).",
                            }
                        )
                except Exception:
                    pass
                slide_picture_boxes.append(
                    {
                        "slide": s_idx,
                        "shape": sh.name,
                        "norm_bbox": [x0 / w_in, y0 / h_in, x1 / w_in, y1 / h_in],
                    }
                )
                boxes.append((sh.name, (x0, y0, x1, y1)))
            elif sh.has_table:
                tbl = sh.table
                for r_obj in tbl.rows:
                    for cell in r_obj.cells:
                        ctxt = cell.text.strip()
                        if not ctxt:
                            continue
                        m_tok = FORBIDDEN_TOKEN_RE.search(ctxt)
                        if m_tok:
                            errors.append(
                                {
                                    "slide": s_idx,
                                    "code": "placeholder_token_leak",
                                    "shape": sh.name,
                                    "message": f"Table '{sh.name}' contains unfinished token '{m_tok.group(0)}'.",
                                }
                            )
                        # Check explicit cell text vs cell solid fill contrast
                        try:
                            if cell.fill.type == MSO_FILL.SOLID and cell.fill.fore_color.rgb is not None:
                                cbg = cell.fill.fore_color.rgb
                                for p in cell.text_frame.paragraphs:
                                    for r in p.runs:
                                        if r.text.strip() and r.font.color and r.font.color.type is not None:
                                            try:
                                                fg = r.font.color.rgb
                                                if fg is not None and contrast_ratio(fg, cbg) < 3.5:
                                                    warnings.append(
                                                        {
                                                            "slide": s_idx,
                                                            "code": "low_color_contrast",
                                                            "shape": sh.name,
                                                            "message": f"Table cell text '{ctxt[:25]}' has low contrast ({contrast_ratio(fg, cbg)}:1).",
                                                        }
                                                    )
                                                    break
                                            except Exception:
                                                pass
                        except Exception:
                            pass
                boxes.append((sh.name, (x0, y0, x1, y1)))
            elif sh.has_text_frame:
                full_txt = sh.text_frame.text.strip()
                if not full_txt:
                    continue
                if bw < 0.35 or bh < 0.18:
                    errors.append(
                        {
                            "slide": s_idx,
                            "code": "collapsed_text_box",
                            "shape": sh.name,
                            "message": f"Text shape '{sh.name}' has collapsed geometry ({bw:.2f}x{bh:.2f}in).",
                        }
                    )
                if PROMPT_STUB_RE.match(full_txt):
                    errors.append(
                        {
                            "slide": s_idx,
                            "code": "untouched_placeholder_stub",
                            "shape": sh.name,
                            "message": f"Placeholder '{sh.name}' still contains default prompt text.",
                        }
                    )
                else:
                    m_tok = FORBIDDEN_TOKEN_RE.search(full_txt)
                    if m_tok:
                        errors.append(
                            {
                                "slide": s_idx,
                                "code": "placeholder_token_leak",
                                "shape": sh.name,
                                "message": f"Shape '{sh.name}' contains unfinished token '{m_tok.group(0)}'.",
                            }
                        )

                # Determine effective background of this shape (solid fill overrides slide background)
                eff_bg = slide_bg_rgb
                try:
                    if sh.fill.type == MSO_FILL.SOLID and sh.fill.fore_color.rgb is not None:
                        eff_bg = sh.fill.fore_color.rgb
                except Exception:
                    pass

                is_footer_or_caption = (
                    (y0 > h_in * 0.86)
                    or (bh <= 0.45 and len(full_txt) < 180)
                    or bool(re.match(r"^(?:(?:Fig(?:ure)?|Table|Source)\b|图|表|来源)", full_txt, re.I))
                )
                min_allowed = min_cap_pt if is_footer_or_caption else min_body_pt
                smallest_pt = None
                low_contrast_flagged = False
                for p in sh.text_frame.paragraphs:
                    for r in p.runs:
                        if not r.text.strip():
                            continue
                        pt = r.font.size.pt if r.font.size is not None else None
                        if pt is not None and (smallest_pt is None or pt < smallest_pt):
                            smallest_pt = pt
                        if not low_contrast_flagged and r.font.color and r.font.color.type is not None:
                            try:
                                fg = r.font.color.rgb
                                if fg is not None:
                                    cr = contrast_ratio(fg, eff_bg)
                                    req_cr = 3.0 if (pt is not None and pt >= 18.0) else min_contrast
                                    if cr < req_cr:
                                        warnings.append(
                                            {
                                                "slide": s_idx,
                                                "code": "low_color_contrast",
                                                "shape": sh.name,
                                                "message": f"Text in '{sh.name}' has low contrast ({cr}:1 < {req_cr}:1 against background).",
                                            }
                                        )
                                        low_contrast_flagged = True
                            except Exception:
                                pass

                if smallest_pt is not None and smallest_pt < min_allowed:
                    warnings.append(
                        {
                            "slide": s_idx,
                            "code": "font_below_readability_floor",
                            "shape": sh.name,
                            "message": f"Text in '{sh.name}' uses {smallest_pt:.1f}pt (< {min_allowed:.1f}pt floor).",
                        }
                    )

                # Independent XML text-frame vertical overflow check (when not already flagged by manifest)
                if not is_footer_or_caption and s_idx not in manifest_overflow_slides and bh >= 0.6:
                    ovf, est_h = estimate_text_frame_overflow(sh, bw, bh)
                    if ovf:
                        warnings.append(
                            {
                                "slide": s_idx,
                                "code": "estimated_text_overflow",
                                "shape": sh.name,
                                "message": f"Shape '{sh.name}' estimated text height ({est_h}in) exceeds box height ({bh:.2f}in).",
                            }
                        )

                for m in FIG_REF_RE.findall(full_txt):
                    norm_ref = normalize_fig_ref(m)
                    if is_footer_or_caption or full_txt.lower().startswith(("fig", "table", "图", "表")):
                        caption_fig_labels.add(norm_ref)
                    else:
                        body_fig_refs.add(norm_ref)
                boxes.append((sh.name, (x0, y0, x1, y1)))

        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                ov = box_overlap_ratio(boxes[i][1], boxes[j][1])
                if ov >= ov_err:
                    errors.append(
                        {
                            "slide": s_idx,
                            "code": "shape_overlap",
                            "message": f"Shapes '{boxes[i][0]}' and '{boxes[j][0]}' overlap significantly ({ov*100:.1f}%).",
                        }
                    )
                elif ov >= ov_warn:
                    warnings.append(
                        {
                            "slide": s_idx,
                            "code": "shape_overlap_minor",
                            "message": f"Minor overlap ({ov*100:.1f}%) between '{boxes[i][0]}' and '{boxes[j][0]}'.",
                        }
                    )

    if len(title_tops) >= 3:
        jitter = max(title_tops) - min(title_tops)
        if jitter > jitter_warn:
            warnings.append(
                {
                    "slide": 0,
                    "code": "title_anchor_inconsistency",
                    "message": f"Content slide title Y-position varies by {jitter:.2f}in across deck (>{jitter_warn}in).",
                }
            )

    if manifest and manifest.get("overflow_warnings"):
        for ow in manifest["overflow_warnings"]:
            warnings.append(
                {
                    "slide": ow.get("slide_number", 0),
                    "code": "estimated_text_overflow",
                    "message": f"Slot '{ow.get('slot')}' may overflow at {ow.get('chosen_font_pt')}pt: {ow.get('advice')}",
                }
            )

    unmatched_refs = sorted(r for r in body_fig_refs if caption_fig_labels and r not in caption_fig_labels)
    if unmatched_refs:
        warnings.append(
            {
                "slide": 0,
                "code": "figure_ref_caption_mismatch",
                "message": f"Body text references {unmatched_refs} not matched by slide figure/table captions (verify intentional paper citation).",
            }
        )

    summary = {
        "slide_count": len(prs.slides),
        "slide_dimensions_in": [round(w_in, 3), round(h_in, 3)],
        "template_dimensions_match": tpl_match,
        "theme_inheritance_match": theme_match,
        "master_inheritance_verified": bool(tpl_match and theme_match and master_inherited_slides == len(prs.slides)),
        "master_inherited_slides": master_inherited_slides,
        "non_blank_layout_slides": non_blank_slides,
        "layouts_used": layouts_used,
        "notes_coverage": f"{notes_present_count}/{len(prs.slides)}",
        "max_aspect_distortion_pct": round(max_dist_pct, 2),
    }
    return summary, errors, warnings, slide_picture_boxes


def audit_rendered_pngs(
    previews_dir: Path | None,
    render_report: dict[str, Any] | None,
    slide_picture_boxes: list[dict[str, Any]],
    thresholds: dict[str, Any],
    expected_slide_count: int | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    vis_summary: dict[str, Any] = {"checked_pngs": 0}

    if render_report:
        vis_summary["render_status"] = render_report.get("render_status")
        vis_summary["pdf_page_count_match"] = render_report.get("page_count_match")
        vis_summary["pdf_font_substitutions"] = [s.get("declared_font") for s in render_report.get("font_substitutions", [])]
        if render_report.get("render_status") == "completed" and not render_report.get("page_count_match"):
            errors.append(
                {
                    "slide": 0,
                    "code": "pdf_page_count_mismatch",
                    "message": f"PPTX has {render_report.get('pptx_slide_count')} slides but exported PDF has {render_report.get('pdf_page_count')} pages.",
                }
            )
        for sub in render_report.get("font_substitutions", []):
            warnings.append(
                {
                    "slide": 0,
                    "code": "pdf_font_substitution",
                    "message": f"Actively used font '{sub.get('declared_font')}' was substituted during PDF export.",
                }
            )

    if previews_dir is None:
        return vis_summary, errors, warnings
    if not previews_dir.is_dir():
        errors.append({"slide": 0, "code": "preview_directory_missing", "message": str(previews_dir)})
        return vis_summary, errors, warnings

    pngs: dict[int, Path] = {}
    for png in sorted(previews_dir.glob("slide_*.png")):
        match = re.fullmatch(r"slide_([0-9]+)\.png", png.name)
        idx = int(match.group(1)) if match else 0
        if idx < 1 or (expected_slide_count is not None and idx > expected_slide_count):
            errors.append({"slide": idx, "code": "unexpected_preview_index", "message": png.name})
        elif idx in pngs:
            errors.append({"slide": idx, "code": "duplicate_preview_index", "message": png.name})
        else:
            pngs[idx] = png
    if expected_slide_count is not None:
        missing = sorted(set(range(1, expected_slide_count + 1)) - set(pngs))
        if missing:
            errors.append({"slide": 0, "code": "missing_slide_previews", "message": f"Missing slide indices: {missing}"})
    blank_thresh = float(thresholds.get("blank_slide_ink_ratio", 0.008))
    edge_px = int(thresholds.get("edge_bleed_margin_px", 4))
    edge_frac = float(thresholds.get("edge_bleed_ink_fraction", 0.15))
    img_std_min = float(thresholds.get("missing_image_std_threshold", 2.0))

    pic_by_slide: dict[int, list[dict[str, Any]]] = {}
    for pb in slide_picture_boxes:
        pic_by_slide.setdefault(pb["slide"], []).append(pb)

    for idx, png in sorted(pngs.items()):
        try:
            with Image.open(png) as im_raw:
                if im_raw.format != "PNG":
                    raise ValueError(f"{png.name} is {im_raw.format}, not PNG")
                im = im_raw.convert("RGB")
                vis_summary["checked_pngs"] += 1
                w, h = im.size
                # Estimate canvas background robustly via median of mid-height left/right margin samples
                # (avoids being polluted by full-bleed master header/footer bars at top/bottom corners)
                samples = [
                    im.getpixel((min(w - 1, 6), int(h * 0.30))),
                    im.getpixel((min(w - 1, 6), int(h * 0.50))),
                    im.getpixel((min(w - 1, 6), int(h * 0.70))),
                    im.getpixel((max(0, w - 7), int(h * 0.30))),
                    im.getpixel((max(0, w - 7), int(h * 0.50))),
                    im.getpixel((max(0, w - 7), int(h * 0.70))),
                    im.getpixel((int(w * 0.50), int(h * 0.50))),
                ]
                bg = tuple(sorted(c[ch] for c in samples)[len(samples) // 2] for ch in range(3))

                small = im.resize((max(160, w // 4), max(90, h // 4)))
                pxs = list(small.get_flattened_data()) if hasattr(small, "get_flattened_data") else list(small.getdata())
                non_bg = sum(1 for p in pxs if abs(p[0] - bg[0]) + abs(p[1] - bg[1]) + abs(p[2] - bg[2]) > 35)
                ink_ratio = non_bg / max(1, len(pxs))
                if ink_ratio < blank_thresh:
                    errors.append(
                        {
                            "slide": idx,
                            "code": "near_blank_rendered_slide",
                            "message": f"Rendered {png.name} appears nearly blank (ink_ratio={ink_ratio:.4f}).",
                        }
                    )

                inset = 2
                # Exclude top/bottom 12% on left/right strips so full-bleed master header/footer bars don't false-alarm
                y_band_top = max(inset, int(h * 0.12))
                y_band_bot = min(h - inset, int(h * 0.88))
                strips = {
                    "top": im.crop((inset, inset, max(inset + 1, w - inset), min(h, inset + edge_px))),
                    "bottom": im.crop((inset, max(0, h - inset - edge_px), max(inset + 1, w - inset), max(1, h - inset))),
                    "left": im.crop((inset, y_band_top, min(w, inset + edge_px), max(y_band_top + 1, y_band_bot))),
                    "right": im.crop((max(0, w - inset - edge_px), y_band_top, max(1, w - inset), max(y_band_top + 1, y_band_bot))),
                }
                for side, crop in strips.items():
                    c_pxs = list(crop.get_flattened_data()) if hasattr(crop, "get_flattened_data") else list(crop.getdata())
                    ink_edge = sum(1 for p in c_pxs if abs(p[0] - bg[0]) + abs(p[1] - bg[1]) + abs(p[2] - bg[2]) > 50)
                    frac = ink_edge / max(1, len(c_pxs))
                    std_strip = sum(ImageStat.Stat(crop).stddev) / 3.0
                    if frac > edge_frac and std_strip > 18.0:
                        warnings.append(
                            {
                                "slide": idx,
                                "code": "rendered_edge_bleed_or_clip",
                                "message": f"Rendered {png.name} has non-uniform ink touching the {side} edge (frac={frac:.2f}, std={std_strip:.1f}).",
                            }
                        )

                for pb in pic_by_slide.get(idx, []):
                    nx0, ny0, nx1, ny1 = pb["norm_bbox"]
                    x0 = max(0, min(w - 2, int(nx0 * w)))
                    y0 = max(0, min(h - 2, int(ny0 * h)))
                    x1 = max(x0 + 2, min(w, int(nx1 * w)))
                    y1 = max(y0 + 2, min(h, int(ny1 * h)))
                    crop = im.crop((x0, y0, x1, y1))
                    std_mean = sum(ImageStat.Stat(crop).stddev) / 3.0
                    if std_mean < img_std_min:
                        errors.append(
                            {
                                "slide": idx,
                                "code": "possible_missing_rendered_image",
                                "shape": pb["shape"],
                                "message": f"Picture region '{pb['shape']}' on {png.name} is nearly uniform (std={std_mean:.2f}); image may be lost or blank on export.",
                            }
                        )
        except Exception as exc:
            errors.append({"slide": idx, "code": "png_read_error", "message": str(exc)})

    return vis_summary, errors, warnings


def extract_contract_keys(case_data: dict[str, Any]) -> list[str]:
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


def audit_result_contract(result_path: Path | None, case_path: Path | None) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    info: dict[str, Any] = {"result_checked": False}
    if not result_path or not result_path.is_file():
        return info, errors, warnings

    info["result_checked"] = True
    try:
        raw_txt = result_path.read_text(encoding="utf-8")
        res = json.loads(raw_txt)
    except Exception as exc:
        errors.append({"slide": 0, "code": "invalid_result_json", "message": f"Cannot parse result.json: {exc}"})
        return info, errors, warnings

    for req_key in ("case_id", "status", "sources", "uncertainty", "change_records"):
        if req_key not in res:
            errors.append({"slide": 0, "code": "missing_envelope_key", "message": f"result.json missing mandatory key '{req_key}'."})

    # Check for unfinished placeholder tokens in result.json values (skipping category names like placeholder_fallback)
    def scan_strings(obj: Any, path_k: str = "") -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k == "category":
                    continue
                scan_strings(v, f"{path_k}.{k}" if path_k else k)
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                scan_strings(v, f"{path_k}[{i}]")
        elif isinstance(obj, str):
            m = FORBIDDEN_TOKEN_RE.search(obj)
            if m:
                errors.append(
                    {
                        "slide": 0,
                        "code": "result_placeholder_token_leak",
                        "message": f"result.json field '{path_k}' contains unfinished token '{m.group(0)}'.",
                    }
                )

    scan_strings(res)

    # Verify declared deliverable files actually exist on disk
    deliv = res.get("deliverables")
    if isinstance(deliv, dict):
        for dk in ("pptx_path", "pdf_path"):
            p_val = deliv.get(dk)
            if isinstance(p_val, str) and p_val.strip():
                p_obj = Path(p_val)
                if not p_obj.is_absolute():
                    p_obj = result_path.parent / p_obj
                if not p_obj.is_file():
                    errors.append(
                        {
                            "slide": 0,
                            "code": "missing_declared_deliverable",
                            "message": f"result.json deliverables.{dk}='{p_val}' does not exist on disk.",
                        }
                    )

    if isinstance(res.get("sources"), list) and len(res["sources"]) == 0:
        warnings.append({"slide": 0, "code": "empty_sources", "message": "result.json 'sources' list is empty; add slide-to-source provenance entries."})

    if case_path and case_path.is_file():
        try:
            case_data = json.loads(case_path.read_text(encoding="utf-8"))
            expected_cid = case_data.get("case_id") or case_data.get("id")
            if expected_cid and res.get("case_id") != expected_cid:
                errors.append(
                    {
                        "slide": 0,
                        "code": "case_id_mismatch",
                        "message": f"result.json case_id='{res.get('case_id')}' != case.json '{expected_cid}'.",
                    }
                )
            req_fields = extract_contract_keys(case_data)
            missing = [f for f in req_fields if f not in res]
            if missing:
                errors.append(
                    {
                        "slide": 0,
                        "code": "missing_output_contract_fields",
                        "message": f"result.json missing output_contract fields: {missing}",
                    }
                )
            allow_empty_list = {
                "uncertainty", "exceptions", "change_records", "errors", "warnings",
                "pdf_font_substitutions", "preview_pngs", "preview_images", "slide_previews",
            }
            allow_null_env = {"pdf", "pdf_path", "rendered_pdf", "output_pdf", "presentation_pdf"}
            empty_fields = [
                f for f in req_fields
                if f in res
                and (
                    (res[f] is None and f.lower() not in allow_null_env)
                    or (isinstance(res[f], str) and not res[f].strip())
                    or (isinstance(res[f], (list, dict)) and len(res[f]) == 0 and f.lower() not in allow_empty_list)
                )
            ]
            if empty_fields:
                errors.append(
                    {
                        "slide": 0,
                        "code": "empty_output_contract_field",
                        "message": f"result.json has empty/null required output_contract fields: {empty_fields}",
                    }
                )
        except Exception:
            pass

    info["status"] = res.get("status")
    info["sources_count"] = len(res.get("sources") or []) if isinstance(res.get("sources"), list) else 0
    return info, errors, warnings


def build_fix_hints(errors: list[dict[str, Any]], warnings: list[dict[str, Any]]) -> list[str]:
    hints: list[str] = []
    codes = {e.get("code") for e in errors + warnings}
    if "shape_out_of_bounds" in codes or "shape_overlap" in codes:
        hints.append("Split dense slides or shorten bullet lists in deck_spec.json, then re-run build_deck.py.")
    if "estimated_text_overflow" in codes or "font_below_readability_floor" in codes:
        hints.append("Trim bullets to <= 4-5 concise lines per slide so body text stays >= 12pt without overflowing.")
    if "image_aspect_distortion" in codes:
        hints.append("Ensure figures are placed via build_deck.py aspect-locked container fitting rather than manual stretched dimensions.")
    if "low_color_contrast" in codes:
        hints.append("Verify template_profile.json was passed to build_deck.py so per-layout light/dark palette maintains >= 4.5:1 WCAG contrast.")
    if "placeholder_token_leak" in codes or "untouched_placeholder_stub" in codes or "result_placeholder_token_leak" in codes:
        hints.append("Remove all unfinished tokens (TODO/TBD/Click to add/placeholder) from deck_spec.json and result.json.")
    if "pdf_font_substitution" in codes:
        hints.append("Set preferred_latin_font / preferred_cjk_font in deck_spec.json to fonts reported by inspect_case.py (fc-list) and document the fallback in change_records.")
    if "missing_output_contract_fields" in codes or "empty_output_contract_field" in codes or "missing_envelope_key" in codes or "missing_declared_deliverable" in codes:
        hints.append("Re-run emit_result.py (passing --extra-json / --contract-map for custom fields) so /app/output/result.json populates every output_contract key.")
    return hints


def main() -> None:
    parser = argparse.ArgumentParser(description="Advisory XML, rendered-PNG, contrast, and result.json auditor.")
    parser.add_argument("--pptx", required=True, help="Generated .pptx path")
    parser.add_argument("--template", default=None, help="Target template .pptx/.potx path")
    parser.add_argument("--manifest", default=None, help="Optional build_manifest.json path")
    parser.add_argument("--render-report", default=None, help="Optional render_report.json path")
    parser.add_argument("--previews-dir", default=None, help="Optional directory containing slide_XX.png")
    parser.add_argument("--result", default=None, help="Optional /app/output/result.json path")
    parser.add_argument("--case", default=None, help="Optional /input/case.json path")
    parser.add_argument("--rules", default=None, help="Optional layout_rules.json path")
    parser.add_argument("--out", default="/app/work/audit_report.json", help="Output audit_report.json path")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero if errors > 0 (default: advisory exit 0)")
    args = parser.parse_args()

    rules = json.loads(Path(args.rules).read_text(encoding="utf-8")) if args.rules and Path(args.rules).is_file() else {}
    thresholds = rules.get("audit_thresholds", {})
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8")) if args.manifest and Path(args.manifest).is_file() else None
    render_rep = json.loads(Path(args.render_report).read_text(encoding="utf-8")) if args.render_report and Path(args.render_report).is_file() else None

    xml_sum, e1, w1, pic_boxes = audit_pptx_xml(
        Path(args.pptx),
        Path(args.template) if args.template else None,
        manifest,
        thresholds,
    )
    vis_sum, e2, w2 = audit_rendered_pngs(
        Path(args.previews_dir) if args.previews_dir else None,
        render_rep,
        pic_boxes,
        thresholds,
        expected_slide_count=xml_sum["slide_count"],
    )
    res_sum, e3, w3 = audit_result_contract(
        Path(args.result) if args.result else None,
        Path(args.case) if args.case else None,
    )

    all_errors = e1 + e2 + e3
    all_warnings = w1 + w2 + w3
    report = {
        "passed": len(all_errors) == 0,
        "error_count": len(all_errors),
        "warning_count": len(all_warnings),
        "summary": {**xml_sum, **vis_sum, **res_sum},
        "errors": all_errors,
        "warnings": all_warnings,
        "fix_hints": build_fix_hints(all_errors, all_warnings),
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        f"[audit_output] passed={report['passed']} errors={len(all_errors)} warnings={len(all_warnings)} "
        f"slides={xml_sum['slide_count']} inherited={xml_sum['master_inherited_slides']}/{xml_sum['slide_count']} "
        f"max_ar_dist={xml_sum['max_aspect_distortion_pct']}% notes={xml_sum['notes_coverage']}"
    )
    for err in all_errors[:8]:
        print(f"  [ERROR] s{err.get('slide', 0)} {err.get('code')}: {err.get('message')}")
    for warn in all_warnings[:6]:
        print(f"  [WARN]  s{warn.get('slide', 0)} {warn.get('code')}: {warn.get('message')}")

    if args.strict and all_errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
