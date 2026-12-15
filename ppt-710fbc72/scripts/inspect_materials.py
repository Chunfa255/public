#!/usr/bin/env python3
"""Step 2: Deeply inspect target PPTX/POTX template, starting deck, PDF/text papers, and figures."""

from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import argparse
import hashlib
import io
import json
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

EMU_PER_INCH = 914400.0
NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}


def emu_to_in(val: int | None) -> float:
    return round((val or 0) / EMU_PER_INCH, 3)


def load_presentation_safe(path: Path) -> Any:
    """Open .pptx or .potx safely in python-pptx."""
    from pptx import Presentation  # type: ignore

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


def hex_luminance(hex_str: str | None) -> float:
    if not hex_str:
        return 1.0
    s = hex_str.strip().lstrip("#")
    if len(s) != 6:
        return 1.0
    try:
        vals = [int(s[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]
    except ValueError:
        return 1.0
    lin = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in vals]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def resolve_scheme_color(val: str, theme_colors: dict[str, str], clr_map: dict[str, str]) -> str | None:
    if not val:
        return None
    mapped = clr_map.get(val, val)
    if mapped in theme_colors:
        return theme_colors[mapped]
    if val in theme_colors:
        return theme_colors[val]
    return None


def merge_clr_map_override(xml_elem: Any, base_clr_map: dict[str, str]) -> dict[str, str]:
    """Merge <p:clrMapOvr><a:overrideClrMapping .../> into base clrMap if present on layout/slide."""
    eff = dict(base_clr_map)
    try:
        root = ET.fromstring(ET.tostring(xml_elem, encoding="utf-8")) if not isinstance(xml_elem, ET.Element) else xml_elem
        ovr = root.find(".//p:clrMapOvr/a:overrideClrMapping", NS)
        if ovr is not None:
            eff.update(ovr.attrib)
    except Exception:
        pass
    return eff


def extract_bg_hex_from_xml(xml_elem: Any, theme_colors: dict[str, str], clr_map: dict[str, str]) -> str | None:
    """Resolve solid background fill color from a slideMaster or slideLayout XML element."""
    try:
        root = ET.fromstring(ET.tostring(xml_elem, encoding="utf-8")) if not isinstance(xml_elem, ET.Element) else xml_elem
        bg = root.find(".//p:cSld/p:bg", NS)
        if bg is None:
            return None
        # Direct solidFill
        solid = bg.find(".//p:bgPr/a:solidFill", NS)
        if solid is not None:
            srgb = solid.find("a:srgbClr", NS)
            if srgb is not None and srgb.attrib.get("val"):
                return "#" + srgb.attrib["val"].upper()
            scheme = solid.find("a:schemeClr", NS)
            if scheme is not None and scheme.attrib.get("val"):
                return resolve_scheme_color(scheme.attrib["val"], theme_colors, clr_map)
        # bgRef
        bg_ref = bg.find("p:bgRef", NS)
        if bg_ref is not None:
            srgb = bg_ref.find("a:srgbClr", NS)
            if srgb is not None and srgb.attrib.get("val"):
                return "#" + srgb.attrib["val"].upper()
            scheme = bg_ref.find("a:schemeClr", NS)
            if scheme is not None and scheme.attrib.get("val"):
                return resolve_scheme_color(scheme.attrib["val"], theme_colors, clr_map)
        # Gradient fill: take first stop as representative background luminance
        gs = bg.find(".//p:bgPr/a:gradFill/a:gsLst/a:gs", NS)
        if gs is not None:
            srgb = gs.find("a:srgbClr", NS)
            if srgb is not None and srgb.attrib.get("val"):
                return "#" + srgb.attrib["val"].upper()
            scheme = gs.find("a:schemeClr", NS)
            if scheme is not None and scheme.attrib.get("val"):
                return resolve_scheme_color(scheme.attrib["val"], theme_colors, clr_map)
    except Exception:
        return None
    return None


def parse_theme_xml(prs: Any) -> dict[str, Any]:
    """Extract theme color scheme, font scheme, and slide master clrMap."""
    result: dict[str, Any] = {
        "theme_name": None,
        "colors": {},
        "clr_map": {},
        "master_bg_hex": None,
        "fonts": {
            "major_latin": None,
            "major_ea": None,
            "minor_latin": None,
            "minor_ea": None,
        },
    }
    try:
        master = prs.slide_masters[0]
        # Read p:clrMap from master XML
        try:
            m_xml = ET.fromstring(master.part.blob)
            cmap = m_xml.find(".//p:clrMap", NS)
            if cmap is not None:
                result["clr_map"] = dict(cmap.attrib)
        except Exception:
            m_xml = None

        theme_part = None
        for rel in master.part.rels.values():
            if "theme" in str(rel.reltype).lower():
                theme_part = rel.target_part
                break
        if theme_part is not None:
            root = ET.fromstring(theme_part.blob)
            result["theme_name"] = root.attrib.get("name")
            clr_scheme = root.find(".//a:clrScheme", NS)
            if clr_scheme is not None:
                for child in clr_scheme:
                    tag = child.tag.split("}")[-1]
                    srgb = child.find("a:srgbClr", NS)
                    sys_clr = child.find("a:sysClr", NS)
                    if srgb is not None and "val" in srgb.attrib:
                        result["colors"][tag] = "#" + srgb.attrib["val"].upper()
                    elif sys_clr is not None:
                        val = sys_clr.attrib.get("lastClr") or sys_clr.attrib.get("val")
                        if val:
                            result["colors"][tag] = "#" + val.upper() if len(val) == 6 else val
            font_scheme = root.find(".//a:fontScheme", NS)
            if font_scheme is not None:
                for grp, prefix in (("majorFont", "major"), ("minorFont", "minor")):
                    node = font_scheme.find(f"a:{grp}", NS)
                    if node is None:
                        continue
                    lat = node.find("a:latin", NS)
                    ea = node.find("a:ea", NS)
                    if lat is not None and lat.attrib.get("typeface"):
                        result["fonts"][f"{prefix}_latin"] = lat.attrib["typeface"]
                    if ea is not None and ea.attrib.get("typeface"):
                        result["fonts"][f"{prefix}_ea"] = ea.attrib["typeface"]
                    if not result["fonts"][f"{prefix}_ea"]:
                        for fnode in node.findall("a:font", NS):
                            if fnode.attrib.get("script") in ("Hans", "Hant") and fnode.attrib.get("typeface"):
                                result["fonts"][f"{prefix}_ea"] = fnode.attrib["typeface"]
                                break

        # Resolve master background hex
        if m_xml is not None:
            m_bg = extract_bg_hex_from_xml(m_xml, result["colors"], result["clr_map"])
            if not m_bg:
                m_bg = resolve_scheme_color("bg1", result["colors"], result["clr_map"]) or result["colors"].get("lt1")
            result["master_bg_hex"] = m_bg
        else:
            result["master_bg_hex"] = resolve_scheme_color("bg1", result["colors"], result["clr_map"]) or result["colors"].get("lt1")
    except Exception as exc:
        result["theme_parse_warning"] = str(exc)
    return result


def extract_decor_shapes(container: Any, w_in: float, h_in: float) -> list[dict[str, Any]]:
    """List fixed non-placeholder shapes (logos, header/footer bars, sidebars) on a master or layout."""
    decor: list[dict[str, Any]] = []
    for sh in container.shapes:
        if getattr(sh, "is_placeholder", False):
            continue
        left, top = emu_to_in(sh.left), emu_to_in(sh.top)
        width, height = emu_to_in(sh.width), emu_to_in(sh.height)
        if width <= 0.02 or height <= 0.02:
            continue
        # Skip full-slide background rectangles
        if width > w_in * 0.94 and height > h_in * 0.94:
            continue
        kind = str(sh.shape_type).split("(")[0].strip()
        if "." in kind:
            kind = kind.split(".")[-1]
        zone = "body"
        if top + height <= h_in * 0.18:
            zone = "header"
        elif top >= h_in * 0.84:
            zone = "footer"
        elif left + width <= w_in * 0.14:
            zone = "left_rail"
        elif left >= w_in * 0.86:
            zone = "right_rail"
        decor.append(
            {
                "name": sh.name,
                "kind": kind,
                "zone": zone,
                "box_in": [left, top, width, height],
            }
        )
    return decor


def classify_layout_role(layout_name: str, placeholders: list[dict[str, Any]]) -> str:
    nl = layout_name.lower()
    types = [p["type"] for p in placeholders]
    body_like = [p for p in placeholders if p["type"] in ("BODY", "OBJECT", "CHART", "TABLE")]
    has_title = any(t in ("TITLE", "CENTER_TITLE") for t in types)
    has_sub = "SUBTITLE" in types
    has_pic = "PICTURE" in types

    if any(k in nl for k in ("title slide", "cover", "封面", "首页", "标题幻灯片", "扉页")) or ("CENTER_TITLE" in types and has_sub):
        return "cover"
    if any(k in nl for k in ("section", "divider", "章节", "过渡", "节标题", "目录", "agenda", "thank", "致谢", "结束")):
        return "section"
    if has_pic and has_title and len(body_like) <= 1:
        return "picture_caption"
    if any(k in nl for k in ("two content", "comparison", "two column", "两栏", "双栏", "比较", "对比", "图文")) or (has_title and len(body_like) >= 2):
        return "two_column"
    if has_title and len(body_like) == 1:
        return "title_content"
    if has_title and has_sub and not body_like:
        return "cover"
    if has_title and not body_like and not has_sub:
        return "title_only"
    if any(k in nl for k in ("blank", "空白")) or (not has_title and not body_like and not has_pic):
        return "blank"
    return "title_content"


def inspect_template(template_path: Path, out_dir: Path) -> dict[str, Any]:
    prs = load_presentation_safe(template_path)
    w_in = emu_to_in(prs.slide_width)
    h_in = emu_to_in(prs.slide_height)
    ratio = round(w_in / h_in, 4) if h_in else 0.0
    ratio_label = "16:9" if abs(ratio - 16 / 9) < 0.08 else ("4:3" if abs(ratio - 4 / 3) < 0.08 else f"{w_in}x{h_in}")

    theme = parse_theme_xml(prs)
    master_decor = extract_decor_shapes(prs.slide_masters[0], w_in, h_in) if prs.slide_masters else []

    layouts: list[dict[str, Any]] = []
    role_map: dict[str, list[int]] = {}
    preferred_content_boxes: list[tuple[float, float, float, float]] = []
    fallback_content_boxes: list[tuple[float, float, float, float]] = []
    title_boxes: list[tuple[float, float, float, float]] = []

    for idx, layout in enumerate(prs.slide_layouts):
        phs: list[dict[str, Any]] = []
        for ph in layout.placeholders:
            ph_type = str(ph.placeholder_format.type).split("(")[0].strip()
            if "." in ph_type:
                ph_type = ph_type.split(".")[-1]
            left, top, width, height = emu_to_in(ph.left), emu_to_in(ph.top), emu_to_in(ph.width), emu_to_in(ph.height)
            phs.append(
                {
                    "idx": ph.placeholder_format.idx,
                    "type": ph_type,
                    "name": ph.name,
                    "left_in": left,
                    "top_in": top,
                    "width_in": width,
                    "height_in": height,
                }
            )
        role = classify_layout_role(layout.name, phs)
        role_map.setdefault(role, []).append(idx)

        for p in phs:
            if role not in ("cover", "section") and p["type"] == "TITLE" and p["width_in"] > w_in * 0.4:
                title_boxes.append((p["left_in"], p["top_in"], p["width_in"], p["height_in"]))
            if p["type"] in ("BODY", "OBJECT") and p["width_in"] > w_in * 0.45 and p["height_in"] > h_in * 0.35:
                box_t = (p["left_in"], p["top_in"], p["width_in"], p["height_in"])
                if role == "title_content":
                    preferred_content_boxes.append(box_t)
                elif role not in ("cover", "section"):
                    fallback_content_boxes.append(box_t)

        # Resolve per-layout effective background color (layout <p:bg> and <p:clrMapOvr> override master)
        try:
            l_xml = ET.fromstring(layout.part.blob)
            eff_clr_map = merge_clr_map_override(l_xml, theme["clr_map"])
            lay_bg = extract_bg_hex_from_xml(l_xml, theme["colors"], eff_clr_map)
            if lay_bg is None and eff_clr_map != theme["clr_map"]:
                lay_bg = resolve_scheme_color("bg1", theme["colors"], eff_clr_map)
        except Exception:
            lay_bg = None
        eff_bg = lay_bg or theme.get("master_bg_hex") or "#FFFFFF"
        is_dark = hex_luminance(eff_bg) < 0.32
        lay_decor = extract_decor_shapes(layout, w_in, h_in)

        layouts.append(
            {
                "layout_idx": idx,
                "name": layout.name,
                "role": role,
                "effective_bg_hex": eff_bg,
                "is_dark_bg": is_dark,
                "decor_shapes": lay_decor,
                "placeholders": phs,
            }
        )

    # Calculate header/footer clearance from master decorative bars
    header_clearance = 0.0
    footer_clearance = 0.48
    footer_bar_top_in: float | None = None
    for d in master_decor:
        dl, dt, dw, dh = d["box_in"]
        if d["zone"] == "header" and dw > w_in * 0.35:
            header_clearance = max(header_clearance, dt + dh + 0.08)
        elif d["zone"] == "footer" and dw > w_in * 0.25:
            footer_clearance = max(footer_clearance, (h_in - dt) + 0.08)
            if dw > w_in * 0.40 and dt >= h_in * 0.88:
                footer_bar_top_in = dt if footer_bar_top_in is None else min(footer_bar_top_in, dt)

    if title_boxes:
        safe_title = {
            "left_in": round(title_boxes[0][0], 3),
            "top_in": round(title_boxes[0][1], 3),
            "width_in": round(title_boxes[0][2], 3),
            "height_in": round(title_boxes[0][3], 3),
        }
    else:
        safe_title = {
            "left_in": round(w_in * 0.055, 3),
            "top_in": round(max(h_in * 0.04, header_clearance), 3),
            "width_in": round(w_in * 0.89, 3),
            "height_in": round(h_in * 0.105, 3),
        }

    title_bottom_clearance = safe_title["top_in"] + safe_title["height_in"] + 0.12
    content_pool = preferred_content_boxes or fallback_content_boxes
    if content_pool:
        best_box = max(content_pool, key=lambda b: b[2] * b[3])
        c_top = max(best_box[1], header_clearance)
        c_bottom = min(best_box[1] + best_box[3], h_in - footer_clearance)
        safe_content = {
            "left_in": round(best_box[0], 3),
            "top_in": round(c_top, 3),
            "width_in": round(best_box[2], 3),
            "height_in": round(max(1.8, c_bottom - c_top), 3),
            "source": "derived_from_body_placeholders",
        }
    else:
        c_top = max(h_in * 0.17, header_clearance, title_bottom_clearance)
        c_bottom = h_in - max(h_in * 0.09, footer_clearance)
        safe_content = {
            "left_in": round(w_in * 0.055, 3),
            "top_in": round(c_top, 3),
            "width_in": round(w_in * 0.89, 3),
            "height_in": round(max(1.8, c_bottom - c_top), 3),
            "source": "fallback_safe_margin",
        }

    existing_slides = []
    for s_idx, slide in enumerate(prs.slides, 1):
        title_txt = ""
        if slide.shapes.title and slide.shapes.title.has_text_frame:
            title_txt = slide.shapes.title.text_frame.text.strip().replace("\n", " ")[:80]
        existing_slides.append(
            {
                "slide_number": s_idx,
                "layout_name": slide.slide_layout.name,
                "title_preview": title_txt,
                "shape_count": len(slide.shapes),
            }
        )

    profile = {
        "template_path": str(template_path),
        "template_name": template_path.name,
        "slide_width_in": w_in,
        "slide_height_in": h_in,
        "aspect_ratio": ratio,
        "aspect_label": ratio_label,
        "master_count": len(prs.slide_masters),
        "layout_count": len(layouts),
        "existing_sample_slides": existing_slides,
        "theme": theme,
        "master_decor_shapes": master_decor,
        "footer_clearance_in": round(footer_clearance, 3),
        "footer_bar_top_in": round(footer_bar_top_in, 3) if footer_bar_top_in is not None else None,
        "role_to_layout_indices": role_map,
        "safe_title_box": safe_title,
        "safe_content_box": safe_content,
        "layouts": layouts,
    }

    (out_dir / "template_profile.json").write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")

    md_lines = [
        f"# Target Template Summary: `{template_path.name}`",
        f"- Dimensions: `{w_in} x {h_in} in` (`{ratio_label}`), Masters: `{len(prs.slide_masters)}`, Layouts: `{len(layouts)}`, Sample slides: `{len(existing_slides)}`",
        f"- Master background: `{theme.get('master_bg_hex')}` (`dark={hex_luminance(theme.get('master_bg_hex')) < 0.32}`), Master decor shapes: `{len(master_decor)}`",
        f"- Theme fonts: major_latin=`{theme['fonts']['major_latin']}`, major_ea=`{theme['fonts']['major_ea']}`, minor_latin=`{theme['fonts']['minor_latin']}`, minor_ea=`{theme['fonts']['minor_ea']}`",
        f"- Theme colors: `dk1={theme['colors'].get('dk1')}`, `lt1={theme['colors'].get('lt1')}`, `accent1={theme['colors'].get('accent1')}`, `accent2={theme['colors'].get('accent2')}`",
        f"- Safe content box: left={safe_content['left_in']}in, top={safe_content['top_in']}in, w={safe_content['width_in']}in, h={safe_content['height_in']}in",
        "",
        "## Slide Layouts",
    ]
    for lay in layouts:
        ph_desc = ", ".join(
            f"idx={p['idx']}:{p['type']}({p['width_in']}x{p['height_in']}in)" for p in lay["placeholders"]
        )
        bg_tag = f"bg={lay['effective_bg_hex']}{'(DARK)' if lay['is_dark_bg'] else ''}"
        md_lines.append(
            f"- `[{lay['layout_idx']}]` **{lay['name']}** -> role=`{lay['role']}` | {bg_tag} | placeholders: {ph_desc or 'none'}"
        )
    (out_dir / "template_summary.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    return profile


def _extract_chart_data(shape: Any) -> dict[str, Any]:
    info: dict[str, Any] = {"shape_name": shape.name, "chart_type": None, "title": "", "categories": [], "series": []}
    try:
        ch = shape.chart
        info["chart_type"] = str(ch.chart_type).split("(")[0].strip()
        if ch.has_title and ch.chart_title.has_text_frame:
            info["title"] = ch.chart_title.text_frame.text.strip()
        if ch.plots:
            plot = ch.plots[0]
            try:
                info["categories"] = [str(c) for c in plot.categories][:30]
            except Exception:
                pass
            for ser in plot.series:
                try:
                    vals = [v for v in ser.values][:30]
                except Exception:
                    vals = []
                info["series"].append({"name": str(ser.name or ""), "values": vals})
    except Exception as exc:
        info["extract_error"] = str(exc)
    return info


def inspect_source_deck(deck_path: Path, out_dir: Path, assets_dir: Path) -> dict[str, Any]:
    from pptx.enum.shapes import MSO_SHAPE_TYPE  # type: ignore

    prs = load_presentation_safe(deck_path)
    slides_out: list[dict[str, Any]] = []
    md_lines = [
        f"# Source Deck Summary: `{deck_path.name}`",
        f"- Dimensions: `{emu_to_in(prs.slide_width)} x {emu_to_in(prs.slide_height)} in`, Slides: `{len(prs.slides)}`",
        "",
    ]

    for s_idx, slide in enumerate(prs.slides, 1):
        title_text = ""
        if slide.shapes.title and slide.shapes.title.has_text_frame:
            title_text = slide.shapes.title.text_frame.text.strip()

        text_blocks: list[dict[str, Any]] = []
        tables: list[dict[str, Any]] = []
        images: list[dict[str, Any]] = []
        charts: list[dict[str, Any]] = []
        other_visuals: list[str] = []
        img_counter = [0]

        def visit_shape(sh: Any, in_group: bool = False) -> None:
            if sh.shape_type == MSO_SHAPE_TYPE.GROUP:
                other_visuals.append(f"group_shape:{sh.name}")
                for child in sh.shapes:
                    visit_shape(child, in_group=True)
                return
            if sh.shape_type == MSO_SHAPE_TYPE.PICTURE or (getattr(sh, "is_placeholder", False) and hasattr(sh, "image")):
                img_counter[0] += 1
                try:
                    ext = sh.image.ext or "png"
                    blob = sh.image.blob
                    fname = f"deck_s{s_idx:02d}_img{img_counter[0]:02d}.{ext}"
                    fpath = assets_dir / fname
                    fpath.write_bytes(blob)
                    nat_w, nat_h = sh.image.size
                    cl = float(getattr(sh, "crop_left", 0.0) or 0.0)
                    cr = float(getattr(sh, "crop_right", 0.0) or 0.0)
                    ct = float(getattr(sh, "crop_top", 0.0) or 0.0)
                    cb = float(getattr(sh, "crop_bottom", 0.0) or 0.0)
                    vis_w = max(1.0, nat_w * max(0.05, 1.0 - cl - cr))
                    vis_h = max(1.0, nat_h * max(0.05, 1.0 - ct - cb))
                    nat_ar = round(vis_w / vis_h, 4)
                    ren_w, ren_h = emu_to_in(sh.width), emu_to_in(sh.height)
                    ren_ar = round(ren_w / ren_h, 4) if ren_h else 0.0
                    dist_pct = round(abs(ren_ar - nat_ar) / nat_ar * 100.0, 2) if nat_ar else 0.0
                    images.append(
                        {
                            "asset_path": str(fpath),
                            "shape_name": sh.name,
                            "from_group": in_group,
                            "natural_px": [nat_w, nat_h],
                            "natural_ar": nat_ar,
                            "rendered_in": [ren_w, ren_h],
                            "source_distortion_pct": dist_pct,
                        }
                    )
                except Exception as exc:
                    images.append({"shape_name": sh.name, "extract_error": str(exc)})
            elif sh.has_table:
                tbl = sh.table
                rows = [[c.text.strip().replace("\n", " ") for c in r.cells] for r in tbl.rows]
                tables.append({"shape_name": sh.name, "rows": rows})
            elif sh.has_chart:
                ch_info = _extract_chart_data(sh)
                charts.append(ch_info)
                other_visuals.append(f"native_chart:{sh.name}")
            elif sh.has_text_frame:
                paras = []
                for p in sh.text_frame.paragraphs:
                    txt = p.text.strip()
                    if not txt:
                        continue
                    font_sizes = [round(r.font.size.pt, 1) for r in p.runs if r.font.size is not None]
                    font_names = sorted({r.font.name for r in p.runs if r.font.name})
                    paras.append(
                        {
                            "text": txt,
                            "level": p.level,
                            "font_sizes_pt": font_sizes,
                            "font_names": font_names,
                        }
                    )
                if paras:
                    text_blocks.append(
                        {
                            "shape_name": sh.name,
                            "from_group": in_group,
                            "is_title": (not in_group and sh == slide.shapes.title),
                            "bbox_in": [emu_to_in(sh.left), emu_to_in(sh.top), emu_to_in(sh.width), emu_to_in(sh.height)],
                            "paragraphs": paras,
                        }
                    )

        for sh in slide.shapes:
            visit_shape(sh)

        notes_text = ""
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            notes_text = slide.notes_slide.notes_text_frame.text.strip()

        slides_out.append(
            {
                "slide_number": s_idx,
                "source_id": f"deck:s{s_idx:02d}",
                "layout_name": slide.slide_layout.name,
                "title": title_text,
                "text_blocks": text_blocks,
                "tables": tables,
                "images": images,
                "charts": charts,
                "other_visuals": other_visuals,
                "notes": notes_text,
            }
        )

        md_lines.append(f"## [deck:s{s_idx:02d}] Slide {s_idx} (`{slide.slide_layout.name}`): {title_text or '(untitled)'}")
        for blk in text_blocks:
            if blk["is_title"]:
                continue
            for p in blk["paragraphs"]:
                indent = "  " * min(p["level"], 3)
                md_lines.append(f"{indent}- {p['text']}")
        for ti, tbl in enumerate(tables, 1):
            md_lines.append(f"- [Table {ti}] {len(tbl['rows'])} rows x {len(tbl['rows'][0]) if tbl['rows'] else 0} cols")
            for row in tbl["rows"][:6]:
                md_lines.append(f"  - | {' | '.join(row)} |")
        for ci, ch in enumerate(charts, 1):
            ser_desc = ", ".join(f"{s['name']}={s['values'][:5]}" for s in ch.get("series", [])[:4])
            md_lines.append(f"- [Native Chart {ci}] {ch.get('title') or ch.get('shape_name')} ({ch.get('chart_type')}): cats={ch.get('categories', [])[:6]} | {ser_desc}")
        for im in images:
            if "asset_path" in im:
                md_lines.append(
                    f"- [Image] `{im['asset_path']}` ({im['natural_px'][0]}x{im['natural_px'][1]}px, source_distortion={im['source_distortion_pct']}%)"
                )
        if other_visuals:
            md_lines.append(f"- [Other Visuals] {', '.join(other_visuals)}")
        if notes_text:
            md_lines.append(f"- [Notes] {notes_text[:300]}")
        md_lines.append("")

    deck_obj = {
        "source_deck_path": str(deck_path),
        "dimensions_in": [emu_to_in(prs.slide_width), emu_to_in(prs.slide_height)],
        "slide_count": len(slides_out),
        "slides": slides_out,
    }
    (out_dir / "source_deck.json").write_text(json.dumps(deck_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "source_deck.md").write_text("\n".join(md_lines), encoding="utf-8")
    return deck_obj


def sort_blocks_reading_order(
    blocks: list[tuple[float, float, float, float, str]],
    page_w: float,
    page_h: float = 0.0,
) -> list[tuple[float, float, float, float, str]]:
    """Column-aware reading order without duplicating narrow centered blocks."""
    if not blocks or page_w <= 0:
        return blocks
    mid = page_w * 0.5
    tol = page_w * 0.04
    left_narrow: list[tuple[float, float, float, float, str]] = []
    right_narrow: list[tuple[float, float, float, float, str]] = []
    wide_blocks: list[tuple[float, float, float, float, str]] = []
    for b in blocks:
        bw = b[2] - b[0]
        cx = (b[0] + b[2]) * 0.5
        if bw < page_w * 0.52 and b[2] <= mid + tol and cx < mid:
            left_narrow.append(b)
        elif bw < page_w * 0.52 and b[0] >= mid - tol and cx >= mid:
            right_narrow.append(b)
        else:
            wide_blocks.append(b)
    if len(left_narrow) >= 2 and len(right_narrow) >= 2:
        y_split = (page_h if page_h > 0 else page_w * 1.414) * 0.35
        wide_top = sorted([b for b in wide_blocks if b[1] < y_split], key=lambda x: (x[1], x[0]))
        wide_bot = sorted([b for b in wide_blocks if b[1] >= y_split], key=lambda x: (x[1], x[0]))
        return wide_top + sorted(left_narrow, key=lambda x: (x[1], x[0])) + sorted(right_narrow, key=lambda x: (x[1], x[0])) + wide_bot
    return sorted(blocks, key=lambda x: (round(x[1], 1), round(x[0], 1)))


def inspect_text_material(mat_path: Path, id_prefix: str = "") -> tuple[dict[str, Any], list[str]]:
    raw = mat_path.read_text(encoding="utf-8", errors="replace")
    ext = mat_path.suffix.lower()
    blocks: list[dict[str, Any]] = []
    md_lines = [f"# Source Material: `{mat_path.name}`", "", "## Page 1"]
    if ext == ".json":
        try:
            obj = json.loads(raw)
            formatted = json.dumps(obj, ensure_ascii=False, indent=2)
            chunks = [c.strip() for c in re.split(r"\n{2,}", formatted) if c.strip()]
            if len(chunks) <= 1:
                lines = formatted.splitlines()
                chunks = ["\n".join(lines[i : i + 30]) for i in range(0, len(lines), 30)]
        except Exception:
            chunks = [c.strip() for c in re.split(r"\n{2,}", raw) if c.strip()]
    else:
        chunks = [c.strip() for c in re.split(r"\n{2,}", raw) if c.strip()]

    for bi, ch in enumerate(chunks[:120], 1):
        bid = f"{id_prefix}p01_b{bi:03d}"
        blocks.append({"block_id": bid, "text": ch})
        md_lines.append(f"[{bid}] {ch.replace(chr(10), ' ')}")
    md_lines.append("")
    index = {
        "paper_path": str(mat_path),
        "backend": f"text_{ext.lstrip('.')}",
        "page_count": 1,
        "ocr_recommended_pages": [],
        "captions": [],
        "extracted_tables": [],
        "extracted_images": [],
        "pages": [{"page": 1, "char_count": len(raw), "block_count": len(blocks), "blocks": blocks}],
    }
    return index, md_lines


def inspect_pdf_paper(pdf_path: Path, assets_dir: Path, multi_paper: bool = False) -> tuple[dict[str, Any], list[str]]:
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", pdf_path.stem)
    id_prefix = f"{stem}:" if multi_paper else ""
    img_prefix = f"pdf_{stem}_" if multi_paper else "pdf_"
    if pdf_path.suffix.lower() != ".pdf":
        return inspect_text_material(pdf_path, id_prefix=id_prefix)

    pages_data: list[dict[str, Any]] = []
    captions: list[dict[str, Any]] = []
    extracted_tables: list[dict[str, Any]] = []
    extracted_images: list[dict[str, Any]] = []
    ocr_recommended: list[int] = []
    extraction_error: str | None = None
    md_lines = [f"# Source Paper: `{pdf_path.name}`", ""]

    caption_re = re.compile(r"^\s*((?:Fig(?:ure)?|Table|图|表)\.?\s*[S]?\d+[A-Za-z]?)\s*[:.：\-]?\s*(.+)", re.I)

    try:
        try:
            import pymupdf as fitz  # type: ignore
        except ImportError:
            import fitz  # type: ignore

        doc = fitz.open(str(pdf_path))
        seen_hashes: set[str] = set()
        for p_idx in range(len(doc)):
            page_num = p_idx + 1
            page = doc[p_idx]
            pw = float(page.rect.width)
            ph = float(page.rect.height)
            raw_blocks = []
            for blk in page.get_text("blocks"):
                if len(blk) >= 5 and isinstance(blk[4], str):
                    txt = re.sub(r"[ \t]+", " ", blk[4].strip())
                    txt = re.sub(r"-\n([a-z])", r"\1", txt)
                    if txt:
                        raw_blocks.append((float(blk[0]), float(blk[1]), float(blk[2]), float(blk[3]), txt))
            ordered = sort_blocks_reading_order(raw_blocks, pw, ph)
            p_blocks: list[dict[str, Any]] = []
            total_chars = 0
            md_lines.append(f"## Page {page_num}")
            for b_i, (x0, y0, x1, y1, txt) in enumerate(ordered, 1):
                bid = f"{id_prefix}p{page_num:02d}_b{b_i:03d}"
                total_chars += len(txt)
                p_blocks.append({"block_id": bid, "bbox": [round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1)], "text": txt})
                clean_one = txt.replace("\n", " ")
                md_lines.append(f"[{bid}] {clean_one}")
                m = caption_re.match(clean_one)
                if m:
                    captions.append({"page": page_num, "block_id": bid, "label": m.group(1), "caption": clean_one[:300]})
            if total_chars < 40:
                ocr_recommended.append(page_num)
            pages_data.append({"page": page_num, "char_count": total_chars, "block_count": len(p_blocks), "blocks": p_blocks})

            # Attempt lightweight PDF table detection (PyMuPDF >= 1.23), suppressing stdout advisory banners
            if hasattr(page, "find_tables"):
                try:
                    import contextlib
                    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                        tf = page.find_tables()
                    for t_i, tbl in enumerate(getattr(tf, "tables", []) or [], 1):
                        rows = [[(c or "").replace("\n", " ").strip() for c in r] for r in tbl.extract()]
                        if len(rows) >= 2 and any(any(cell for cell in r) for r in rows):
                            extracted_tables.append({"page": page_num, "table_idx": t_i, "rows": rows[:15]})
                except Exception:
                    pass

            img_k = 0
            for img_info in page.get_images(full=True):
                xref = img_info[0]
                try:
                    base = doc.extract_image(xref)
                    w, h = int(base.get("width", 0)), int(base.get("height", 0))
                    if w < 100 or h < 80:
                        continue
                    blob = base["image"]
                    digest = hashlib.md5(blob).hexdigest()
                    if digest in seen_hashes:
                        continue
                    seen_hashes.add(digest)
                    img_k += 1
                    ext = base.get("ext", "png")
                    fname = f"{img_prefix}p{page_num:02d}_img{img_k:02d}.{ext}"
                    fpath = assets_dir / fname
                    fpath.write_bytes(blob)
                    extracted_images.append(
                        {
                            "page": page_num,
                            "asset_path": str(fpath),
                            "natural_px": [w, h],
                            "natural_ar": round(w / h, 4) if h else 0.0,
                        }
                    )
                except Exception:
                    continue
            md_lines.append("")
        doc.close()
        backend = "pymupdf"
    except Exception as exc:
        pdftotext_bin = shutil.which("pdftotext")
        if pdftotext_bin:
            try:
                backend = f"pdftotext_fallback ({exc})"
                proc = subprocess.run([pdftotext_bin, "-layout", str(pdf_path), "-"], capture_output=True, text=True, check=False)
                if proc.returncode == 0:
                    for p_idx, page_txt in enumerate(proc.stdout.split("\f"), 1):
                        t = page_txt.strip()
                        if not t:
                            continue
                        bid = f"{id_prefix}p{p_idx:02d}_b001"
                        pages_data.append({"page": p_idx, "char_count": len(t), "block_count": 1, "blocks": [{"block_id": bid, "text": t}]})
                        md_lines.append(f"## Page {p_idx}\n[{bid}] {t}\n")
                else:
                    extraction_error = f"pdftotext failed (rc={proc.returncode}): {proc.stderr.strip()[:200]}"
                    backend = "unavailable"
            except Exception as exc2:
                extraction_error = f"pdftotext error: {exc2}"
                backend = "unavailable"
        else:
            extraction_error = f"PDF extraction unavailable (pymupdf error: {exc}; pdftotext not found in PATH)."
            backend = "unavailable"
            md_lines.append(f"*(Extraction unavailable: {extraction_error})*\n")

    index: dict[str, Any] = {
        "paper_path": str(pdf_path),
        "backend": backend,
        "page_count": len(pages_data),
        "ocr_recommended_pages": ocr_recommended,
        "captions": captions,
        "extracted_tables": extracted_tables,
        "extracted_images": extracted_images,
        "pages": pages_data,
    }
    if extraction_error:
        index["extraction_error"] = extraction_error
    return index, md_lines


def inspect_standalone_figures(fig_paths: list[Path]) -> list[dict[str, Any]]:
    from PIL import Image  # type: ignore

    catalog: list[dict[str, Any]] = []
    for p in fig_paths:
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        entry: dict[str, Any] = {"path": str(p), "filename": p.name, "ext": ext}
        if ext in (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"):
            try:
                with Image.open(p) as im:
                    w, h = im.size
                    entry["natural_px"] = [w, h]
                    entry["natural_ar"] = round(w / h, 4) if h else 0.0
                    entry["low_res_warning"] = (w < 400 or h < 250)
            except Exception as exc:
                entry["error"] = str(exc)
        catalog.append(entry)
    return catalog


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect target PPTX/POTX template, starting deck, PDF/text paper, and figures.")
    parser.add_argument("--template", required=True, help="Target PPTX/POTX template path")
    parser.add_argument("--source-deck", default=None, help="Optional existing/starting PPTX deck path")
    parser.add_argument("--paper", action="append", default=[], help="Optional PDF/MD/TXT/JSON paper path (repeatable)")
    parser.add_argument("--figures", action="append", default=[], help="Optional standalone figure file or directory")
    parser.add_argument("--out-dir", default="/app/work/materials", help="Output directory for extracted profiles & assets")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    assets_dir = out_dir / "extracted_assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    summary: dict[str, Any] = {}

    tpl_path = Path(args.template)
    if not tpl_path.is_file():
        raise SystemExit(f"Template not found: {tpl_path}")
    tpl_profile = inspect_template(tpl_path, out_dir)
    summary["template"] = {
        "name": tpl_profile["template_name"],
        "aspect": tpl_profile["aspect_label"],
        "layouts": tpl_profile["layout_count"],
        "master_bg_hex": tpl_profile["theme"].get("master_bg_hex"),
        "master_decor_count": len(tpl_profile.get("master_decor_shapes", [])),
        "roles": tpl_profile["role_to_layout_indices"],
    }

    if args.source_deck:
        sd_path = Path(args.source_deck)
        if sd_path.is_file():
            sd = inspect_source_deck(sd_path, out_dir, assets_dir)
            summary["source_deck"] = {
                "slides": sd["slide_count"],
                "dimensions_in": sd["dimensions_in"],
                "images_extracted": sum(len(s["images"]) for s in sd["slides"]),
                "charts_extracted": sum(len(s.get("charts", [])) for s in sd["slides"]),
            }
        else:
            summary["source_deck"] = {"error": f"not_found: {sd_path}"}

    if args.paper:
        paper_summaries = []
        combined_md: list[str] = []
        all_indices: list[dict[str, Any]] = []
        valid_papers = [Path(p) for p in args.paper if Path(p).is_file()]
        multi_paper = len(valid_papers) > 1
        for p_path in valid_papers:
            idx, md_lines = inspect_pdf_paper(p_path, assets_dir, multi_paper=multi_paper)
            all_indices.append(idx)
            stem = re.sub(r"[^A-Za-z0-9_-]+", "_", p_path.stem)
            (out_dir / f"source_paper_{stem}.md").write_text("\n".join(md_lines), encoding="utf-8")
            combined_md.extend(md_lines)
            paper_summaries.append(
                {
                    "file": p_path.name,
                    "backend": idx.get("backend"),
                    "pages": idx["page_count"],
                    "captions": len(idx["captions"]),
                    "tables": len(idx.get("extracted_tables", [])),
                    "images_extracted": len(idx["extracted_images"]),
                    "ocr_recommended_pages": idx["ocr_recommended_pages"],
                }
            )
        if combined_md:
            (out_dir / "source_paper.md").write_text("\n".join(combined_md), encoding="utf-8")
        if len(all_indices) == 1:
            (out_dir / "source_index.json").write_text(json.dumps(all_indices[0], ensure_ascii=False, indent=2), encoding="utf-8")
        elif len(all_indices) > 1:
            merged = {
                "papers": all_indices,
                "page_count": sum(x["page_count"] for x in all_indices),
                "ocr_recommended_pages": [p for x in all_indices for p in x["ocr_recommended_pages"]],
                "captions": [c for x in all_indices for c in x["captions"]],
                "extracted_tables": [t for x in all_indices for t in x.get("extracted_tables", [])],
                "extracted_images": [im for x in all_indices for im in x["extracted_images"]],
            }
            (out_dir / "source_index.json").write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        summary["papers"] = paper_summaries

    fig_files: list[Path] = []
    for f_str in args.figures:
        fp = Path(f_str)
        if fp.is_dir():
            for child in sorted(fp.iterdir()):
                if child.suffix.lower() in (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".svg", ".pdf"):
                    fig_files.append(child)
        elif fp.is_file():
            fig_files.append(fp)
    if fig_files:
        cat = inspect_standalone_figures(fig_files)
        (out_dir / "figures_catalog.json").write_text(json.dumps(cat, ensure_ascii=False, indent=2), encoding="utf-8")
        summary["standalone_figures"] = len(cat)

    print(f"[inspect_materials] out_dir={out_dir}")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
