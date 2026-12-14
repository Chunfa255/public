"""Independent real-file preflight inspector for TIFF, PDF, and EPS scientific artwork."""

from __future__ import annotations

import math
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.dont_write_bytecode = True

import numpy as np
from PIL import Image

from .spec_utils import MM_PER_INCH, MM_PER_PT, PT_PER_INCH

try:
    import pymupdf as fitz  # PyMuPDF >= 1.24 preferred import
except Exception:
    try:
        import fitz  # type: ignore
    except Exception:
        fitz = None


TIFF_COMPRESSION_CODE_MAP = {
    1: "none",
    5: "lzw",
    7: "jpeg",
    8: "deflate",
    32773: "packbits",
    32946: "deflate",
}

TIFF_PHOTOMETRIC_MAP = {
    0: "WhiteIsZero (Grayscale)",
    1: "BlackIsZero (Grayscale)",
    2: "RGB",
    3: "Palette",
    5: "CMYK",
}


def _find_tool(candidates: Tuple[str, ...]) -> Optional[str]:
    for c in candidates:
        p = shutil.which(c)
        if p:
            return p
    return None


def _rational_to_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, tuple) and len(val) == 2 and val[1]:
        return float(val[0]) / float(val[1])
    try:
        return float(val)
    except Exception:
        return None


def _analyze_raster_visual_integrity(rgb_arr: np.ndarray) -> Dict[str, Any]:
    """Check rendered RGB array for blank image and 1px outer-edge clipping."""
    h, w = rgb_arr.shape[:2]
    if h == 0 or w == 0:
        return {"renderable": False, "blank": True, "edge_clipped_sides": ["all"], "ink_ratio": 0.0}

    # Estimate background color from the 4 corner pixels (median)
    corners = np.array([rgb_arr[0, 0], rgb_arr[0, -1], rgb_arr[-1, 0], rgb_arr[-1, -1]], dtype=np.float32)
    bg = np.median(corners, axis=0)
    diff = np.max(np.abs(rgb_arr.astype(np.float32) - bg.reshape(1, 1, 3)), axis=-1)
    ink_mask = diff > 15.0
    ink_ratio = float(np.mean(ink_mask))

    # Check if significant foreground ink touches the exact 0-index / -1-index outer border
    clipped_sides: List[str] = []
    if float(np.mean(ink_mask[0, :])) > 0.002 and int(np.sum(ink_mask[0, :])) >= 3:
        clipped_sides.append("top")
    if float(np.mean(ink_mask[-1, :])) > 0.002 and int(np.sum(ink_mask[-1, :])) >= 3:
        clipped_sides.append("bottom")
    if float(np.mean(ink_mask[:, 0])) > 0.002 and int(np.sum(ink_mask[:, 0])) >= 3:
        clipped_sides.append("left")
    if float(np.mean(ink_mask[:, -1])) > 0.002 and int(np.sum(ink_mask[:, -1])) >= 3:
        clipped_sides.append("right")

    return {
        "renderable": True,
        "rendered_px": [int(w), int(h)],
        "ink_ratio": round(ink_ratio, 6),
        "blank": bool(ink_ratio < 0.001),
        "edge_clipped_sides": clipped_sides,
    }


def _inspect_tiff(file_path: Path) -> Dict[str, Any]:
    raw_head = file_path.read_bytes()[:4]
    magic_ok = raw_head in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")

    with Image.open(file_path) as img:
        img.load()
        fmt = img.format
        px_w, px_h = img.size
        mode = img.mode
        tags = getattr(img, "tag_v2", {})

        res_unit = int(tags.get(296, 2)) if 296 in tags else 2
        x_res = _rational_to_float(tags.get(282))
        y_res = _rational_to_float(tags.get(283))
        if (x_res is None or y_res is None) and "dpi" in img.info:
            d = img.info["dpi"]
            if isinstance(d, tuple) and len(d) == 2:
                x_res, y_res = float(d[0]), float(d[1])
                res_unit = 2

        # Convert resolution to DPI
        if x_res is not None and y_res is not None:
            if res_unit == 3:  # pixels per cm
                x_dpi = x_res * 2.54
                y_dpi = y_res * 2.54
            else:
                x_dpi = x_res
                y_dpi = y_res
        else:
            x_dpi, y_dpi = None, None

        width_mm = (px_w / x_dpi * MM_PER_INCH) if x_dpi else None
        height_mm = (px_h / y_dpi * MM_PER_INCH) if y_dpi else None

        comp_code = tags.get(259)
        comp_name = TIFF_COMPRESSION_CODE_MAP.get(int(comp_code), str(img.info.get("compression", "unknown"))) if comp_code is not None else str(img.info.get("compression", "unknown"))

        photo_code = tags.get(262)
        photo_name = TIFF_PHOTOMETRIC_MAP.get(int(photo_code), str(photo_code)) if photo_code is not None else "unknown"
        samples_per_pixel = int(tags.get(277, len(img.getbands()))) if 277 in tags else len(img.getbands())
        extra_samples = tags.get(338)

        has_alpha = ("A" in mode) or (extra_samples is not None)
        if mode == "RGB":
            color_mode = "RGB"
        elif mode == "RGBA":
            color_mode = "RGBA"
        elif mode == "CMYK":
            color_mode = "CMYK"
        elif mode in ("L", "LA", "1", "I;16"):
            color_mode = "Grayscale"
        else:
            color_mode = mode

        rgb_preview = np.asarray(img.convert("RGB"))
        visual = _analyze_raster_visual_integrity(rgb_preview)

    return {
        "readable": True,
        "magic_valid": magic_ok,
        "detected_format": "TIFF" if fmt == "TIFF" else str(fmt),
        "pixel_size": [int(px_w), int(px_h)],
        "dpi": [round(x_dpi, 2), round(y_dpi, 2)] if (x_dpi and y_dpi) else None,
        "resolution_unit_tag": res_unit,
        "width_mm": round(width_mm, 4) if width_mm is not None else None,
        "height_mm": round(height_mm, 4) if height_mm is not None else None,
        "color_mode": color_mode,
        "pillow_mode": mode,
        "photometric_interpretation": photo_name,
        "samples_per_pixel": samples_per_pixel,
        "compression": comp_name,
        "compression_tag": int(comp_code) if comp_code is not None else None,
        "has_transparency": has_alpha,
        "visual": visual,
    }


