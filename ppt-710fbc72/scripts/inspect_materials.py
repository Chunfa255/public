#!/usr/bin/env python3
"""Step 2: Deeply inspect target PPTX template, optional starting PPTX deck, PDF papers, and figure assets."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import xml.etree.ElementTree as ET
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


def parse_theme_xml(prs: Any) -> dict[str, Any]:
    """Extract theme color scheme (clrScheme) and font scheme (fontScheme) from slide master theme part."""
    result: dict[str, Any] = {
        "theme_name": None,
        "colors": {},
        "fonts": {
            "major_latin": None,
            "major_ea": None,
            "minor_latin": None,
            "minor_ea": None,
        },
    }
    try:
        master = prs.slide_masters[0]
        theme_part = None
        for rel in master.part.rels.values():
            if "theme" in str(rel.reltype).lower():
                theme_part = rel.target_part
                break
        if theme_part is None:
            return result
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
                # Also check Hans script fallback font in theme
                if not result["fonts"][f"{prefix}_ea"]:
                    for fnode in node.findall("a:font", NS):
                        if fnode.attrib.get("script") in ("Hans", "Hant") and fnode.attrib.get("typeface"):
                            result["fonts"][f"{prefix}_ea"] = fnode.attrib["typeface"]
                            break
    except Exception as exc:
        result["theme_parse_warning"] = str(exc)
    return result


def classify_layout_role(layout_name: str, placeholders: list[dict[str, Any]]) -> str:
    nl = layout_name.lower()
    types = [p["type"] for p in placeholders]
    body_like = [p for p in placeholders if p["type"] in ("BODY", "OBJECT", "CHART", "TABLE")]
    has_title = any(t in ("TITLE", "CENTER_TITLE") for t in types)
    has_sub = "SUBTITLE" in types
    has_pic = "PICTURE" in types

    if any(k in nl for k in ("title slide", "cover", "封面", "首页", "标题幻灯片")) or ("CENTER_TITLE" in types and has_sub):
        return "cover"
    if any(k in nl for k in ("section", "divider", "章节", "过渡", "节标题")):
        return "section"
    if has_pic and has_title:
        return "picture_caption"
    if any(k in nl for k in ("two content", "comparison", "two column", "两栏", "双栏", "比较", "对比")) or (has_title and len(body_like) >= 2):
        return "two_column"
    if has_title and len(body_like) == 1:
        return "title_content"
    if has_title and has_sub and not body_like:
        return "cover"
    if has_title and not body_like and not has_sub:
        return "title_only"
    if any(k in nl for k in ("blank", "空白")) or (not has_title and not body_like):
        return "blank"
    return "title_content"


def inspect_template(template_path: Path, out_dir: Path) -> dict[str, Any]:
    from pptx import Presentation  # type: ignore

    prs = Presentation(str(template_path))
    w_in = emu_to_in(prs.slide_width)
    h_in = emu_to_in(prs.slide_height)
    ratio = round(w_in / h_in, 4) if h_in else 0.0
    ratio_label = "16:9" if abs(ratio - 16 / 9) < 0.08 else ("4:3" if abs(ratio - 4 / 3) < 0.08 else f"{w_in}x{h_in}")

    theme = parse_theme_xml(prs)
    layouts: list[dict[str, Any]] = []
    role_map: dict[str, list[int]] = {}
    content_boxes: list[tuple[float, float, float, float]] = []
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
            if ph_type in ("BODY", "OBJECT") and width > w_in * 0.45 and height > h_in * 0.35:
                content_boxes.append((left, top, width, height))
            if ph_type == "TITLE" and width > w_in * 0.4:
                title_boxes.append((left, top, width, height))

        role = classify_layout_role(layout.name, phs)
        role_map.setdefault(role, []).append(idx)
        layouts.append(
            {
                "layout_idx": idx,
                "name": layout.name,
                "role": role,
                "placeholders": phs,
            }
        )

    if content_boxes:
        # Prefer the largest single body placeholder directly (avoids mixing top/height from different layouts)
        best_box = max(content_boxes, key=lambda b: b[2] * b[3])
        safe_content = {
            "left_in": round(best_box[0], 3),
            "top_in": round(best_box[1], 3),
            "width_in": round(best_box[2], 3),
            "height_in": round(min(best_box[3], h_in - best_box[1] - 0.48), 3),
            "source": "derived_from_body_placeholders",
        }
    else:
        safe_content = {
            "left_in": round(w_in * 0.055, 3),
            "top_in": round(h_in * 0.17, 3),
            "width_in": round(w_in * 0.89, 3),
            "height_in": round(h_in * 0.73, 3),
            "source": "fallback_safe_margin",
        }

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
            "top_in": round(h_in * 0.04, 3),
            "width_in": round(w_in * 0.89, 3),
            "height_in": round(h_in * 0.105, 3),
        }

    # Check if template already contains sample slides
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
        "role_to_layout_indices": role_map,
        "safe_title_box": safe_title,
        "safe_content_box": safe_content,
        "layouts": layouts,
    }

    (out_dir / "template_profile.json").write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")

    # Compact human/agent readable Markdown summary
    md_lines = [
        f"# Target Template Summary: `{template_path.name}`",
        f"- Dimensions: `{w_in} x {h_in} in` (`{ratio_label}`), Masters: `{len(prs.slide_masters)}`, Layouts: `{len(layouts)}`, Sample slides: `{len(existing_slides)}`",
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
        md_lines.append(f"- `[{lay['layout_idx']}]` **{lay['name']}** -> role=`{lay['role']}` | placeholders: {ph_desc or 'none'}")
    (out_dir / "template_summary.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    return profile


def inspect_source_deck(deck_path: Path, out_dir: Path, assets_dir: Path) -> dict[str, Any]:
    from pptx import Presentation  # type: ignore
    from pptx.enum.shapes import MSO_SHAPE_TYPE  # type: ignore

    prs = Presentation(str(deck_path))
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
        other_visuals: list[str] = []
        img_counter = 0

        for sh in slide.shapes:
            if sh.shape_type == MSO_SHAPE_TYPE.PICTURE:
                img_counter += 1
                try:
                    ext = sh.image.ext or "png"
                    blob = sh.image.blob
                    fname = f"deck_s{s_idx:02d}_img{img_counter:02d}.{ext}"
                    fpath = assets_dir / fname
                    fpath.write_bytes(blob)
                    nat_w, nat_h = sh.image.size
                    nat_ar = round(nat_w / nat_h, 4) if nat_h else 0.0
                    ren_w, ren_h = emu_to_in(sh.width), emu_to_in(sh.height)
                    ren_ar = round(ren_w / ren_h, 4) if ren_h else 0.0
                    dist_pct = round(abs(ren_ar - nat_ar) / nat_ar * 100.0, 2) if nat_ar else 0.0
                    images.append(
                        {
                            "asset_path": str(fpath),
                            "shape_name": sh.name,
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
                rows = []
                for r in tbl.rows:
                    rows.append([c.text.strip().replace("\n", " ") for c in r.cells])
                tables.append({"shape_name": sh.name, "rows": rows})
            elif sh.has_chart:
                other_visuals.append(f"native_chart:{sh.name}")
            elif sh.shape_type == MSO_SHAPE_TYPE.GROUP:
                other_visuals.append(f"group_shape:{sh.name}")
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
                            "is_title": sh == slide.shapes.title,
                            "bbox_in": [emu_to_in(sh.left), emu_to_in(sh.top), emu_to_in(sh.width), emu_to_in(sh.height)],
                            "paragraphs": paras,
                        }
                    )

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
        for im in images:
            if "asset_path" in im:
                md_lines.append(f"- [Image] `{im['asset_path']}` ({im['natural_px'][0]}x{im['natural_px'][1]}px, source_distortion={im['source_distortion_pct']}%)")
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


def sort_blocks_reading_order(blocks: list[tuple[float, float, float, float, str]], page_w: float) -> list[tuple[float, float, float, float, str]]:
    """Simple column-aware reading order: full-width bands first, split 2-column zones cleanly."""
    if not blocks or page_w <= 0:
        return blocks
    mid = page_w * 0.5
    left_narrow = [b for b in blocks if b[2] < mid + page_w * 0.04 and (b[2] - b[0]) < page_w * 0.52]
    right_narrow = [b for b in blocks if b[0] > mid - page_w * 0.04 and (b[2] - b[0]) < page_w * 0.52]
    if len(left_narrow) >= 2 and len(right_narrow) >= 2:
        wide_top = sorted([b for b in blocks if b not in left_narrow and b not in right_narrow and b[1] < page_w * 0.35], key=lambda x: (x[1], x[0]))
        wide_bot = sorted([b for b in blocks if b not in left_narrow and b not in right_narrow and b not in wide_top], key=lambda x: (x[1], x[0]))
        return wide_top + sorted(left_narrow, key=lambda x: (x[1], x[0])) + sorted(right_narrow, key=lambda x: (x[1], x[0])) + wide_bot
    return sorted(blocks, key=lambda x: (round(x[1], 1), round(x[0], 1)))


def inspect_pdf_paper(pdf_path: Path, out_dir: Path, assets_dir: Path) -> dict[str, Any]:
    pages_data: list[dict[str, Any]] = []
    captions: list[dict[str, Any]] = []
    extracted_images: list[dict[str, Any]] = []
    ocr_recommended: list[int] = []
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
            raw_blocks = []
            for blk in page.get_text("blocks"):
                if len(blk) >= 5 and isinstance(blk[4], str):
                    txt = re.sub(r"[ \t]+", " ", blk[4].strip())
                    txt = re.sub(r"-\n([a-z])", r"\1", txt)
                    if txt:
                        raw_blocks.append((float(blk[0]), float(blk[1]), float(blk[2]), float(blk[3]), txt))
            ordered = sort_blocks_reading_order(raw_blocks, pw)
            p_blocks: list[dict[str, Any]] = []
            total_chars = 0
            md_lines.append(f"## Page {page_num}")
            for b_i, (x0, y0, x1, y1, txt) in enumerate(ordered, 1):
                bid = f"p{page_num:02d}_b{b_i:03d}"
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

            # Extract meaningful embedded raster figures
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
                    fname = f"pdf_p{page_num:02d}_img{img_k:02d}.{ext}"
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
        # Fallback to pdftotext
        backend = f"pdftotext_fallback ({exc})"
        proc = subprocess.run(["pdftotext", "-layout", str(pdf_path), "-"], capture_output=True, text=True, check=False)
        for p_idx, page_txt in enumerate(proc.stdout.split("\f"), 1):
            t = page_txt.strip()
            if not t:
                continue
            bid = f"p{p_idx:02d}_b001"
            pages_data.append({"page": p_idx, "char_count": len(t), "block_count": 1, "blocks": [{"block_id": bid, "text": t}]})
            md_lines.append(f"## Page {p_idx}\n[{bid}] {t}\n")

    index = {
        "paper_path": str(pdf_path),
        "backend": backend,
        "page_count": len(pages_data),
        "ocr_recommended_pages": ocr_recommended,
        "captions": captions,
        "extracted_images": extracted_images,
        "pages": pages_data,
    }
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", pdf_path.stem)
    (out_dir / f"source_paper_{stem}.md").write_text("\n".join(md_lines), encoding="utf-8")
    (out_dir / "source_paper.md").write_text("\n".join(md_lines), encoding="utf-8")
    (out_dir / "source_index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    return index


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
    parser = argparse.ArgumentParser(description="Inspect target PPTX template, starting deck, PDF paper, and figures.")
    parser.add_argument("--template", required=True, help="Target PPTX template path")
    parser.add_argument("--source-deck", default=None, help="Optional existing/starting PPTX deck path")
    parser.add_argument("--paper", action="append", default=[], help="Optional PDF paper path (repeatable)")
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
            }
        else:
            summary["source_deck"] = {"error": f"not_found: {sd_path}"}

    if args.paper:
        paper_summaries = []
        for p_str in args.paper:
            p_path = Path(p_str)
            if p_path.is_file():
                idx = inspect_pdf_paper(p_path, out_dir, assets_dir)
                paper_summaries.append(
                    {
                        "file": p_path.name,
                        "pages": idx["page_count"],
                        "captions": len(idx["captions"]),
                        "images_extracted": len(idx["extracted_images"]),
                        "ocr_recommended_pages": idx["ocr_recommended_pages"],
                    }
                )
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
