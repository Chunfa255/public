"""Flexible requirement JSON parser and schema normalizer for scientific artwork export."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.dont_write_bytecode = True

MM_PER_INCH = 25.4
PT_PER_INCH = 72.0
MM_PER_PT = MM_PER_INCH / PT_PER_INCH


def _as_lower_str(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    text = str(value).strip()
    return text.lower() if text else None


def _parse_number_and_unit(value: Any, default_unit: Optional[str] = None) -> Tuple[Optional[float], Optional[str]]:
    if value is None or isinstance(value, bool):
        return None, default_unit
    if isinstance(value, (int, float)):
        return float(value), default_unit
    if isinstance(value, str):
        s = value.strip()
        m = re.match(r"^\s*([+-]?\d+(?:\.\d+)?)\s*([a-zA-Z%/]+)?\s*$", s)
        if m:
            num = float(m.group(1))
            unit = m.group(2).lower() if m.group(2) else default_unit
            return num, unit
    return None, default_unit


def _to_mm(value: float, unit: Optional[str]) -> float:
    u = (unit or "mm").strip().lower()
    if u in ("mm", "millimeter", "millimeters", "millimetre", "millimetres"):
        return value
    if u in ("cm", "centimeter", "centimeters", "centimetre", "centimetres"):
        return value * 10.0
    if u in ("in", "inch", "inches", '"'):
        return value * MM_PER_INCH
    if u in ("pt", "pts", "point", "points"):
        return value * MM_PER_PT
    return value


def _to_pt(value: float, unit: Optional[str]) -> float:
    u = (unit or "pt").strip().lower()
    if u in ("pt", "pts", "point", "points"):
        return value
    if u in ("mm", "millimeter", "millimeters"):
        return value / MM_PER_PT
    if u in ("cm", "centimeter", "centimeters"):
        return (value * 10.0) / MM_PER_PT
    if u in ("in", "inch", "inches"):
        return value * PT_PER_INCH
    return value


def _to_bytes(value: float, unit: Optional[str]) -> int:
    u = (unit or "mb").strip().lower()
    if u in ("b", "byte", "bytes"):
        return int(round(value))
    if u in ("kb", "kib", "k"):
        return int(round(value * 1024))
    if u in ("mb", "mib", "m"):
        return int(round(value * 1024 * 1024))
    if u in ("gb", "gib", "g"):
        return int(round(value * 1024 * 1024 * 1024))
    return int(round(value * 1024 * 1024))


def _flatten_lookup(data: Dict[str, Any], max_depth: int = 4) -> Dict[str, Any]:
    """Recursively build a case-insensitive key lookup giving shallower keys higher priority."""
    lookup: Dict[str, Any] = {}
    queue: List[Tuple[str, Dict[str, Any], int]] = [("", data, 0)]
    wrapper_roots = {"requirements", "spec", "export", "export_spec", "artwork", "figure", "target", "config", "rules", "output"}

    while queue:
        prefix, obj, depth = queue.pop(0)
        for k, v in obj.items():
            kl = str(k).strip().lower()
            full_dot = f"{prefix}.{kl}" if prefix else kl
            full_us = f"{prefix}_{kl}" if prefix else kl
            lookup.setdefault(full_dot, v)
            lookup.setdefault(full_us, v)
            lookup.setdefault(kl, v)
            if isinstance(v, dict) and depth < max_depth:
                # Unwrap common top-level envelopes directly so nested keys like dimensions.width_mm resolve
                next_prefix = "" if (depth == 0 and kl in wrapper_roots) else full_dot
                queue.append((next_prefix, v, depth + 1))
    return lookup


def _first_present(lookup: Dict[str, Any], keys: List[str]) -> Any:
    for k in keys:
        kl = k.lower()
        if kl in lookup and lookup[kl] is not None:
            return lookup[kl]
    return None


def normalize_format(fmt: Optional[str], file_name: Optional[str]) -> str:
    candidates = []
    if fmt:
        candidates.append(fmt.strip().lower().lstrip("."))
    if file_name:
        ext = Path(file_name).suffix.lower().lstrip(".")
        if ext:
            candidates.append(ext)
    for c in candidates:
        if c in ("tif", "tiff"):
            return "TIFF"
        if c == "pdf":
            return "PDF"
        if c in ("eps", "epsf", "ps"):
            return "EPS"
        if c == "png":
            return "PNG"
        if c == "svg":
            return "SVG"
    return "PDF"


def normalize_color_mode(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    if isinstance(raw, dict):
        raw = _first_present(
            {k.lower(): v for k, v in raw.items()},
            ["mode", "color_mode", "space", "color_space", "colorspace", "value", "required"],
        )
    s = _as_lower_str(raw)
    if not s:
        return None
    if s in ("rgb", "srgb", "devicergb", "color", "colour", "truecolor", "24bit"):
        return "RGB"
    if s in ("rgba", "rgb+a", "rgb_alpha"):
        return "RGBA"
    if s in ("cmyk", "devicecmyk", "process", "4-color", "four-color"):
        return "CMYK"
    if s in ("gray", "grey", "grayscale", "greyscale", "l", "devicegray", "mono", "monochrome", "black_and_white", "bw"):
        return "Grayscale"
    return s.upper()


def normalize_compression(raw: Any) -> Optional[Any]:
    """Return canonical compression string (e.g. 'lzw') or list of allowed canonical strings."""
    if raw is None:
        return None
    if isinstance(raw, list):
        vals = [normalize_compression(x) for x in raw]
        vals = [v for v in vals if v]
        return vals or None
    if isinstance(raw, dict):
        raw = _first_present(
            {k.lower(): v for k, v in raw.items()},
            ["method", "type", "algorithm", "mode", "value", "allowed", "required"],
        )
        return normalize_compression(raw)
    s = _as_lower_str(raw)
    if not s:
        return None
    mapping = {
        "lzw": "lzw",
        "tiff_lzw": "lzw",
        "deflate": "deflate",
        "zip": "deflate",
        "adobe_deflate": "deflate",
        "tiff_adobe_deflate": "deflate",
        "flate": "deflate",
        "flatedecode": "deflate",
        "packbits": "packbits",
        "tiff_packbits": "packbits",
        "none": "none",
        "uncompressed": "none",
        "raw": "none",
        "no": "none",
        "lossless": "lossless",
    }
    return mapping.get(s, s)


def _parse_dimensions(raw_spec: Dict[str, Any], lookup: Dict[str, Any]) -> Dict[str, Any]:
    """Extract target width/height in mm and inches, plus tolerance and optional bounds."""
    unit_hint = _as_lower_str(
        _first_present(
            lookup,
            [
                "dimension_unit",
                "size_unit",
                "physical_unit",
                "unit",
                "dimensions.unit",
                "physical_size.unit",
                "size.unit",
                "page_size.unit",
            ],
        )
    )

    width_mm: Optional[float] = None
    height_mm: Optional[float] = None

    # 1. Explicit unit-suffixed scalar keys
    for key, u in [
        ("width_mm", "mm"),
        ("width_cm", "cm"),
        ("width_in", "in"),
        ("width_inches", "in"),
        ("width_pt", "pt"),
        ("physical_width_mm", "mm"),
        ("physical_width_in", "in"),
    ]:
        val = _first_present(lookup, [key])
        if val is not None:
            num, parsed_u = _parse_number_and_unit(val, u)
            if num is not None:
                width_mm = _to_mm(num, parsed_u or u)
                break

    for key, u in [
        ("height_mm", "mm"),
        ("height_cm", "cm"),
        ("height_in", "in"),
        ("height_inches", "in"),
        ("height_pt", "pt"),
        ("physical_height_mm", "mm"),
        ("physical_height_in", "in"),
    ]:
        val = _first_present(lookup, [key])
        if val is not None:
            num, parsed_u = _parse_number_and_unit(val, u)
            if num is not None:
                height_mm = _to_mm(num, parsed_u or u)
                break

    # 2. Pair / dict size containers
    if width_mm is None or height_mm is None:
        container_candidates = [
            ("size_mm", "mm"),
            ("dimensions_mm", "mm"),
            ("physical_size_mm", "mm"),
            ("size_cm", "cm"),
            ("size_in", "in"),
            ("size_inches", "in"),
            ("figsize_in", "in"),
            ("figsize", "in"),
            ("dimensions", unit_hint or "mm"),
            ("physical_size", unit_hint or "mm"),
            ("page_size", unit_hint or "mm"),
            ("size", unit_hint or "mm"),
        ]
        for key, default_u in container_candidates:
            val = _first_present(lookup, [key])
            if val is None:
                continue
            if isinstance(val, (list, tuple)) and len(val) == 2:
                w_num, w_u = _parse_number_and_unit(val[0], default_u)
                h_num, h_u = _parse_number_and_unit(val[1], default_u)
                if w_num is not None and h_num is not None:
                    width_mm = width_mm if width_mm is not None else _to_mm(w_num, w_u or default_u)
                    height_mm = height_mm if height_mm is not None else _to_mm(h_num, h_u or default_u)
                    break
            elif isinstance(val, dict):
                sub = {k.lower(): v for k, v in val.items()}
                sub_u = _as_lower_str(sub.get("unit") or sub.get("units")) or default_u
                w_val = sub.get("width_mm") or sub.get("width_in") or sub.get("width_cm") or sub.get("width") or sub.get("w")
                h_val = sub.get("height_mm") or sub.get("height_in") or sub.get("height_cm") or sub.get("height") or sub.get("h")
                w_u_default = "mm" if "width_mm" in sub else ("in" if "width_in" in sub else ("cm" if "width_cm" in sub else sub_u))
                h_u_default = "mm" if "height_mm" in sub else ("in" if "height_in" in sub else ("cm" if "height_cm" in sub else sub_u))
                w_num, w_u = _parse_number_and_unit(w_val, w_u_default)
                h_num, h_u = _parse_number_and_unit(h_val, h_u_default)
                if w_num is not None and width_mm is None:
                    width_mm = _to_mm(w_num, w_u or w_u_default)
                if h_num is not None and height_mm is None:
                    height_mm = _to_mm(h_num, h_u or h_u_default)
                if width_mm is not None and height_mm is not None:
                    break
            elif isinstance(val, str):
                m = re.match(
                    r"^\s*([0-9.]+)\s*(mm|cm|in|inch|inches|pt)?\s*[xX×,]\s*([0-9.]+)\s*(mm|cm|in|inch|inches|pt)?\s*$",
                    val.strip(),
                )
                if m:
                    u2 = m.group(4) or m.group(2) or default_u
                    u1 = m.group(2) or u2
                    if width_mm is None:
                        width_mm = _to_mm(float(m.group(1)), u1)
                    if height_mm is None:
                        height_mm = _to_mm(float(m.group(3)), u2)
                    break

    # 3. Bare width / height fallback
    if width_mm is None:
        w_raw = _first_present(lookup, ["width", "target_width"])
        if w_raw is not None:
            w_num, w_u = _parse_number_and_unit(w_raw, unit_hint or "mm")
            if w_num is not None:
                width_mm = _to_mm(w_num, w_u or unit_hint or "mm")
    if height_mm is None:
        h_raw = _first_present(lookup, ["height", "target_height"])
        if h_raw is not None:
            h_num, h_u = _parse_number_and_unit(h_raw, unit_hint or "mm")
            if h_num is not None:
                height_mm = _to_mm(h_num, h_u or unit_hint or "mm")

    # Tolerance
    tol_raw = _first_present(
        lookup,
        ["size_tolerance_mm", "dimension_tolerance_mm", "tolerance_mm", "dimensions.tolerance_mm", "physical_size.tolerance_mm"],
    )
    tol_mm = 0.5
    if tol_raw is not None:
        t_num, t_u = _parse_number_and_unit(tol_raw, "mm")
        if t_num is not None:
            tol_mm = _to_mm(t_num, t_u or "mm")
    else:
        tol_pct_raw = _first_present(lookup, ["size_tolerance_pct", "tolerance_pct", "tolerance_percent"])
        if tol_pct_raw is not None and width_mm is not None and height_mm is not None:
            pct, _ = _parse_number_and_unit(tol_pct_raw, "%")
            if pct is not None:
                tol_mm = max(0.5, min(width_mm, height_mm) * (pct / 100.0))

    # Optional max/min dimension bounds
    max_width_mm = None
    max_height_mm = None
    mw_raw = _first_present(lookup, ["max_width_mm", "max_width"])
    if mw_raw is not None:
        n, u = _parse_number_and_unit(mw_raw, unit_hint or "mm")
        if n is not None:
            max_width_mm = _to_mm(n, u or "mm")
    mh_raw = _first_present(lookup, ["max_height_mm", "max_height"])
    if mh_raw is not None:
        n, u = _parse_number_and_unit(mh_raw, unit_hint or "mm")
        if n is not None:
            max_height_mm = _to_mm(n, u or "mm")

    return {
        "width_mm": round(width_mm, 4) if width_mm is not None else None,
        "height_mm": round(height_mm, 4) if height_mm is not None else None,
        "width_in": round(width_mm / MM_PER_INCH, 6) if width_mm is not None else None,
        "height_in": round(height_mm / MM_PER_INCH, 6) if height_mm is not None else None,
        "max_width_mm": round(max_width_mm, 4) if max_width_mm is not None else None,
        "max_height_mm": round(max_height_mm, 4) if max_height_mm is not None else None,
        "tolerance_mm": round(tol_mm, 4),
    }


def _parse_dpi(lookup: Dict[str, Any]) -> Dict[str, Any]:
    dpi_val = _first_present(lookup, ["dpi", "resolution_dpi", "resolution", "target_dpi", "raster_dpi", "image_dpi"])
    min_dpi_val = _first_present(lookup, ["min_dpi", "minimum_dpi", "min_resolution_dpi", "dpi.min", "resolution.min"])
    exact_dpi = False
    target_dpi: Optional[float] = None
    min_dpi: Optional[float] = None

    if isinstance(dpi_val, dict):
        sub = {k.lower(): v for k, v in dpi_val.items()}
        for k in ("target", "value", "exact", "dpi", "required"):
            if sub.get(k) is not None:
                n, _ = _parse_number_and_unit(sub[k], "dpi")
                if n is not None:
                    target_dpi = n
                    if k == "exact":
                        exact_dpi = True
                    break
        if sub.get("min") is not None:
            n, _ = _parse_number_and_unit(sub["min"], "dpi")
            if n is not None:
                min_dpi = n
        if sub.get("exact") is True:
            exact_dpi = True
    elif dpi_val is not None:
        n, _ = _parse_number_and_unit(dpi_val, "dpi")
        if n is not None:
            target_dpi = n

    if min_dpi_val is not None:
        n, _ = _parse_number_and_unit(min_dpi_val, "dpi")
        if n is not None:
            min_dpi = n

    if target_dpi is None and min_dpi is not None:
        target_dpi = min_dpi

    return {
        "target_dpi": int(round(target_dpi)) if target_dpi is not None else None,
        "min_dpi": int(round(min_dpi)) if min_dpi is not None else (int(round(target_dpi)) if target_dpi is not None else None),
        "exact_dpi": exact_dpi,
    }


def _parse_transparency(lookup: Dict[str, Any], fmt: str) -> Dict[str, Any]:
    allow_raw = _first_present(
        lookup,
        [
            "allow_transparency",
            "transparency_allowed",
            "alpha_allowed",
            "allow_alpha",
            "transparency.allowed",
            "transparency.allow",
        ],
    )
    flatten_raw = _first_present(
        lookup,
        [
            "flatten_transparency",
            "flatten_alpha",
            "no_transparency",
            "forbid_transparency",
            "disallow_transparency",
            "remove_transparency",
            "transparency.flatten",
        ],
    )
    trans_policy_raw = _first_present(lookup, ["transparency", "alpha_policy", "transparency_policy", "alpha"])
    bg_raw = _first_present(lookup, ["transparent_background", "background", "bg_color", "canvas_background"])

    allow_transparency: Optional[bool] = None
    flatten_transparency: Optional[bool] = None
    transparent_background: bool = False

    if isinstance(allow_raw, bool):
        allow_transparency = allow_raw
    if isinstance(flatten_raw, bool):
        flatten_transparency = flatten_raw
        if flatten_raw:
            allow_transparency = False

    if isinstance(trans_policy_raw, bool):
        allow_transparency = trans_policy_raw
        flatten_transparency = not trans_policy_raw
    elif isinstance(trans_policy_raw, dict):
        sub = {k.lower(): v for k, v in trans_policy_raw.items()}
        if isinstance(sub.get("allow"), bool):
            allow_transparency = sub["allow"]
        elif isinstance(sub.get("allowed"), bool):
            allow_transparency = sub["allowed"]
        if isinstance(sub.get("flatten"), bool):
            flatten_transparency = sub["flatten"]
            if sub["flatten"]:
                allow_transparency = False
        mode_s = _as_lower_str(sub.get("mode") or sub.get("policy") or sub.get("handling"))
        if mode_s in ("flatten", "flattened", "none", "forbidden", "disallow", "disallowed", "opaque", "no", "false", "remove"):
            allow_transparency = False
            flatten_transparency = True
        elif mode_s in ("allow", "allowed", "preserve", "keep", "yes", "true"):
            allow_transparency = True
            flatten_transparency = False
    elif isinstance(trans_policy_raw, str):
        s = trans_policy_raw.strip().lower()
        if s in ("flatten", "flattened", "none", "forbidden", "disallow", "disallowed", "opaque", "no", "false", "remove", "no_alpha"):
            allow_transparency = False
            flatten_transparency = True
        elif s in ("allow", "allowed", "preserve", "keep", "yes", "true"):
            allow_transparency = True
            flatten_transparency = False

    if isinstance(bg_raw, bool):
        transparent_background = bg_raw
    elif isinstance(bg_raw, str) and bg_raw.strip().lower() in ("transparent", "none"):
        transparent_background = True

    if allow_transparency is False:
        flatten_transparency = True
        transparent_background = False
    elif flatten_transparency is True:
        allow_transparency = False
        transparent_background = False

    # EPS natively cannot carry PostScript alpha safely
    if fmt == "EPS" and allow_transparency is None:
        flatten_transparency = True
        allow_transparency = False

    return {
        "allow_transparency": allow_transparency,
        "flatten_transparency": bool(flatten_transparency) if flatten_transparency is not None else False,
        "transparent_background": transparent_background,
        "explicitly_specified": any(x is not None for x in (allow_raw, flatten_raw, trans_policy_raw)),
    }


def _parse_fonts(lookup: Dict[str, Any], fmt: str) -> Dict[str, Any]:
    font_raw = _first_present(lookup, ["font", "fonts", "font_settings", "typography"])
    family_raw = _first_present(lookup, ["font_family", "preferred_font", "font_name", "fonts.family", "font.family"])
    allowed_raw = _first_present(lookup, ["allowed_fonts", "font_families", "fonts.allowed", "font.allowed"])
    embed_raw = _first_present(lookup, ["embed_fonts", "font_embedding", "fonts.embed", "font.embed", "embed_font"])
    forbid_type3_raw = _first_present(lookup, ["forbid_type3", "no_type3", "disallow_type3", "fonts.no_type3", "fonts.forbid_type3"])
    font_type_raw = _first_present(lookup, ["font_type", "pdf_fonttype", "ps_fonttype", "fonts.type", "font.type"])
    editable_text_raw = _first_present(lookup, ["editable_text", "preserve_text", "text_as_text", "keep_text_editable", "fonts.editable_text"])
    outline_raw = _first_present(lookup, ["text_as_outlines", "convert_text_to_paths", "outline_fonts", "fonts.outline"])
    min_pt_raw = _first_present(lookup, ["min_font_size_pt", "min_font_size", "minimum_font_size_pt", "fonts.min_size_pt", "font.min_size_pt"])
    max_pt_raw = _first_present(lookup, ["max_font_size_pt", "max_font_size", "maximum_font_size_pt", "fonts.max_size_pt", "font.max_size_pt"])

    if isinstance(font_raw, str) and family_raw is None:
        family_raw = font_raw
    elif isinstance(font_raw, list) and allowed_raw is None:
        allowed_raw = font_raw
    elif isinstance(font_raw, dict):
        sub = {k.lower(): v for k, v in font_raw.items()}
        if family_raw is None:
            family_raw = sub.get("family") or sub.get("name") or sub.get("preferred")
        if allowed_raw is None:
            allowed_raw = sub.get("allowed") or sub.get("families")
        if embed_raw is None and "embed" in sub:
            embed_raw = sub["embed"]
        if embed_raw is None and "embedded" in sub:
            embed_raw = sub["embedded"]
        if forbid_type3_raw is None:
            forbid_type3_raw = sub.get("forbid_type3") if "forbid_type3" in sub else sub.get("no_type3")
        if font_type_raw is None:
            font_type_raw = sub.get("type") or sub.get("font_type")
        if min_pt_raw is None:
            min_pt_raw = sub.get("min_size_pt") or sub.get("min_pt") or sub.get("min_size")
        if max_pt_raw is None:
            max_pt_raw = sub.get("max_size_pt") or sub.get("max_pt") or sub.get("max_size")

    allowed_fonts: List[str] = []
    if isinstance(allowed_raw, list):
        allowed_fonts = [str(x).strip() for x in allowed_raw if str(x).strip()]
    elif isinstance(allowed_raw, str) and allowed_raw.strip():
        allowed_fonts = [x.strip() for x in re.split(r"[,;/]", allowed_raw) if x.strip()]

    preferred_family: Optional[str] = None
    if isinstance(family_raw, str) and family_raw.strip():
        preferred_family = family_raw.strip()
    elif isinstance(family_raw, list) and family_raw:
        preferred_family = str(family_raw[0]).strip()
        if not allowed_fonts:
            allowed_fonts = [str(x).strip() for x in family_raw if str(x).strip()]
    elif allowed_fonts:
        preferred_family = allowed_fonts[0]

    embed_fonts: Optional[bool] = None
    if isinstance(embed_raw, bool):
        embed_fonts = embed_raw
    elif isinstance(embed_raw, str):
        s = embed_raw.strip().lower()
        if s in ("true", "yes", "required", "embed", "embedded", "subset", "full", "truetype", "type42"):
            embed_fonts = True
        elif s in ("false", "no", "none", "skip"):
            embed_fonts = False

    font_type_str = _as_lower_str(font_type_raw)
    forbid_type3: Optional[bool] = forbid_type3_raw if isinstance(forbid_type3_raw, bool) else None
    if font_type_str in ("truetype", "type42", "42", "ttf", "otf", "cid", "type1"):
        if forbid_type3 is None:
            forbid_type3 = True
        if embed_fonts is None:
            embed_fonts = True

    if fmt in ("PDF", "EPS"):
        if embed_fonts is None:
            embed_fonts = True
        if forbid_type3 is None:
            forbid_type3 = True

    min_font_size_pt = None
    if min_pt_raw is not None:
        n, u = _parse_number_and_unit(min_pt_raw, "pt")
        if n is not None:
            min_font_size_pt = round(_to_pt(n, u or "pt"), 3)

    max_font_size_pt = None
    if max_pt_raw is not None:
        n, u = _parse_number_and_unit(max_pt_raw, "pt")
        if n is not None:
            max_font_size_pt = round(_to_pt(n, u or "pt"), 3)

    return {
        "preferred_family": preferred_family,
        "allowed_fonts": allowed_fonts,
        "embed_fonts": embed_fonts,
        "forbid_type3": forbid_type3,
        "font_type": font_type_str,
        "editable_text": editable_text_raw if isinstance(editable_text_raw, bool) else (not bool(outline_raw) if isinstance(outline_raw, bool) else None),
        "text_as_outlines": bool(outline_raw) if isinstance(outline_raw, bool) else False,
        "min_font_size_pt": min_font_size_pt,
        "max_font_size_pt": max_font_size_pt,
        "explicitly_specified": any(
            x is not None
            for x in (font_raw, family_raw, allowed_raw, embed_raw, forbid_type3_raw, font_type_raw, editable_text_raw, min_pt_raw, max_pt_raw)
        ),
    }


def load_and_normalize_spec(spec_path: Path) -> Dict[str, Any]:
    """Read requirement JSON and return canonical normalized spec alongside raw original dict."""
    raw = json.loads(spec_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Requirement JSON must be a JSON object, got {type(raw).__name__}")

    lookup = _flatten_lookup(raw)

    file_name_raw = _first_present(
        lookup,
        ["file_name", "filename", "output_file", "output_filename", "target_file", "export_file", "output.file_name"],
    )
    fmt_raw = _first_present(lookup, ["format", "file_format", "target_format", "export_format", "output_format", "output.format"])
    fmt = normalize_format(str(fmt_raw) if fmt_raw is not None else None, str(file_name_raw) if file_name_raw is not None else None)

    if file_name_raw:
        file_name = Path(str(file_name_raw)).name
    else:
        ext_map = {"TIFF": ".tif", "PDF": ".pdf", "EPS": ".eps", "PNG": ".png", "SVG": ".svg"}
        file_name = f"figure{ext_map.get(fmt, '.pdf')}"

    dims = _parse_dimensions(raw, lookup)
    dpi_info = _parse_dpi(lookup)

    # Support pixel dimensions when width_mm/height_mm are omitted and DPI is known
    px_dpi = dpi_info["target_dpi"] or 300
    if dims["width_mm"] is None:
        wpx = _first_present(lookup, ["width_px", "pixel_width", "width_pixels", "dimensions.width_px"])
        n, _ = _parse_number_and_unit(wpx, "px")
        if n is not None and n > 0:
            w_in = n / float(px_dpi)
            dims["width_in"] = round(w_in, 6)
            dims["width_mm"] = round(w_in * MM_PER_INCH, 4)
    if dims["height_mm"] is None:
        hpx = _first_present(lookup, ["height_px", "pixel_height", "height_pixels", "dimensions.height_px"])
        n, _ = _parse_number_and_unit(hpx, "px")
        if n is not None and n > 0:
            h_in = n / float(px_dpi)
            dims["height_in"] = round(h_in, 6)
            dims["height_mm"] = round(h_in * MM_PER_INCH, 4)

    color_raw = _first_present(lookup, ["color_mode", "color_space", "colorspace", "colour_mode", "colour_space", "color.mode", "color"])
    color_mode = normalize_color_mode(color_raw)

    comp_raw = _first_present(lookup, ["compression", "tiff_compression", "compress", "image_compression"])
    compression = normalize_compression(comp_raw)

    # Line width
    lw_raw = _first_present(
        lookup,
        [
            "min_line_width_pt",
            "min_linewidth_pt",
            "minimum_line_width_pt",
            "min_line_width",
            "min_linewidth",
            "linewidth_min_pt",
            "line_width_min_pt",
            "line_width.min_pt",
            "line_width.min",
            "line_width",
        ],
    )
    min_line_width_pt: Optional[float] = None
    if isinstance(lw_raw, dict):
        sub = {k.lower(): v for k, v in lw_raw.items()}
        sub_u = _as_lower_str(sub.get("unit")) or "pt"
        val = sub.get("min_pt") or sub.get("min") or sub.get("minimum") or sub.get("min_line_width_pt")
        n, u = _parse_number_and_unit(val, sub_u)
        if n is not None:
            min_line_width_pt = round(_to_pt(n, u or sub_u), 4)
    elif lw_raw is not None:
        n, u = _parse_number_and_unit(lw_raw, "pt")
        if n is not None:
            min_line_width_pt = round(_to_pt(n, u or "pt"), 4)

    # File size limit
    max_file_size_bytes: Optional[int] = None
    max_file_size_mb: Optional[float] = None
    for key, def_u in [
        ("max_file_size_bytes", "b"),
        ("max_size_bytes", "b"),
        ("max_file_size_kb", "kb"),
        ("max_size_kb", "kb"),
        ("max_file_size_mb", "mb"),
        ("max_size_mb", "mb"),
        ("file_size_limit_mb", "mb"),
        ("max_file_size", "mb"),
        ("file_size_limit", "mb"),
        ("file_size", "mb"),
    ]:
        val = _first_present(lookup, [key])
        if val is None:
            continue
        if isinstance(val, dict):
            sub = {k.lower(): v for k, v in val.items()}
            if sub.get("max_bytes") is not None:
                n, u = _parse_number_and_unit(sub["max_bytes"], "b")
            elif sub.get("max_kb") is not None:
                n, u = _parse_number_and_unit(sub["max_kb"], "kb")
            elif sub.get("max_mb") is not None:
                n, u = _parse_number_and_unit(sub["max_mb"], "mb")
            else:
                n, u = _parse_number_and_unit(sub.get("max") or sub.get("limit"), _as_lower_str(sub.get("unit")) or "mb")
        else:
            n, u = _parse_number_and_unit(val, def_u)
        if n is not None:
            max_file_size_bytes = _to_bytes(n, u or def_u)
            max_file_size_mb = round(max_file_size_bytes / (1024.0 * 1024.0), 6)
            break

    # Vector preservation
    vec_raw = _first_present(lookup, ["preserve_vector", "keep_vector", "vector_preserved", "require_vector", "vector", "is_vector"])
    if isinstance(vec_raw, bool):
        preserve_vector: Optional[bool] = vec_raw
    elif isinstance(vec_raw, str):
        s = vec_raw.strip().lower()
        preserve_vector = s in ("true", "yes", "required", "vector", "preserve")
    else:
        preserve_vector = True if fmt in ("PDF", "EPS") else None

    transparency = _parse_transparency(lookup, fmt)
    fonts = _parse_fonts(lookup, fmt)

    return {
        "file_name": file_name,
        "format": fmt,
        "dimensions": dims,
        "dpi": dpi_info,
        "color_mode": color_mode,
        "compression": compression,
        "min_line_width_pt": min_line_width_pt,
        "max_file_size_bytes": max_file_size_bytes,
        "max_file_size_mb": max_file_size_mb,
        "preserve_vector": preserve_vector,
        "transparency": transparency,
        "fonts": fonts,
        "raw_spec": raw,
    }