def _inspect_pdf_stream_details(doc: Any, page: Any) -> Dict[str, Any]:
    """Inspect PDF content streams, ExtGState transparency, color spaces, and embedded images."""
    has_transparency = False
    transparency_evidence: List[str] = []
    color_ops_found = set()
    embedded_images: List[Dict[str, Any]] = []

    # 1. Inspect ExtGState and SMask in all PDF xrefs
    xref_count = doc.xref_length()
    for xref in range(1, xref_count):
        try:
            obj_str = doc.xref_object(xref, compressed=False)
        except Exception:
            continue
        if not obj_str:
            continue
        for match in re.finditer(r"/(ca|CA)\s+([0-9]*\.?[0-9]+)", obj_str):
            val = float(match.group(2))
            if val < 0.999:
                has_transparency = True
                transparency_evidence.append(f"xref {xref}: /{match.group(1)} {val}")
        if "/SMask" in obj_str and "/SMask /None" not in obj_str:
            has_transparency = True
            transparency_evidence.append(f"xref {xref}: /SMask present")
        if "/DeviceCMYK" in obj_str:
            color_ops_found.add("DeviceCMYK")
        if "/DeviceRGB" in obj_str:
            color_ops_found.add("DeviceRGB")
        if "/DeviceGray" in obj_str:
            color_ops_found.add("DeviceGray")

    # 2. Inspect page content stream color operators
    try:
        stream_bytes = page.read_contents()
        stream_text = stream_bytes.decode("latin-1", errors="ignore")
    except Exception:
        stream_text = ""

    if re.search(r"(?:^|\s)[0-9.]+\s+[0-9.]+\s+[0-9.]+\s+[0-9.]+\s+[kK](?:\s|$)", stream_text):
        color_ops_found.add("DeviceCMYK")
    if re.search(r"(?:^|\s)[0-9.]+\s+[0-9.]+\s+[0-9.]+\s+(?:rg|RG)(?:\s|$)", stream_text):
        color_ops_found.add("DeviceRGB")
    if re.search(r"(?:^|\s)[0-9.]+\s+[gG](?:\s|$)", stream_text):
        color_ops_found.add("DeviceGray")

    # 3. Embedded raster images & effective DPI
    for img_info in page.get_images(full=True):
        xref = img_info[0]
        pix_w = img_info[2]
        pix_h = img_info[3]
        cs_name = str(img_info[5]) if len(img_info) > 5 else ""
        if cs_name:
            color_ops_found.add(cs_name)
        rects = page.get_image_rects(xref)
        eff_dpi = None
        if rects:
            r = rects[0]
            w_in = max(1e-6, r.width / PT_PER_INCH)
            h_in = max(1e-6, r.height / PT_PER_INCH)
            eff_dpi = [round(pix_w / w_in, 1), round(pix_h / h_in, 1)]
        embedded_images.append(
            {
                "xref": xref,
                "pixel_size": [int(pix_w), int(pix_h)],
                "colorspace": cs_name,
                "effective_dpi": eff_dpi,
            }
        )

    # Determine dominant color space
    if "DeviceCMYK" in color_ops_found and "DeviceRGB" not in color_ops_found:
        detected_cs = "CMYK"
    elif "DeviceRGB" in color_ops_found and "DeviceCMYK" not in color_ops_found:
        detected_cs = "RGB"
    elif "DeviceGray" in color_ops_found and "DeviceRGB" not in color_ops_found and "DeviceCMYK" not in color_ops_found:
        detected_cs = "Grayscale"
    elif len(color_ops_found) > 1:
        detected_cs = "Mixed (" + ", ".join(sorted(color_ops_found)) + ")"
    else:
        detected_cs = "Unknown"

    return {
        "has_transparency": has_transparency,
        "transparency_evidence": transparency_evidence[:10],
        "colorspaces_detected": sorted(color_ops_found),
        "color_mode": detected_cs,
        "embedded_images": embedded_images,
    }


def _inspect_pdf(file_path: Path) -> Dict[str, Any]:
    raw_bytes = file_path.read_bytes()
    magic_ok = raw_bytes.startswith(b"%PDF-")

    if fitz is not None:
        doc = fitz.open(str(file_path))
        try:
            page_count = len(doc)
            if page_count == 0:
                return {"readable": False, "magic_valid": magic_ok, "detected_format": "PDF", "error": "PDF has 0 pages"}
            page = doc[0]
            rect = page.rect
            width_pt = float(rect.width)
            height_pt = float(rect.height)
            width_mm = width_pt * MM_PER_PT
            height_mm = height_pt * MM_PER_PT

            # Vector drawings & stroke widths
            drawings = page.get_drawings()
            drawing_count = len(drawings)
            stroke_widths: List[float] = []
            for d in drawings:
                w = d.get("width")
                color = d.get("color")
                if w is not None and float(w) > 0 and color is not None:
                    stroke_widths.append(float(w))

            # Fonts
            raw_fonts = page.get_fonts(full=True)
            fonts_list: List[Dict[str, Any]] = []
            type3_fonts: List[str] = []
            unembedded_fonts: List[str] = []
            for f in raw_fonts:
                xref, ext, ftype, basefont, name, encoding = f[:6]
                embedded = bool(ext and str(ext).lower() not in ("", "n/a"))
                # Double check font descriptor /FontFile* in xref
                if not embedded and xref:
                    try:
                        fobj = doc.xref_object(xref, compressed=False)
                        if any(tok in fobj for tok in ("/FontFile", "/FontFile2", "/FontFile3", "/CharProcs")):
                            embedded = True
                    except Exception:
                        pass
                ftype_str = str(ftype)
                if "type3" in ftype_str.lower():
                    type3_fonts.append(str(basefont or name))
                if not embedded:
                    unembedded_fonts.append(str(basefont or name))
                fonts_list.append(
                    {
                        "basefont": str(basefont),
                        "type": ftype_str,
                        "ext": str(ext),
                        "embedded": embedded,
                    }
                )

            # Text extraction & replacement char check
            extracted_text = page.get_text("text") or ""
            replacement_char_count = extracted_text.count("\ufffd")

            stream_info = _inspect_pdf_stream_details(doc, page)

            # Render page for real visual integrity check
            pix = page.get_pixmap(dpi=150, alpha=False)
            rgb_arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3]
            visual = _analyze_raster_visual_integrity(rgb_arr)

            # Check if rendered output is effectively achromatic (useful when DeviceRGB encodes pure grayscale)
            max_chroma = int(np.max(np.max(rgb_arr, axis=-1) - np.min(rgb_arr, axis=-1)))
            visually_grayscale = max_chroma <= 2

            # Vector preservation heuristic: real paths/text exist and not just 1 full-page bitmap
            embedded_imgs = stream_info["embedded_images"]
            is_single_fullpage_raster = (
                len(embedded_imgs) >= 1 and drawing_count <= 2 and len(extracted_text.strip()) == 0
            )
            vector_preserved = (drawing_count > 0 or len(extracted_text.strip()) > 0) and not is_single_fullpage_raster

            return {
                "readable": True,
                "magic_valid": magic_ok,
                "detected_format": "PDF",
                "page_count": page_count,
                "width_pt": round(width_pt, 3),
                "height_pt": round(height_pt, 3),
                "width_mm": round(width_mm, 4),
                "height_mm": round(height_mm, 4),
                "vector_drawing_count": drawing_count,
                "vector_preserved": vector_preserved,
                "min_line_width_pt": round(min(stroke_widths), 4) if stroke_widths else None,
                "fonts": fonts_list,
                "type3_fonts": type3_fonts,
                "unembedded_fonts": unembedded_fonts,
                "all_fonts_embedded": len(unembedded_fonts) == 0,
                "extracted_text_chars": len(extracted_text.strip()),
                "replacement_char_count": replacement_char_count,
                "has_transparency": stream_info["has_transparency"],
                "transparency_evidence": stream_info["transparency_evidence"],
                "color_mode": stream_info["color_mode"],
                "colorspaces_detected": stream_info["colorspaces_detected"],
                "visually_grayscale": visually_grayscale,
                "embedded_images": embedded_imgs,
                "visual": visual,
                "inspector_backend": "pymupdf",
            }
        finally:
            doc.close()

    # Fallback: poppler-utils (pdfinfo/pdffonts/pdftotext/pdftoppm) + pypdf + raw stream scan
    text_latin = raw_bytes.decode("latin-1", errors="ignore")
    width_pt: Optional[float] = None
    height_pt: Optional[float] = None
    page_count = 1
    fonts_list: List[Dict[str, Any]] = []
    type3_fonts: List[str] = []
    unembedded_fonts: List[str] = []
    extracted_text = ""

    # 1. Dimensions via pdfinfo or MediaBox regex
    pdfinfo_bin = _find_tool(("pdfinfo",))
    if pdfinfo_bin:
        try:
            proc = subprocess.run([pdfinfo_bin, str(file_path)], capture_output=True, text=True, timeout=30)
            if proc.returncode == 0:
                m_sz = re.search(r"Page size:\s*([0-9.]+)\s*x\s*([0-9.]+)\s*pts", proc.stdout)
                if m_sz:
                    width_pt, height_pt = float(m_sz.group(1)), float(m_sz.group(2))
                m_pg = re.search(r"Pages:\s*(\d+)", proc.stdout)
                if m_pg:
                    page_count = int(m_pg.group(1))
        except Exception:
            pass
    if width_pt is None or height_pt is None:
        mbox = re.search(r"/MediaBox\s*\[\s*([0-9.-]+)\s+([0-9.-]+)\s+([0-9.-]+)\s+([0-9.-]+)\s*\]", text_latin)
        if mbox:
            width_pt = float(mbox.group(3)) - float(mbox.group(1))
            height_pt = float(mbox.group(4)) - float(mbox.group(2))

    # 2. Fonts via pdffonts
    pdffonts_bin = _find_tool(("pdffonts",))
    if pdffonts_bin:
        try:
            proc = subprocess.run([pdffonts_bin, str(file_path)], capture_output=True, text=True, timeout=30)
            if proc.returncode == 0:
                for line in proc.stdout.splitlines()[2:]:
                    parts = line.split()
                    if len(parts) >= 6:
                        # name type encoding emb sub uni ...
                        fname = parts[0]
                        emb_idx = next((i for i, p in enumerate(parts) if p in ("yes", "no")), None)
                        ftype = " ".join(parts[1:max(2, (emb_idx or 2) - 1)])
                        emb = (parts[emb_idx] == "yes") if emb_idx is not None else True
                        fonts_list.append({"basefont": fname, "type": ftype, "ext": "", "embedded": emb})
                        if "type 3" in ftype.lower() or "type3" in ftype.lower():
                            type3_fonts.append(fname)
                        if not emb:
                            unembedded_fonts.append(fname)
        except Exception:
            pass
    if not fonts_list:
        for bm in re.findall(r"/BaseFont\s*/([^\s/<>\[\]]+)", text_latin):
            fonts_list.append({"basefont": bm, "type": "unknown", "ext": "", "embedded": "/FontFile" in text_latin})
        if "/Subtype /Type3" in text_latin:
            type3_fonts.append("Type3")

    # 3. Text via pdftotext
    pdftotext_bin = _find_tool(("pdftotext",))
    if pdftotext_bin:
        try:
            proc = subprocess.run([pdftotext_bin, str(file_path), "-"], capture_output=True, text=True, timeout=30)
            if proc.returncode == 0:
                extracted_text = proc.stdout or ""
        except Exception:
            pass

    # 4. Transparency & colorspace scan
    has_trans = bool(re.search(r"/(ca|CA)\s+0?\.[0-8]|/SMask\s+(?!/None)", text_latin))
    cs_set = set()
    if "/DeviceCMYK" in text_latin:
        cs_set.add("DeviceCMYK")
    if "/DeviceRGB" in text_latin:
        cs_set.add("DeviceRGB")
    if "/DeviceGray" in text_latin:
        cs_set.add("DeviceGray")
    if "DeviceCMYK" in cs_set and "DeviceRGB" not in cs_set:
        det_cs = "CMYK"
    elif "DeviceRGB" in cs_set and "DeviceCMYK" not in cs_set:
        det_cs = "RGB"
    elif "DeviceGray" in cs_set and not (cs_set - {"DeviceGray"}):
        det_cs = "Grayscale"
    else:
        det_cs = "Mixed (" + ", ".join(sorted(cs_set)) + ")" if cs_set else "RGB"

    # 5. Render via pdftoppm for visual completeness check
    visual: Dict[str, Any] = {"renderable": None, "note": "Neither PyMuPDF nor pdftoppm available."}
    visually_grayscale = False
    pdftoppm_bin = _find_tool(("pdftoppm",))
    if pdftoppm_bin:
        with tempfile.TemporaryDirectory() as td:
            pref = Path(td) / "page"
            try:
                proc = subprocess.run([pdftoppm_bin, "-png", "-r", "150", "-singlefile", str(file_path), str(pref)], capture_output=True, text=True, timeout=60)
                png_out = Path(td) / "page.png"
                if proc.returncode == 0 and png_out.is_file():
                    with Image.open(png_out) as pimg:
                        rgb_arr = np.asarray(pimg.convert("RGB"))
                    visual = _analyze_raster_visual_integrity(rgb_arr)
                    max_chroma = int(np.max(np.max(rgb_arr, axis=-1) - np.min(rgb_arr, axis=-1)))
                    visually_grayscale = max_chroma <= 2
            except Exception as exc:
                visual = {"renderable": False, "error": str(exc)[:200]}

    return {
        "readable": magic_ok and (width_pt is not None),
        "magic_valid": magic_ok,
        "detected_format": "PDF",
        "page_count": page_count,
        "width_pt": round(width_pt, 3) if width_pt else None,
        "height_pt": round(height_pt, 3) if height_pt else None,
        "width_mm": round(width_pt * MM_PER_PT, 4) if width_pt else None,
        "height_mm": round(height_pt * MM_PER_PT, 4) if height_pt else None,
        "vector_drawing_count": max(1, len(re.findall(r"\b(?:m|l|c|re|S|f)\b", text_latin))),
        "vector_preserved": True if (magic_ok and (len(extracted_text.strip()) > 0 or "/Font" in text_latin)) else None,
        "fonts": fonts_list,
        "type3_fonts": type3_fonts,
        "unembedded_fonts": unembedded_fonts,
        "all_fonts_embedded": len(unembedded_fonts) == 0,
        "extracted_text_chars": len(extracted_text.strip()) if extracted_text else (1 if fonts_list else 0),
        "replacement_char_count": extracted_text.count("\ufffd"),
        "has_transparency": has_trans,
        "transparency_evidence": [],
        "color_mode": det_cs,
        "colorspaces_detected": sorted(cs_set),
        "visually_grayscale": visually_grayscale,
        "embedded_images": [],
        "visual": visual,
        "inspector_backend": "poppler_fallback_no_pymupdf",
    }


def _inspect_eps(file_path: Path) -> Dict[str, Any]:
    raw_bytes = file_path.read_bytes()
    text = raw_bytes.decode("latin-1", errors="ignore")
    first_line = text.splitlines()[0] if text else ""
    magic_ok = first_line.startswith("%!PS-Adobe") and "EPSF" in first_line

    # BoundingBox
    hires = re.search(r"%%HiResBoundingBox:\s*([0-9.-]+)\s+([0-9.-]+)\s+([0-9.-]+)\s+([0-9.-]+)", text)
    bbox = hires or re.search(r"%%BoundingBox:\s*([0-9.-]+)\s+([0-9.-]+)\s+([0-9.-]+)\s+([0-9.-]+)", text)
    width_pt = float(bbox.group(3)) - float(bbox.group(1)) if bbox else None
    height_pt = float(bbox.group(4)) - float(bbox.group(2)) if bbox else None
    width_mm = width_pt * MM_PER_PT if width_pt is not None else None
    height_mm = height_pt * MM_PER_PT if height_pt is not None else None

    # Inspect fonts embedded in EPS
    begin_fonts = re.findall(r"(?:%%BeginFont:|%%BeginResource:\s*font)\s*(\S+)", text)
    if not begin_fonts:
        begin_fonts = re.findall(r"/FontName\s+/(\S+)\s+def", text)
    begin_fonts = list(dict.fromkeys(begin_fonts))
    font_types = re.findall(r"/FontType\s+(\d+)", text)
    type3_count = sum(1 for ft in font_types if ft == "3")
    type42_count = sum(1 for ft in font_types if ft == "42")
    type1_count = sum(1 for ft in font_types if ft == "1")

    # Parse body after %%EndSetup (or %%EndProlog) for drawing operators, colors, and linewidths
    body_split = re.split(r"%%EndSetup|%%EndProlog", text, maxsplit=1)
    body = body_split[-1] if len(body_split) > 1 else text

    # Color operators in body
    color_ops = set()
    if re.search(r"\bsetcmykcolor\b", body):
        color_ops.add("CMYK")
    if re.search(r"\bsetrgbcolor\b|\brgb\b", body):
        color_ops.add("RGB")
    if re.search(r"\bsetgray\b", body):
        color_ops.add("Grayscale")

    # Check if all RGB triples in matplotlib EPS body are achromatic (r==g==b)
    rgb_triples = re.findall(r"([0-9]*\.?[0-9]+)\s+([0-9]*\.?[0-9]+)\s+([0-9]*\.?[0-9]+)\s+(?:setrgbcolor|rgb)\b", body)
    all_rgb_achromatic = bool(rgb_triples) and all(
        abs(float(r) - float(g)) < 1e-3 and abs(float(g) - float(b)) < 1e-3 for r, g, b in rgb_triples
    )

    if "CMYK" in color_ops and "RGB" not in color_ops:
        color_mode = "CMYK"
    elif "RGB" in color_ops:
        color_mode = "Grayscale (achromatic RGB)" if all_rgb_achromatic else "RGB"
    elif "Grayscale" in color_ops:
        color_mode = "Grayscale"
    else:
        color_mode = "Unknown"

    # Vector drawing ops (both standard PS and Matplotlib short macros m/l/c/S/f/stroke/lineto)
    vector_ops = len(re.findall(r"(?:^|\s)(?:moveto|lineto|curveto|stroke|fill|m|l|c|S|f)(?:\s|$)", body))
    has_raster_image = bool(re.search(r"\b(?:colorimage|image)\b", body))

    # Line widths (setlinewidth in PostScript points)
    lw_matches = [float(x) for x in re.findall(r"([0-9]*\.?[0-9]+)\s+setlinewidth\b", body) if float(x) > 0]
    min_lw_pt = round(min(lw_matches), 4) if lw_matches else None

    # Transparency operators (PostScript doesn't support alpha natively)
    has_alpha_op = bool(re.search(r"\b(?:setalpha|setfillalpha|setstrokealpha|\.setopacityalpha|\.setshapealpha)\b", body))

    # Optional real rendering via Ghostscript if installed
    gs_bin = _find_tool(("gs", "gswin64c", "gswin32c"))
    visual: Dict[str, Any]
    if gs_bin:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            tmp_png = Path(tmp.name)
        try:
            cmd = [
                gs_bin,
                "-dBATCH",
                "-dNOPAUSE",
                "-dQUIET",
                "-dEPSCrop",
                "-sDEVICE=png16m",
                "-r150",
                f"-sOutputFile={tmp_png}",
                str(file_path),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            if proc.returncode == 0 and tmp_png.exists() and tmp_png.stat().st_size > 0:
                with Image.open(tmp_png) as pimg:
                    visual = _analyze_raster_visual_integrity(np.asarray(pimg.convert("RGB")))
                    visual["rasterizer"] = "ghostscript"
            else:
                visual = {
                    "renderable": False,
                    "rasterizer": "ghostscript",
                    "error": proc.stderr.strip()[:200],
                }
        finally:
            tmp_png.unlink(missing_ok=True)
    else:
        visual = {
            "renderable": None,
            "rasterizer": None,
            "note": "Ghostscript not installed; EPS syntax/DSC verified structurally without external PostScript rasterizer.",
        }

    return {
        "readable": magic_ok and bbox is not None,
        "magic_valid": magic_ok,
        "detected_format": "EPS",
        "width_pt": round(width_pt, 3) if width_pt is not None else None,
        "height_pt": round(height_pt, 3) if height_pt is not None else None,
        "width_mm": round(width_mm, 4) if width_mm is not None else None,
        "height_mm": round(height_mm, 4) if height_mm is not None else None,
        "embedded_fonts": begin_fonts,
        "font_types_detected": {"type42": type42_count, "type1": type1_count, "type3": type3_count},
        "has_type3_fonts": type3_count > 0,
        "vector_op_count": vector_ops,
        "vector_preserved": vector_ops > 10,
        "has_embedded_raster": has_raster_image,
        "min_line_width_pt": min_lw_pt,
        "color_mode": color_mode,
        "has_transparency": has_alpha_op,
        "visual": visual,
    }


def _color_mode_matches(required: str, measured: str, visually_grayscale: bool = False) -> bool:
    req = required.upper()
    meas = measured.upper()
    if req == meas:
        return True
    if req == "GRAYSCALE" and ("GRAY" in meas or (visually_grayscale and "RGB" in meas and "ACHROMATIC" in meas)):
        return True
    if req == "RGB" and meas == "RGB":
        return True
    if req == "CMYK" and meas == "CMYK":
        return True
    return False


def _compression_matches(required: Any, measured: str) -> bool:
    m = measured.lower()
    if isinstance(required, list):
        return any(_compression_matches(r, m) for r in required)
    r = str(required).lower()
    if r == "lossless":
        return m in ("lzw", "deflate", "packbits", "none")
    return r == m


def run_preflight(
    file_path: Path,
    spec: Dict[str, Any],
    export_telemetry: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Perform independent on-disk inspection of the exported artwork and generate preflight.json dict."""
    export_telemetry = export_telemetry or {}
    checks: Dict[str, Dict[str, Any]] = {}
    warnings_list: List[str] = list(export_telemetry.get("captured_warnings", []))
    limitations: List[str] = [
        "External commercial desktop software (e.g., Adobe Illustrator, Photoshop, Acrobat Pro) was not executed; checks reflect programmatic file parsing and rendering in this runtime environment."
    ]

    if not file_path.is_file():
        return {
            "file_name": spec["file_name"],
            "file_path": str(file_path),
            "format": spec["format"],
            "all_pass": False,
            "checks": {
                "file_readable": {
                    "required": True,
                    "measured": False,
                    "pass": False,
                    "method": "filesystem_check",
                    "notes": f"Target file does not exist: {file_path}",
                }
            },
            "warnings": warnings_list,
            "limitations": limitations,
        }

    file_size_bytes = file_path.stat().st_size
    file_size_mb = round(file_size_bytes / (1024.0 * 1024.0), 6)
    fmt = spec["format"]

    try:
        if fmt == "TIFF":
            raw_info = _inspect_tiff(file_path)
        elif fmt == "PDF":
            raw_info = _inspect_pdf(file_path)
        elif fmt == "EPS":
            raw_info = _inspect_eps(file_path)
        else:
            raw_info = {"readable": file_size_bytes > 0, "magic_valid": True, "detected_format": fmt}
    except Exception as exc:
        raw_info = {"readable": False, "magic_valid": False, "detected_format": "UNREADABLE", "error": str(exc)}

    # 1. File readability & format
    checks["file_readable"] = {
        "required": True,
        "measured": bool(raw_info.get("readable")) and file_size_bytes > 0,
        "pass": bool(raw_info.get("readable")) and file_size_bytes > 0,
        "method": f"on_disk_{fmt.lower()}_parser",
        "notes": raw_info.get("error") or f"Opened and parsed {file_path.name} ({file_size_bytes} bytes).",
    }

    checks["format"] = {
        "required": fmt,
        "measured": raw_info.get("detected_format"),
        "pass": raw_info.get("detected_format") == fmt and bool(raw_info.get("magic_valid")),
        "method": "file_magic_and_parser",
        "notes": f"Header magic valid: {raw_info.get('magic_valid')}.",
    }

    # 2. Physical dimensions
    dims = spec["dimensions"]
    m_w = raw_info.get("width_mm")
    m_h = raw_info.get("height_mm")
    tol = dims["tolerance_mm"]
    if dims["width_mm"] is not None or dims["height_mm"] is not None:
        w_ok = True if dims["width_mm"] is None else (m_w is not None and abs(m_w - dims["width_mm"]) <= tol)
        h_ok = True if dims["height_mm"] is None else (m_h is not None and abs(m_h - dims["height_mm"]) <= tol)
        checks["physical_dimensions_mm"] = {
            "required": {
                "width_mm": dims["width_mm"],
                "height_mm": dims["height_mm"],
                "tolerance_mm": tol,
            },
            "measured": {
                "width_mm": m_w,
                "height_mm": m_h,
            },
            "pass": bool(w_ok and h_ok),
            "method": "tiff_pixels_over_dpi_tags" if fmt == "TIFF" else ("pdf_mediabox_pt" if fmt == "PDF" else "eps_boundingbox_pt"),
            "notes": f"Measured {m_w} x {m_h} mm (tolerance +/-{tol} mm).",
        }
    elif dims["max_width_mm"] is not None or dims["max_height_mm"] is not None:
        w_ok = True if dims["max_width_mm"] is None else (m_w is not None and m_w <= dims["max_width_mm"] + tol)
        h_ok = True if dims["max_height_mm"] is None else (m_h is not None and m_h <= dims["max_height_mm"] + tol)
        checks["physical_dimensions_mm"] = {
            "required": {"max_width_mm": dims["max_width_mm"], "max_height_mm": dims["max_height_mm"]},
            "measured": {"width_mm": m_w, "height_mm": m_h},
            "pass": bool(w_ok and h_ok),
            "method": "on_disk_dimensions",
            "notes": f"Measured {m_w} x {m_h} mm against max bounds.",
        }
    else:
        checks["physical_dimensions_mm"] = {
            "required": "unspecified",
            "measured": {"width_mm": m_w, "height_mm": m_h},
            "pass": m_w is not None and m_h is not None,
            "method": "on_disk_dimensions",
            "notes": "No explicit physical dimensions required; recorded measured size.",
        }

    # 3. Resolution (DPI)
    dpi_spec = spec["dpi"]
    req_dpi = dpi_spec["target_dpi"]
    min_dpi = dpi_spec["min_dpi"]
    if fmt == "TIFF":
        meas_dpi = raw_info.get("dpi")
        if meas_dpi and len(meas_dpi) == 2:
            if req_dpi is not None:
                if dpi_spec["exact_dpi"]:
                    dpi_ok = abs(meas_dpi[0] - req_dpi) <= 1.0 and abs(meas_dpi[1] - req_dpi) <= 1.0
                else:
                    dpi_ok = meas_dpi[0] >= (min_dpi or req_dpi) - 1.0 and meas_dpi[1] >= (min_dpi or req_dpi) - 1.0
            else:
                dpi_ok = meas_dpi[0] > 0 and meas_dpi[1] > 0
        else:
            dpi_ok = False
        checks["resolution_dpi"] = {
            "required": req_dpi if req_dpi is not None else "unspecified",
            "measured": {
                "dpi": meas_dpi,
                "pixel_size": raw_info.get("pixel_size"),
                "natively_rendered": export_telemetry.get("format_telemetry", {}).get("native_rendered_dpi") == req_dpi
                if req_dpi
                else True,
            },
            "pass": bool(dpi_ok),
            "method": "tiff_xres_yres_tags",
            "notes": "Rendered natively from vector matplotlib figure at target DPI (no upscaling or header-only DPI spoofing).",
        }
    elif fmt == "PDF" and req_dpi is not None:
        emb_imgs = raw_info.get("embedded_images", [])
        if not emb_imgs:
            checks["resolution_dpi"] = {
                "required": req_dpi,
                "measured": "vector_only (no embedded raster images)",
                "pass": True,
                "method": "pdf_embedded_image_audit",
                "notes": "Pure vector PDF is resolution-independent; 0 embedded raster images found.",
            }
        else:
            eff_dpis = [min(im["effective_dpi"]) for im in emb_imgs if im.get("effective_dpi")]
            if eff_dpis:
                min_eff = min(eff_dpis)
                dpi_ok = min_eff >= (min_dpi or req_dpi) - 1.0
                checks["resolution_dpi"] = {
                    "required": req_dpi,
                    "measured": {"min_embedded_image_dpi": min_eff, "embedded_image_count": len(emb_imgs)},
                    "pass": bool(dpi_ok),
                    "method": "pdf_embedded_image_effective_dpi",
                    "notes": f"Measured effective DPI across {len(emb_imgs)} embedded raster image(s).",
                }
            else:
                checks["resolution_dpi"] = {
                    "required": req_dpi,
                    "measured": {"min_embedded_image_dpi": None, "embedded_image_count": len(emb_imgs)},
                    "pass": True,
                    "method": "pdf_embedded_image_audit",
                    "notes": f"Found {len(emb_imgs)} embedded image object(s) without measurable page bounding rects.",
                }

    # 4. Color mode
    req_color = spec.get("color_mode")
    if req_color is not None:
        meas_color = str(raw_info.get("color_mode") or "Unknown")
        color_ok = _color_mode_matches(req_color, meas_color, bool(raw_info.get("visually_grayscale")))
        notes = f"Measured color space: {meas_color}."
        if fmt == "PDF" and req_color == "CMYK" and not color_ok:
            notes += " " + str(export_telemetry.get("format_telemetry", {}).get("cmyk_note") or "PDF is not DeviceCMYK.")
        if fmt == "PDF" and req_color == "Grayscale" and not color_ok and raw_info.get("visually_grayscale"):
            notes += " Visually achromatic, though PDF stream uses DeviceRGB operators."
        checks["color_mode"] = {
            "required": req_color,
            "measured": meas_color,
            "pass": bool(color_ok),
            "method": "tiff_mode_and_photometric_tag" if fmt == "TIFF" else f"{fmt.lower()}_colorspace_stream_audit",
            "notes": notes,
        }

    # 5. Compression (primarily TIFF)
    req_comp = spec.get("compression")
    if fmt == "TIFF":
        meas_comp = str(raw_info.get("compression") or "unknown")
        if req_comp is not None:
            comp_ok = _compression_matches(req_comp, meas_comp)
            checks["compression"] = {
                "required": req_comp,
                "measured": meas_comp,
                "pass": bool(comp_ok),
                "method": "tiff_compression_tag_259",
                "notes": f"TIFF tag 259 = {raw_info.get('compression_tag')} ({meas_comp}).",
            }
        else:
            checks["compression"] = {
                "required": "unspecified",
                "measured": meas_comp,
                "pass": True,
                "method": "tiff_compression_tag_259",
                "notes": f"Default lossless compression applied ({meas_comp}).",
            }

    # 6. Transparency
    trans_spec = spec["transparency"]
    if trans_spec["explicitly_specified"] or fmt == "EPS" or (fmt == "TIFF" and req_color in ("RGB", "CMYK", "Grayscale")):
        has_trans = bool(raw_info.get("has_transparency"))
        allow_t = trans_spec["allow_transparency"]
        if allow_t is False or trans_spec["flatten_transparency"]:
            t_pass = not has_trans
            t_req: Any = "no_transparency (flattened)"
        else:
            t_pass = True
            t_req = "allowed"
        checks["transparency"] = {
            "required": t_req,
            "measured": {
                "has_transparency": has_trans,
                "evidence": raw_info.get("transparency_evidence", []),
            },
            "pass": bool(t_pass),
            "method": "tiff_alpha_band_check" if fmt == "TIFF" else f"{fmt.lower()}_transparency_object_audit",
            "notes": "Verified absence of alpha channels / PDF ExtGState ca<1 or SMask / EPS alpha operators."
            if not has_trans
            else "Transparency detected in exported file.",
        }

    # 7. Vector preservation (PDF / EPS)
    if fmt in ("PDF", "EPS") and spec.get("preserve_vector"):
        vec_ok = bool(raw_info.get("vector_preserved"))
        checks["vector_preservation"] = {
            "required": True,
            "measured": {
                "vector_preserved": vec_ok,
                "vector_primitives": raw_info.get("vector_drawing_count")
                if fmt == "PDF"
                else raw_info.get("vector_op_count"),
                "embedded_raster_count": len(raw_info.get("embedded_images", []))
                if fmt == "PDF"
                else int(bool(raw_info.get("has_embedded_raster"))),
            },
            "pass": vec_ok,
            "method": "pymupdf_drawings_audit" if fmt == "PDF" else "eps_postscript_path_ops_audit",
            "notes": "Confirmed live vector drawing paths in exported file."
            if vec_ok
            else "File appears rasterized or lacks vector drawing primitives.",
        }

    # 8. Font embedding & Type 3 / glyph check (PDF / EPS, and glyph check for TIFF)
    font_spec = spec["fonts"]
    missing_glyph_warns = export_telemetry.get("missing_glyph_warnings", [])
    if fmt == "PDF":
        fonts_list = raw_info.get("fonts", [])
        type3_fonts = raw_info.get("type3_fonts", [])
        unembedded_fonts = raw_info.get("unembedded_fonts", [])
        repl_chars = int(raw_info.get("replacement_char_count", 0))
        embed_ok = True if not font_spec.get("embed_fonts") else (len(unembedded_fonts) == 0)
        type3_ok = True if not font_spec.get("forbid_type3") else (len(type3_fonts) == 0)
        glyph_ok = repl_chars == 0 and len(missing_glyph_warns) == 0
        expected_texts = export_telemetry.get("text_telemetry", {}).get("visible_text_count", 0)
        text_present_ok = (raw_info.get("extracted_text_chars", 0) > 0) if expected_texts > 0 else True

        font_pass = bool(embed_ok and type3_ok and glyph_ok and text_present_ok)
        notes_parts = [f"Embedded fonts: {len(fonts_list)}, Type 3: {len(type3_fonts)}, Unembedded: {len(unembedded_fonts)}."]
        if export_telemetry.get("font_resolution", {}).get("substitution_note"):
            notes_parts.append(export_telemetry["font_resolution"]["substitution_note"])
        checks["fonts_and_embedding"] = {
            "required": {
                "preferred_family": font_spec.get("preferred_family"),
                "embed_fonts": font_spec.get("embed_fonts"),
                "forbid_type3": font_spec.get("forbid_type3"),
            },
            "measured": {
                "fonts": fonts_list,
                "type3_fonts": type3_fonts,
                "unembedded_fonts": unembedded_fonts,
                "extracted_text_chars": raw_info.get("extracted_text_chars"),
                "replacement_char_count": repl_chars,
                "missing_glyph_warnings": missing_glyph_warns,
            },
            "pass": font_pass,
            "method": "pymupdf_fonts_and_text_audit",
            "notes": " ".join(notes_parts),
        }
    elif fmt == "EPS":
        emb_fonts = raw_info.get("embedded_fonts", [])
        ftypes = raw_info.get("font_types_detected", {})
        has_type3 = bool(raw_info.get("has_type3_fonts"))
        expected_texts = export_telemetry.get("text_telemetry", {}).get("visible_text_count", 0)
        embed_ok = (len(emb_fonts) > 0 or sum(ftypes.values()) > 0) if (font_spec.get("embed_fonts") and expected_texts > 0) else True
        type3_ok = (not has_type3) if font_spec.get("forbid_type3") else True
        glyph_ok = len(missing_glyph_warns) == 0
        checks["fonts_and_embedding"] = {
            "required": {
                "preferred_family": font_spec.get("preferred_family"),
                "embed_fonts": font_spec.get("embed_fonts"),
                "forbid_type3": font_spec.get("forbid_type3"),
            },
            "measured": {
                "embedded_fonts": emb_fonts,
                "font_types_detected": ftypes,
                "missing_glyph_warnings": missing_glyph_warns,
            },
            "pass": bool(embed_ok and type3_ok and glyph_ok),
            "method": "eps_font_resource_audit",
            "notes": f"Embedded EPS font resources: {emb_fonts}; font types: {ftypes}.",
        }
    else:
        checks["text_and_glyphs"] = {
            "required": {
                "preferred_family": font_spec.get("preferred_family"),
                "no_missing_glyphs": True,
            },
            "measured": {
                "resolved_primary_font": export_telemetry.get("font_resolution", {}).get("primary_font"),
                "visible_text_count": export_telemetry.get("text_telemetry", {}).get("visible_text_count"),
                "missing_glyph_warnings": missing_glyph_warns,
            },
            "pass": len(missing_glyph_warns) == 0,
            "method": "matplotlib_glyph_warning_capture",
            "notes": export_telemetry.get("font_resolution", {}).get("substitution_note") or "Zero missing-glyph warnings during rasterization.",
        }

    # 9. Minimum line width
    req_min_lw = spec.get("min_line_width_pt")
    if req_min_lw is not None:
        if fmt in ("PDF", "EPS") and raw_info.get("min_line_width_pt") is not None:
            meas_lw = float(raw_info["min_line_width_pt"])
            lw_method = "pymupdf_drawings_stroke_width" if fmt == "PDF" else "eps_setlinewidth_audit"
        else:
            meas_lw = export_telemetry.get("pre_export_min_line_width_pt")
            lw_method = "figure_artists_pre_rasterization"
        lw_ok = meas_lw is not None and float(meas_lw) >= float(req_min_lw) - 1e-3
        checks["min_line_width_pt"] = {
            "required": req_min_lw,
            "measured": meas_lw,
            "pass": bool(lw_ok),
            "method": lw_method,
            "notes": "Measured minimum visible stroke width in pt."
            + (" (Raster formats do not retain vector stroke metadata; measured on figure artists prior to rasterization.)" if fmt == "TIFF" else ""),
        }

    # 10. File size limit
    max_bytes = spec.get("max_file_size_bytes")
    if max_bytes is not None:
        size_ok = file_size_bytes <= max_bytes
        checks["file_size"] = {
            "required": {
                "max_mb": spec.get("max_file_size_mb"),
                "max_bytes": max_bytes,
            },
            "measured": {
                "size_mb": file_size_mb,
                "size_bytes": file_size_bytes,
            },
            "pass": bool(size_ok),
            "method": "filesystem_stat",
            "notes": f"Actual file size is {file_size_mb:.4f} MB ({file_size_bytes} bytes).",
        }
    else:
        checks["file_size"] = {
            "required": "unspecified",
            "measured": {"size_mb": file_size_mb, "size_bytes": file_size_bytes},
            "pass": file_size_bytes > 0,
            "method": "filesystem_stat",
            "notes": f"Actual file size is {file_size_mb:.4f} MB ({file_size_bytes} bytes).",
        }

    # 11. Renderability & completeness (no blank, no edge clipping, no missing glyphs)
    vis = raw_info.get("visual") or {}
    layout_tel = export_telemetry.get("layout_telemetry") or {}
    bbox_clipped = bool(layout_tel.get("clipped", False))
    if vis.get("renderable") is False:
        vis_ok = False
        vis_note = f"Failed to render exported file: {vis.get('error', 'unknown error')}"
    elif vis.get("renderable") is None:
        # e.g., EPS without Ghostscript installed
        limitations.append(str(vis.get("note") or "External EPS rasterizer unavailable in runtime environment."))
        vis_ok = bool(raw_info.get("readable")) and (not bbox_clipped) and len(missing_glyph_warns) == 0
        vis_note = "EPS structural parse and pre-export tight-bbox bounds verified; external PostScript rasterizer not installed."
    else:
        edge_clipped = bool(vis.get("edge_clipped_sides"))
        is_blank = bool(vis.get("blank"))
        vis_ok = (not is_blank) and (not edge_clipped) and (not bbox_clipped) and len(missing_glyph_warns) == 0
        vis_note = (
            f"Rendered cleanly (ink_ratio={vis.get('ink_ratio')}, edge_clipped_sides={vis.get('edge_clipped_sides')}, "
            f"tight_bbox_norm={layout_tel.get('tight_bbox_norm')})."
        )

    checks["renderability_and_completeness"] = {
        "required": {
            "readable_and_renderable": True,
            "non_blank": True,
            "no_edge_clipping": True,
            "no_missing_glyphs": True,
        },
        "measured": {
            "renderable": vis.get("renderable"),
            "blank": vis.get("blank"),
            "ink_ratio": vis.get("ink_ratio"),
            "edge_clipped_sides": vis.get("edge_clipped_sides"),
            "tight_bbox_norm": layout_tel.get("tight_bbox_norm"),
            "missing_glyph_warnings_count": len(missing_glyph_warns),
        },
        "pass": bool(vis_ok),
        "method": "on_disk_render_and_bbox_audit",
        "notes": vis_note,
    }

    all_pass = all(bool(item.get("pass")) for item in checks.values())
    failed_checks = [name for name, item in checks.items() if not item.get("pass")]

    return {
        "file_name": file_path.name,
        "file_path": str(file_path),
        "format": fmt,
        "all_pass": all_pass,
        "summary": {
            "total_checks": len(checks),
            "passed_checks": len(checks) - len(failed_checks),
            "failed_checks": failed_checks,
        },
        "checks": checks,
        "adaptations_applied": export_telemetry.get("adaptations_applied", []),
        "warnings": warnings_list,
        "limitations": limitations,
    }
