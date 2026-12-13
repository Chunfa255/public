#!/usr/bin/env python3
"""Deterministic SVG series unification, asset reuse, terminology normalization, and new-figure builder."""

from __future__ import annotations

import argparse
import copy
import csv
import json
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"

ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)


def qn(tag: str) -> str:
    return f"{{{SVG_NS}}}{tag}"


def local_tag(tag: str) -> str:
    return tag.split("}", 1)[1] if "}" in tag else tag


def parse_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return float(val)
    m = re.search(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", str(val))
    if not m:
        return default
    try:
        return float(m.group(0))
    except ValueError:
        return default


def parse_style_attr(style_str: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    if not style_str:
        return out
    for part in style_str.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            k = k.strip().lower()
            v = v.strip()
            if k:
                out[k] = v
    return out


def dump_style_attr(style_map: dict[str, str]) -> str:
    return "; ".join(f"{k}: {v}" for k, v in style_map.items() if v)


def strip_style_keys(elem: ET.Element, keys: set[str]) -> None:
    raw = elem.get("style")
    if not raw:
        return
    smap = parse_style_attr(raw)
    for k in keys:
        smap.pop(k, None)
    if smap:
        elem.set("style", dump_style_attr(smap))
    else:
        elem.attrib.pop("style", None)


def get_prop(elem: ET.Element, key: str) -> str | None:
    smap = parse_style_attr(elem.get("style"))
    if key in smap:
        return smap[key]
    v = elem.get(key)
    return v.strip() if isinstance(v, str) and v.strip() else None


def normalize_hex(val: Any) -> str | None:
    if not val or not isinstance(val, str):
        return None
    v = val.strip()
    low = v.lower()
    if low in ("none", "transparent", "inherit", "currentcolor") or low.startswith("url("):
        return None
    if re.fullmatch(r"#[0-9a-f]{3}", low):
        return "#" + "".join(c * 2 for c in low[1:]).upper()
    if re.fullmatch(r"#[0-9a-f]{6}", low):
        return low.upper()
    m = re.fullmatch(r"rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", low)
    if m:
        r, g, b = (max(0, min(255, int(m.group(i)))) for i in (1, 2, 3))
        return f"#{r:02X}{g:02X}{b:02X}"
    named = {
        "white": "#FFFFFF",
        "black": "#000000",
        "red": "#DC2626",
        "blue": "#2563EB",
        "green": "#16A34A",
        "gray": "#64748B",
        "grey": "#64748B",
        "orange": "#EA580C",
        "yellow": "#CA8A04",
        "purple": "#7C3AED",
    }
    return named.get(low, v)


def relative_luminance(hex_color: str | None) -> float:
    if not hex_color or not re.fullmatch(r"#[0-9A-Fa-f]{6}", hex_color):
        return 0.9
    r = int(hex_color[1:3], 16) / 255.0
    g = int(hex_color[3:5], 16) / 255.0
    b = int(hex_color[5:7], 16) / 255.0

    def lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def contrast_text_color(bg_hex: str | None, preferred_dark: str, preferred_light: str = "#FFFFFF") -> str:
    lum = relative_luminance(bg_hex)
    return preferred_light if lum < 0.33 else preferred_dark


def parse_translate(transform: str | None) -> tuple[float, float]:
    if not transform:
        return (0.0, 0.0)
    tx, ty = 0.0, 0.0
    for m in re.finditer(r"translate\(\s*([^,\s)]+)(?:[,\s]+([^)]+))?\s*\)", transform):
        tx += parse_float(m.group(1), 0.0)
        ty += parse_float(m.group(2), 0.0) if m.group(2) else 0.0
    return (tx, ty)


def parse_viewbox(root: ET.Element) -> tuple[float, float, float, float]:
    vb = root.get("viewBox") or root.get("viewbox")
    if vb:
        nums = [parse_float(tok) for tok in re.split(r"[\s,]+", vb.strip()) if tok]
        if len(nums) == 4 and nums[2] > 0 and nums[3] > 0:
            return (nums[0], nums[1], nums[2], nums[3])
    w = parse_float(root.get("width"), 800.0)
    h = parse_float(root.get("height"), 400.0)
    return (0.0, 0.0, w if w > 0 else 800.0, h if h > 0 else 400.0)


def normalize_style(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize arbitrary style.json schemas into a unified canonical style config."""
    raw = raw or {}
    palette_obj = raw.get("palette") or raw.get("colors") or {}
    typo_obj = raw.get("typography") or raw.get("fonts") or {}
    shape_obj = raw.get("shapes") or raw.get("geometry") or raw.get("nodes") or {}
    conn_obj = raw.get("connectors") or raw.get("arrows") or raw.get("lines") or {}

    def pick(*candidates: Any, default: Any = None) -> Any:
        for c in candidates:
            if c is not None and c != "":
                return c
        return default

    palette_list: list[str] = []
    if isinstance(palette_obj, list):
        palette_list = [normalize_hex(c) for c in palette_obj if normalize_hex(c)]  # type: ignore[misc]
        palette_dict: dict[str, Any] = {}
    elif isinstance(palette_obj, dict):
        palette_dict = palette_obj
    else:
        palette_dict = {}

    if isinstance(raw.get("series_colors"), list):
        palette_list = [normalize_hex(c) for c in raw["series_colors"] if normalize_hex(c)]  # type: ignore[misc]
    elif isinstance(palette_dict.get("series"), list):
        palette_list = [normalize_hex(c) for c in palette_dict["series"] if normalize_hex(c)]  # type: ignore[misc]

    background = normalize_hex(
        pick(
            raw.get("background"),
            raw.get("background_color"),
            raw.get("canvas_background"),
            raw.get("bg_color"),
            palette_dict.get("background"),
            palette_dict.get("bg"),
            default="#FFFFFF",
        )
    ) or "#FFFFFF"

    primary = normalize_hex(
        pick(
            raw.get("primary"),
            raw.get("primary_color"),
            raw.get("node_fill"),
            palette_dict.get("primary"),
            palette_dict.get("node_fill"),
            shape_obj.get("fill") if isinstance(shape_obj, dict) else None,
            palette_list[0] if len(palette_list) > 0 else None,
            default="#DCEBF7",
        )
    ) or "#DCEBF7"

    secondary = normalize_hex(
        pick(
            raw.get("secondary"),
            raw.get("secondary_color"),
            palette_dict.get("secondary"),
            palette_list[1] if len(palette_list) > 1 else None,
            default="#E2F0D9",
        )
    ) or "#E2F0D9"

    accent = normalize_hex(
        pick(
            raw.get("accent"),
            raw.get("accent_color"),
            raw.get("highlight"),
            palette_dict.get("accent"),
            palette_dict.get("highlight"),
            palette_list[2] if len(palette_list) > 2 else None,
            default="#FCE4D6",
        )
    ) or "#FCE4D6"

    neutral = normalize_hex(
        pick(
            raw.get("neutral"),
            raw.get("neutral_color"),
            raw.get("surface"),
            palette_dict.get("neutral"),
            palette_dict.get("surface"),
            palette_list[3] if len(palette_list) > 3 else None,
            default="#F1F5F9",
        )
    ) or "#F1F5F9"

    node_stroke = normalize_hex(
        pick(
            raw.get("stroke"),
            raw.get("stroke_color"),
            raw.get("node_stroke"),
            raw.get("border_color"),
            palette_dict.get("stroke"),
            palette_dict.get("border"),
            shape_obj.get("stroke") if isinstance(shape_obj, dict) else None,
            default="#1F4E79",
        )
    ) or "#1F4E79"

    connector_color = normalize_hex(
        pick(
            raw.get("connector_color"),
            raw.get("arrow_color"),
            raw.get("line_color"),
            palette_dict.get("connector"),
            palette_dict.get("arrow"),
            conn_obj.get("stroke") if isinstance(conn_obj, dict) else None,
            conn_obj.get("color") if isinstance(conn_obj, dict) else None,
            default=node_stroke,
        )
    ) or node_stroke

    text_color = normalize_hex(
        pick(
            raw.get("text_color"),
            raw.get("font_color"),
            raw.get("label_color"),
            palette_dict.get("text"),
            typo_obj.get("color") if isinstance(typo_obj, dict) else None,
            default="#1E293B",
        )
    ) or "#1E293B"

    icon_color = normalize_hex(
        pick(
            raw.get("icon_color"),
            raw.get("asset_color"),
            palette_dict.get("icon"),
            default=node_stroke,
        )
    ) or node_stroke

    font_family = str(
        pick(
            raw.get("font_family"),
            raw.get("font"),
            typo_obj.get("font_family") if isinstance(typo_obj, dict) else None,
            typo_obj.get("family") if isinstance(typo_obj, dict) else None,
            default="Arial, Helvetica, sans-serif",
        )
    )

    title_font_size = parse_float(
        pick(
            raw.get("title_font_size"),
            raw.get("font_size_title"),
            typo_obj.get("title_size") if isinstance(typo_obj, dict) else None,
            typo_obj.get("title_font_size") if isinstance(typo_obj, dict) else None,
            default=16.0,
        ),
        16.0,
    )
    label_font_size = parse_float(
        pick(
            raw.get("label_font_size"),
            raw.get("font_size"),
            raw.get("body_font_size"),
            typo_obj.get("label_size") if isinstance(typo_obj, dict) else None,
            typo_obj.get("body_size") if isinstance(typo_obj, dict) else None,
            typo_obj.get("font_size") if isinstance(typo_obj, dict) else None,
            default=13.0,
        ),
        13.0,
    )
    caption_font_size = parse_float(
        pick(
            raw.get("caption_font_size"),
            raw.get("sublabel_font_size"),
            raw.get("small_font_size"),
            typo_obj.get("caption_size") if isinstance(typo_obj, dict) else None,
            typo_obj.get("small_size") if isinstance(typo_obj, dict) else None,
            default=max(10.0, round(label_font_size - 2.0, 1)),
        ),
        11.0,
    )

    stroke_width = parse_float(
        pick(
            raw.get("stroke_width"),
            raw.get("node_stroke_width"),
            raw.get("line_width"),
            shape_obj.get("stroke_width") if isinstance(shape_obj, dict) else None,
            default=2.0,
        ),
        2.0,
    )
    connector_stroke_width = parse_float(
        pick(
            raw.get("connector_stroke_width"),
            raw.get("arrow_stroke_width"),
            conn_obj.get("stroke_width") if isinstance(conn_obj, dict) else None,
            default=stroke_width,
        ),
        stroke_width,
    )
    corner_radius = parse_float(
        pick(
            raw.get("corner_radius"),
            raw.get("border_radius"),
            raw.get("rx"),
            raw.get("node_rx"),
            shape_obj.get("corner_radius") if isinstance(shape_obj, dict) else None,
            shape_obj.get("rx") if isinstance(shape_obj, dict) else None,
            default=8.0,
        ),
        8.0,
    )

    # Preserve semantic stage/role color overrides if specified
    stage_colors_raw = (
        raw.get("stage_colors")
        or raw.get("role_colors")
        or raw.get("semantic_colors")
        or palette_dict.get("stages")
        or {}
    )
    stage_colors: dict[str, str] = {}
    if isinstance(stage_colors_raw, dict):
        for k, v in stage_colors_raw.items():
            hx = normalize_hex(v)
            if hx:
                stage_colors[str(k).strip().lower()] = hx

    fill_cycle = []
    for c in [primary, secondary, accent, neutral] + palette_list:
        if c and c not in fill_cycle:
            fill_cycle.append(c)

    return {
        "schema_version": "sci-series-style/v1",
        "palette": {
            "background": background,
            "primary": primary,
            "secondary": secondary,
            "accent": accent,
            "neutral": neutral,
            "node_stroke": node_stroke,
            "connector": connector_color,
            "text": text_color,
            "text_on_dark": "#FFFFFF",
            "icon": icon_color,
            "fill_cycle": fill_cycle,
            "stage_colors": stage_colors,
        },
        "typography": {
            "font_family": font_family,
            "title_font_size": title_font_size,
            "label_font_size": label_font_size,
            "caption_font_size": caption_font_size,
            "title_font_weight": str(pick(raw.get("title_font_weight"), typo_obj.get("title_weight") if isinstance(typo_obj, dict) else None, default="bold")),
            "label_font_weight": str(pick(raw.get("label_font_weight"), typo_obj.get("label_weight") if isinstance(typo_obj, dict) else None, default="normal")),
        },
        "geometry": {
            "stroke_width": stroke_width,
            "connector_stroke_width": connector_stroke_width,
            "corner_radius": corner_radius,
            "arrow_marker_id": "unified-arrow",
        },
        "raw_source_style": raw,
    }


def slugify_id(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", text.strip().lower()).strip("_")
    return s or "item"


def normalize_assets_map(raw: Any, base_dir: Path | None) -> dict[str, Any]:
    """Normalize diverse assets_map.json structures into canonical asset definitions + match rules."""
    assets: dict[str, dict[str, Any]] = {}

    def resolve_file(fname: str) -> Path | None:
        p = Path(fname)
        if p.is_file():
            return p.resolve()
        if base_dir:
            cand = base_dir / fname
            if cand.is_file():
                return cand.resolve()
            cand2 = base_dir / p.name
            if cand2.is_file():
                return cand2.resolve()
            for found in base_dir.rglob(p.name):
                if found.is_file():
                    return found.resolve()
        return None

    def register(stage_key: str, file_ref: str, keywords: list[str] | None = None, asset_id: str | None = None) -> None:
        resolved = resolve_file(file_ref)
        aid = slugify_id(asset_id or Path(file_ref).stem or stage_key)
        kw_set: list[str] = []
        for candidate in [stage_key, aid, Path(file_ref).stem, Path(file_ref).stem.replace("_", " ")] + (keywords or []):
            c = str(candidate).strip().lower()
            if c and c not in kw_set:
                kw_set.append(c)
            for tok in re.split(r"[\s_\-/]+", c):
                if len(tok) >= 3 and tok not in kw_set:
                    kw_set.append(tok)

        if aid in assets:
            if stage_key and stage_key not in assets[aid]["stages"]:
                assets[aid]["stages"].append(stage_key)
            for kw in kw_set:
                if kw not in assets[aid]["match_keywords"]:
                    assets[aid]["match_keywords"].append(kw)
            return

        assets[aid] = {
            "asset_id": aid,
            "symbol_id": f"asset-{aid}",
            "file": file_ref,
            "resolved_path": str(resolved) if resolved else None,
            "stages": [stage_key] if stage_key else [],
            "match_keywords": kw_set,
        }

    def ingest(obj: Any) -> None:
        if isinstance(obj, list):
            for item in obj:
                if isinstance(item, dict):
                    stage = str(item.get("stage") or item.get("role") or item.get("target") or item.get("id") or "")
                    fref = str(item.get("file") or item.get("asset") or item.get("svg") or item.get("path") or "")
                    kws = item.get("keywords") or item.get("match_keywords") or item.get("labels") or item.get("targets") or []
                    if isinstance(kws, str):
                        kws = [kws]
                    if fref:
                        register(stage, fref, [str(x) for x in kws], item.get("id") or item.get("asset_id"))
        elif isinstance(obj, dict):
            # Nested container keys
            for container_key in ("assets", "mapping", "mappings", "bindings", "stage_assets", "objects"):
                if container_key in obj and isinstance(obj[container_key], (dict, list)):
                    ingest(obj[container_key])
                    if len(obj) == 1 or container_key in ("assets", "mapping", "bindings", "stage_assets"):
                        continue
            for k, v in obj.items():
                if k in ("assets", "mapping", "mappings", "bindings", "stage_assets", "objects", "schema_version", "notes", "description"):
                    continue
                if isinstance(v, str) and v.lower().endswith(".svg"):
                    register(k, v)
                elif isinstance(v, dict):
                    fref = str(v.get("file") or v.get("asset") or v.get("svg") or v.get("path") or "")
                    kws = v.get("keywords") or v.get("match_keywords") or v.get("stages") or v.get("targets") or v.get("labels") or []
                    if isinstance(kws, str):
                        kws = [kws]
                    if fref:
                        register(k, fref, [str(x) for x in kws], v.get("asset_id") or v.get("id") or k)

    if raw:
        ingest(raw)

    return {
        "schema_version": "sci-series-assets/v1",
        "assets": assets,
        "stage_bindings": {},
        "raw_source_assets_map": raw or {},
    }


def load_terms(terms_path: Path | None) -> tuple[list[tuple[str, str]], list[str]]:
    """Load replacement pairs (source -> canonical) and protected canonical terms from terms.csv or JSON."""
    if not terms_path or not terms_path.is_file():
        return ([], [])

    pairs: list[tuple[str, str]] = []
    protected: list[str] = []

    if terms_path.suffix.lower() == ".json":
        data = json.loads(terms_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(v, str) and k.strip() and v.strip():
                    pairs.append((k.strip(), v.strip()))
                    protected.append(v.strip())
        elif isinstance(data, list):
            for item in data:
                if isinstance(item, dict):
                    src = item.get("source") or item.get("raw") or item.get("variant") or item.get("old") or item.get("alias")
                    dst = item.get("canonical") or item.get("target") or item.get("standard") or item.get("new") or item.get("preferred")
                    if src and dst:
                        pairs.append((str(src).strip(), str(dst).strip()))
                        protected.append(str(dst).strip())
        return (sorted(pairs, key=lambda x: len(x[0]), reverse=True), sorted(set(protected)))

    with terms_path.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.reader(fh))
    if not rows:
        return ([], [])

    header = [c.strip().lower() for c in rows[0]]
    src_aliases = {"source", "raw", "variant", "old", "alias", "from", "before", "wrong", "nonstandard", "original", "term", "input"}
    dst_aliases = {"canonical", "target", "standard", "new", "preferred", "to", "after", "right", "replacement", "unified", "output", "normalized"}

    src_idx: int | None = None
    dst_idx: int | None = None
    has_header = False

    for i, col in enumerate(header):
        if col in src_aliases and src_idx is None:
            src_idx = i
            has_header = True
        elif col in dst_aliases and dst_idx is None:
            dst_idx = i
            has_header = True

    start_row = 1 if has_header else 0
    if src_idx is None and dst_idx is None:
        if len(rows[0]) >= 2:
            # Check if first row looks like a generic header
            if any(w in " ".join(header) for w in ("term", "name", "label", "word", "src", "dst", "std")):
                start_row = 1
            src_idx, dst_idx = 0, 1
        else:
            # Single-column protected terms list
            for r in rows[start_row:]:
                if r and r[0].strip():
                    protected.append(r[0].strip())
            return ([], sorted(set(protected)))

    for r in rows[start_row:]:
        if src_idx is not None and dst_idx is not None and len(r) > max(src_idx, dst_idx):
            s = r[src_idx].strip()
            d = r[dst_idx].strip()
            if s and d:
                if s != d:
                    pairs.append((s, d))
                protected.append(d)

    # Sort longest source first to avoid partial shadowing
    pairs.sort(key=lambda x: len(x[0]), reverse=True)
    return (pairs, sorted(set(protected)))


def apply_term_replacements(text: str, pairs: list[tuple[str, str]]) -> tuple[str, list[dict[str, str]]]:
    if not text or not pairs:
        return (text, [])
    updated = text
    applied: list[dict[str, str]] = []
    for src, dst in pairs:
        if not src or src == dst:
            continue
        # Use word boundaries for pure ASCII alphanumeric terms; exact match for CJK/symbols
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9\s\-/]*[A-Za-z0-9]", src) or re.fullmatch(r"[A-Za-z0-9]+", src):
            pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(src)}(?![A-Za-z0-9])", flags=re.IGNORECASE)
        else:
            pattern = re.compile(re.escape(src))
        new_text, count = pattern.subn(dst, updated)
        if count > 0 and new_text != updated:
            updated = new_text
            applied.append({"from": src, "to": dst, "count": str(count)})
    return (updated, applied)


def build_asset_symbol(asset_info: dict[str, Any], style: dict[str, Any]) -> ET.Element | None:
    resolved = asset_info.get("resolved_path")
    if not resolved or not Path(resolved).is_file():
        return None
    try:
        atree = ET.parse(resolved)
        aroot = atree.getroot()
    except Exception:
        return None

    vx, vy, vw, vh = parse_viewbox(aroot)
    sym = ET.Element(qn("symbol"))
    sym.set("id", asset_info["symbol_id"])
    sym.set("viewBox", f"{vx:g} {vy:g} {vw:g} {vh:g}")

    icon_stroke = style["palette"]["icon"]
    icon_fill = style["palette"]["primary"]

    def recolor_asset_elem(el: ET.Element) -> None:
        tag = local_tag(el.tag)
        if tag in ("path", "rect", "circle", "ellipse", "polygon", "polyline", "line"):
            orig_fill = get_prop(el, "fill")
            orig_stroke = get_prop(el, "stroke")
            strip_style_keys(el, {"fill", "stroke", "stroke-width"})
            if orig_fill and orig_fill.lower() != "none":
                # Keep light fills harmonious, dark fills mapped to unified icon color
                hx = normalize_hex(orig_fill)
                if hx and relative_luminance(hx) > 0.65:
                    el.set("fill", icon_fill)
                else:
                    el.set("fill", icon_stroke)
            elif orig_fill and orig_fill.lower() == "none":
                el.set("fill", "none")

            if orig_stroke and orig_stroke.lower() != "none":
                el.set("stroke", icon_stroke)
                sw = parse_float(get_prop(el, "stroke-width"), 2.0)
                el.set("stroke-width", f"{max(1.2, min(sw, 3.0)):g}")
            elif not orig_fill:
                el.set("stroke", icon_stroke)
                el.set("fill", "none")

        for ch in el:
            recolor_asset_elem(ch)

    for child in list(aroot):
        ctag = local_tag(child.tag)
        if ctag in ("defs", "title", "desc", "metadata"):
            continue
        cloned = copy.deepcopy(child)
        recolor_asset_elem(cloned)
        sym.append(cloned)

    return sym


def ensure_defs(root: ET.Element, style: dict[str, Any], symbols: list[ET.Element]) -> ET.Element:
    defs = None
    for ch in root:
        if local_tag(ch.tag) == "defs":
            defs = ch
            break
    if defs is None:
        defs = ET.Element(qn("defs"))
        root.insert(0, defs)

    # Remove old unified-arrow or duplicate asset symbols
    sym_ids = {s.get("id") for s in symbols if s.get("id")}
    arrow_id = style["geometry"]["arrow_marker_id"]
    for ch in list(defs):
        cid = ch.get("id")
        if cid == arrow_id or cid in sym_ids:
            defs.remove(ch)

    # Standardized arrow marker
    marker = ET.Element(qn("marker"))
    marker.set("id", arrow_id)
    marker.set("viewBox", "0 0 10 10")
    marker.set("refX", "9")
    marker.set("refY", "5")
    marker.set("markerWidth", "7")
    marker.set("markerHeight", "7")
    marker.set("orient", "auto-start-reverse")
    arrow_path = ET.SubElement(marker, qn("path"))
    arrow_path.set("d", "M 0 1 L 10 5 L 0 9 z")
    arrow_path.set("fill", style["palette"]["connector"])
    defs.append(marker)

    for sym in symbols:
        defs.append(copy.deepcopy(sym))

    return defs


def match_asset_for_node(node_id: str, node_labels: list[str], assets_cfg: dict[str, Any]) -> dict[str, Any] | None:
    assets = assets_cfg.get("assets") or {}
    if not assets:
        return None
    haystack = " ".join([node_id] + node_labels).lower()
    haystack_tokens = set(re.split(r"[^a-z0-9\u4e00-\u9fff]+", haystack))

    best_score = 0
    best_asset = None
    for aid, info in assets.items():
        score = 0
        for st in info.get("stages") or []:
            st_low = st.strip().lower()
            if not st_low:
                continue
            if st_low == node_id.lower() or any(st_low == lb.strip().lower() for lb in node_labels):
                score = max(score, 100)
            elif st_low in haystack:
                score = max(score, 70)
        for kw in info.get("match_keywords") or []:
            kw_low = kw.strip().lower()
            if not kw_low or len(kw_low) < 3:
                continue
            if kw_low in haystack_tokens:
                score = max(score, 60)
            elif kw_low in haystack:
                score = max(score, 45)
        if score > best_score:
            best_score = score
            best_asset = info

    return best_asset if best_score >= 45 else None


def estimate_text_width(text: str, font_size: float) -> float:
    total = 0.0
    for ch in text:
        total += 0.95 if ord(ch) > 127 else 0.56
    return total * font_size


def collect_series_color_map(svg_paths: list[Path], style: dict[str, Any]) -> dict[str, str]:
    """Build a deterministic cross-series map from original distinct node fills to unified palette fills."""
    fill_counts: dict[str, int] = {}
    for p in svg_paths:
        try:
            root = ET.parse(p).getroot()
        except Exception:
            continue
        _, _, vw, vh = parse_viewbox(root)
        canvas_area = max(vw * vh, 1.0)
        for el in root.iter():
            tag = local_tag(el.tag)
            if tag in ("rect", "circle", "ellipse"):
                if tag == "rect":
                    w = parse_float(el.get("width"), 0.0)
                    h = parse_float(el.get("height"), 0.0)
                    if w * h / canvas_area >= 0.80 or w < 14 or h < 14:
                        continue
                fill = normalize_hex(get_prop(el, "fill"))
                if fill:
                    fill_counts[fill] = fill_counts.get(fill, 0) + 1

    cycle = style["palette"]["fill_cycle"]
    sorted_fills = [c for c, _ in sorted(fill_counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    cmap: dict[str, str] = {}
    for idx, orig in enumerate(sorted_fills):
        cmap[orig] = cycle[idx % len(cycle)]
    return cmap


def unify_single_svg(
    svg_path: Path,
    out_path: Path,
    style: dict[str, Any],
    series_color_map: dict[str, str],
    assets_cfg: dict[str, Any],
    term_pairs: list[tuple[str, str]],
) -> dict[str, Any]:
    tree = ET.parse(svg_path)
    root = tree.getroot()
    vx, vy, vw, vh = parse_viewbox(root)
    canvas_area = max(vw * vh, 1.0)

    # Ensure explicit viewBox, width, height, and root font-family
    root.set("viewBox", f"{vx:g} {vy:g} {vw:g} {vh:g}")
    if not root.get("width"):
        root.set("width", f"{vw:g}")
    if not root.get("height"):
        root.set("height", f"{vh:g}")
    root.set("font-family", style["typography"]["font_family"])

    # Build reusable symbols for all resolved assets
    symbols: list[ET.Element] = []
    for info in (assets_cfg.get("assets") or {}).values():
        sym = build_asset_symbol(info, style)
        if sym is not None:
            symbols.append(sym)
    ensure_defs(root, style, symbols)

    # Track parent map and absolute translation offsets
    parent_map: dict[ET.Element, ET.Element] = {child: parent for parent in root.iter() for child in parent}

    def get_abs_offset(el: ET.Element) -> tuple[float, float]:
        ox, oy = 0.0, 0.0
        cur: ET.Element | None = el
        while cur is not None:
            tx, ty = parse_translate(cur.get("transform"))
            ox += tx
            oy += ty
            cur = parent_map.get(cur)
        return (ox, oy)

    def inside_defs(el: ET.Element) -> bool:
        cur: ET.Element | None = el
        while cur is not None:
            if local_tag(cur.tag) in ("defs", "symbol", "marker", "clipPath", "mask"):
                return True
            cur = parent_map.get(cur)
        return False

    # Pass 1: Identify background rect, logical nodes, connectors, texts
    bg_found = False
    nodes: list[dict[str, Any]] = []
    text_elems: list[dict[str, Any]] = []
    connectors: list[ET.Element] = []

    for el in root.iter():
        if inside_defs(el):
            continue
        tag = local_tag(el.tag)
        ox, oy = get_abs_offset(el)

        if tag == "rect":
            x = parse_float(el.get("x"), 0.0)
            y = parse_float(el.get("y"), 0.0)
            w = parse_float(el.get("width"), 0.0)
            h = parse_float(el.get("height"), 0.0)
            eid = (el.get("id") or "").lower()
            is_bg = ((w * h) / canvas_area >= 0.80) or ("bg" in eid and (w * h) / canvas_area >= 0.5) or ("background" in eid)
            if is_bg:
                bg_found = True
                strip_style_keys(el, {"fill", "stroke"})
                el.set("fill", style["palette"]["background"])
                el.set("stroke", "none")
                continue
            if w >= 14 and h >= 14:
                nodes.append(
                    {
                        "elem": el,
                        "tag": tag,
                        "id": el.get("id") or f"node_{len(nodes) + 1}",
                        "local_box": (x, y, w, h),
                        "abs_box": (x + ox, y + oy, w, h),
                        "offset": (ox, oy),
                        "orig_fill": normalize_hex(get_prop(el, "fill")),
                        "texts": [],
                    }
                )
        elif tag in ("circle", "ellipse"):
            cx = parse_float(el.get("cx"), 0.0)
            cy = parse_float(el.get("cy"), 0.0)
            rx = parse_float(el.get("r") if tag == "circle" else el.get("rx"), 0.0)
            ry = parse_float(el.get("r") if tag == "circle" else el.get("ry"), 0.0)
            if rx >= 7 and ry >= 7:
                nodes.append(
                    {
                        "elem": el,
                        "tag": tag,
                        "id": el.get("id") or f"node_{len(nodes) + 1}",
                        "local_box": (cx - rx, cy - ry, 2 * rx, 2 * ry),
                        "abs_box": (cx - rx + ox, cy - ry + oy, 2 * rx, 2 * ry),
                        "offset": (ox, oy),
                        "orig_fill": normalize_hex(get_prop(el, "fill")),
                        "texts": [],
                    }
                )
        elif tag in ("line", "polyline", "path"):
            # Skip tiny marker/icon paths already belonging to a unified-asset group
            parent = parent_map.get(el)
            if parent is not None and (parent.get("class") == "unified-asset" or parent.get("data-asset-id")):
                continue
            connectors.append(el)
        elif tag == "text":
            tx = parse_float(el.get("x"), 0.0)
            ty = parse_float(el.get("y"), 0.0)
            orig_fs = parse_float(get_prop(el, "font-size"), style["typography"]["label_font_size"])
            text_elems.append(
                {
                    "elem": el,
                    "abs_x": tx + ox,
                    "abs_y": ty + oy,
                    "local_x": tx,
                    "local_y": ty,
                    "orig_font_size": orig_fs,
                    "node": None,
                }
            )

    if not bg_found:
        bg_rect = ET.Element(qn("rect"))
        bg_rect.set("id", "unified-background")
        bg_rect.set("x", f"{vx:g}")
        bg_rect.set("y", f"{vy:g}")
        bg_rect.set("width", f"{vw:g}")
        bg_rect.set("height", f"{vh:g}")
        bg_rect.set("fill", style["palette"]["background"])
        bg_rect.set("stroke", "none")
        # Insert right after <defs>
        insert_idx = 1 if len(root) > 0 and local_tag(root[0].tag) == "defs" else 0
        root.insert(insert_idx, bg_rect)

    # Pass 2: Normalize terms on all text elements & associate texts to enclosing nodes
    term_replacements_log: list[dict[str, str]] = []
    for tinfo in text_elems:
        tel = tinfo["elem"]
        # Normalize text and tspan children in place
        for sub in tel.iter():
            if sub.text:
                nt, applied = apply_term_replacements(sub.text, term_pairs)
                if applied:
                    sub.text = nt
                    term_replacements_log.extend(applied)
            if sub is not tel and sub.tail:
                nt, applied = apply_term_replacements(sub.tail, term_pairs)
                if applied:
                    sub.tail = nt
                    term_replacements_log.extend(applied)

        full_txt = " ".join(s.strip() for s in tel.itertext() if s and s.strip())
        tinfo["text"] = full_txt

        ax, ay = tinfo["abs_x"], tinfo["abs_y"]
        for n in nodes:
            nx, ny, nw, nh = n["abs_box"]
            if (nx - 6) <= ax <= (nx + nw + 6) and (ny - 6) <= ay <= (ny + nh + 12):
                n["texts"].append(tinfo)
                tinfo["node"] = n
                break

    # Pass 3: Apply unified style to logical nodes + bind assets cleanly
    stage_colors = style["palette"]["stage_colors"]
    fill_cycle = style["palette"]["fill_cycle"]
    node_stroke = style["palette"]["node_stroke"]
    sw = style["geometry"]["stroke_width"]
    rx_val = style["geometry"]["corner_radius"]
    bindings: list[dict[str, Any]] = []

    # Remove any previous unified-asset overlays before re-binding
    for el in list(root.iter()):
        for ch in list(el):
            if ch.get("class") == "unified-asset":
                el.remove(ch)

    # Deterministic semantic color slot per registered asset (for cross-figure stage consistency)
    asset_color_map: dict[str, str] = {}
    for a_idx, aid in enumerate(sorted((assets_cfg.get("assets") or {}).keys())):
        asset_color_map[aid] = fill_cycle[a_idx % len(fill_cycle)]

    for idx, n in enumerate(nodes):
        el = n["elem"]
        labels = [t["text"] for t in n["texts"] if t.get("text")]
        hay = " ".join([n["id"]] + labels).lower()

        # Match asset first so same-asset stages share a consistent semantic color across figures
        matched_asset = match_asset_for_node(n["id"], labels, assets_cfg)

        chosen_fill = None
        for sk, scol in stage_colors.items():
            if sk in hay:
                chosen_fill = scol
                break
        if not chosen_fill and matched_asset and matched_asset["asset_id"] in asset_color_map:
            chosen_fill = asset_color_map[matched_asset["asset_id"]]
        if not chosen_fill:
            if n["orig_fill"] and n["orig_fill"] in series_color_map:
                chosen_fill = series_color_map[n["orig_fill"]]
            else:
                chosen_fill = fill_cycle[idx % len(fill_cycle)]

        strip_style_keys(el, {"fill", "stroke", "stroke-width", "rx", "ry"})
        el.set("fill", chosen_fill)
        el.set("stroke", node_stroke)
        el.set("stroke-width", f"{sw:g}")
        if n["tag"] == "rect":
            el.set("rx", f"{rx_val:g}")
            el.set("ry", f"{rx_val:g}")
        n["unified_fill"] = chosen_fill
        n["has_left_icon"] = False
        n["icon_reserve_w"] = 0.0

        # Asset binding
        if matched_asset and matched_asset.get("resolved_path"):
            lx, ly, lw, lh = n["local_box"]
            icon_size = max(18.0, min(lh * 0.44, lw * 0.24, 34.0))

            # Prefer left placement for wide boxes, top-center for tall boxes
            if lw >= 115 and lh < 88:
                ix = lx + 10.0
                iy = ly + (lh - icon_size) / 2.0
                placement = "left"
                icon_right = ix + icon_size + 8.0
                avail_cx = (icon_right + (lx + lw - 8.0)) / 2.0
                n["has_left_icon"] = True
                n["icon_reserve_w"] = icon_size + 20.0
                # Align ALL centered/start text lines in this node consistently to the right text column
                for tinfo in n["texts"]:
                    tel = tinfo["elem"]
                    anchor = (get_prop(tel, "text-anchor") or "start").lower()
                    if anchor == "middle":
                        tel.set("x", f"{avail_cx:g}")
                    elif anchor == "start" and tinfo["local_x"] < icon_right:
                        tel.set("x", f"{icon_right:g}")
            else:
                ix = lx + (lw - icon_size) / 2.0
                iy = ly + 7.0
                placement = "top-center"
                icon_bottom = iy + icon_size + 4.0
                for tinfo in n["texts"]:
                    tel = tinfo["elem"]
                    ty = tinfo["local_y"]
                    fs = style["typography"]["label_font_size"]
                    if ty - fs * 0.8 < icon_bottom:
                        new_y = min(ly + lh - 8.0, icon_bottom + fs * 0.95)
                        tel.set("y", f"{new_y:g}")

            use_group = ET.Element(qn("g"))
            use_group.set("class", "unified-asset")
            use_group.set("data-asset-id", matched_asset["asset_id"])
            use_group.set("data-node-id", n["id"])
            use_el = ET.SubElement(use_group, qn("use"))
            sym_ref = f"#{matched_asset['symbol_id']}"
            use_el.set("href", sym_ref)
            use_el.set(f"{{{XLINK_NS}}}href", sym_ref)
            use_el.set("x", f"{ix:g}")
            use_el.set("y", f"{iy:g}")
            use_el.set("width", f"{icon_size:g}")
            use_el.set("height", f"{icon_size:g}")

            # Insert right after the node shape in the same parent so transforms match
            parent = parent_map.get(el, root)
            children = list(parent)
            try:
                pos = children.index(el) + 1
            except ValueError:
                pos = len(children)
            parent.insert(pos, use_group)

            bindings.append(
                {
                    "node_id": n["id"],
                    "node_labels": labels,
                    "asset_id": matched_asset["asset_id"],
                    "symbol_id": matched_asset["symbol_id"],
                    "file": matched_asset["file"],
                    "placement": placement,
                    "bbox": [round(ix, 2), round(iy, 2), round(icon_size, 2), round(icon_size, 2)],
                }
            )

    # Pass 4: Unify connectors & arrows
    conn_color = style["palette"]["connector"]
    conn_sw = style["geometry"]["connector_stroke_width"]
    arrow_ref = f"url(#{style['geometry']['arrow_marker_id']})"
    for cel in connectors:
        orig_marker = cel.get("marker-end") or parse_style_attr(cel.get("style")).get("marker-end")
        orig_fill = get_prop(cel, "fill")
        strip_style_keys(cel, {"stroke", "stroke-width", "marker-end", "fill"})
        # Distinguish filled arrowhead polygons/paths vs line connectors
        if local_tag(cel.tag) == "path" and orig_fill and orig_fill.lower() != "none" and not get_prop(cel, "stroke"):
            cel.set("fill", conn_color)
        else:
            cel.set("fill", "none")
            cel.set("stroke", conn_color)
            cel.set("stroke-width", f"{conn_sw:g}")
            if orig_marker:
                cel.set("marker-end", arrow_ref)

    # Pass 5: Unify typography (preserving hierarchy + WCAG contrast + fitting inside nodes)
    ff = style["typography"]["font_family"]
    title_fs = style["typography"]["title_font_size"]
    label_fs = style["typography"]["label_font_size"]
    caption_fs = style["typography"]["caption_font_size"]
    pref_text = style["palette"]["text"]
    pref_light = style["palette"]["text_on_dark"]

    # Determine max original font size to recognize figure titles cleanly
    outside_sizes = [t["orig_font_size"] for t in text_elems if t["node"] is None]
    max_outside_fs = max(outside_sizes) if outside_sizes else 0.0

    for tinfo in text_elems:
        tel = tinfo["elem"]
        strip_style_keys(tel, {"font-family", "font-size", "fill", "font-weight"})
        tel.set("font-family", ff)

        if tinfo["node"] is None:
            # Title vs edge/caption label
            is_title = (tinfo["abs_y"] <= vy + vh * 0.20) or (tinfo["orig_font_size"] >= max(label_fs + 1.5, max_outside_fs - 0.5) and max_outside_fs > 0)
            fs = title_fs if is_title else caption_fs
            tel.set("font-size", f"{fs:g}")
            if is_title:
                tel.set("font-weight", style["typography"]["title_font_weight"])
            tel.set("fill", contrast_text_color(style["palette"]["background"], pref_text, pref_light))
        else:
            n = tinfo["node"]
            # Multi-line inside node: primary line uses label_fs, secondary smaller line uses caption_fs
            node_texts = n["texts"]
            is_sub = len(node_texts) > 1 and tinfo is not node_texts[0] and tinfo["orig_font_size"] < node_texts[0]["orig_font_size"]
            fs = caption_fs if is_sub else label_fs

            # Soft shrink-to-fit ONLY if label clearly overflows enclosing node width (accounting for left icon)
            avail_w = max(n["local_box"][2] - 16.0 - n.get("icon_reserve_w", 0.0), 24.0)
            est_w = estimate_text_width(tinfo["text"], fs)
            if est_w > avail_w and est_w > 0:
                fs = max(9.5, round(fs * (avail_w / est_w), 1))

            tel.set("font-size", f"{fs:g}")
            tel.set("font-weight", style["typography"]["label_font_weight"])
            tel.set("fill", contrast_text_color(n["unified_fill"], pref_text, pref_light))

        for tspan in tel.findall(f".//{qn('tspan')}"):
            strip_style_keys(tspan, {"font-family", "fill"})
            tspan.set("font-family", ff)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    if hasattr(ET, "indent"):
        ET.indent(tree, space="  ")
    tree.write(out_path, encoding="utf-8", xml_declaration=True)

    return {
        "input": str(svg_path),
        "output": str(out_path),
        "node_count": len(nodes),
        "connector_count": len(connectors),
        "asset_bindings": bindings,
        "term_replacements": term_replacements_log,
        "font_family": ff,
        "palette_applied": sorted({n["unified_fill"] for n in nodes}),
    }


def build_new_figure(
    spec: dict[str, Any],
    style: dict[str, Any],
    assets_cfg: dict[str, Any],
    term_pairs: list[tuple[str, str]],
    out_path: Path,
) -> dict[str, Any]:
    """Generate a brand-new or replacement editable SVG reusing confirmed style & asset rules."""
    orientation = str(spec.get("orientation") or "horizontal").lower()
    nodes_spec = spec.get("nodes") or []
    edges_spec = spec.get("edges") or []
    title_raw = str(spec.get("title") or "")
    title, _ = apply_term_replacements(title_raw, term_pairs)

    n_count = max(len(nodes_spec), 1)
    box_w = parse_float(spec.get("node_width"), 175.0)
    box_h = parse_float(spec.get("node_height"), 74.0)
    gap = parse_float(spec.get("gap"), 52.0)
    pad_x = 40.0
    top_pad = 64.0 if title else 36.0
    bot_pad = 36.0

    if orientation == "vertical":
        vw = parse_float(spec.get("width"), max(420.0, box_w + 2 * pad_x + 100.0))
        vh = parse_float(spec.get("height"), top_pad + n_count * box_h + (n_count - 1) * gap + bot_pad)
    elif orientation == "grid":
        cols = int(spec.get("cols") or math.ceil(math.sqrt(n_count)))
        rows = math.ceil(n_count / max(cols, 1))
        vw = parse_float(spec.get("width"), 2 * pad_x + cols * box_w + (cols - 1) * gap)
        vh = parse_float(spec.get("height"), top_pad + rows * box_h + (rows - 1) * gap + bot_pad)
    else:
        vw = parse_float(spec.get("width"), 2 * pad_x + n_count * box_w + (n_count - 1) * gap)
        vh = parse_float(spec.get("height"), top_pad + box_h + bot_pad + 16.0)

    root = ET.Element(qn("svg"))
    root.set("viewBox", f"0 0 {vw:g} {vh:g}")
    root.set("width", f"{vw:g}")
    root.set("height", f"{vh:g}")
    root.set("font-family", style["typography"]["font_family"])

    symbols: list[ET.Element] = []
    for info in (assets_cfg.get("assets") or {}).values():
        sym = build_asset_symbol(info, style)
        if sym is not None:
            symbols.append(sym)
    ensure_defs(root, style, symbols)

    # Background
    bg = ET.SubElement(root, qn("rect"))
    bg.set("id", "unified-background")
    bg.set("x", "0")
    bg.set("y", "0")
    bg.set("width", f"{vw:g}")
    bg.set("height", f"{vh:g}")
    bg.set("fill", style["palette"]["background"])
    bg.set("stroke", "none")

    if title:
        t_el = ET.SubElement(root, qn("text"))
        t_el.set("x", f"{vw / 2.0:g}")
        t_el.set("y", "34")
        t_el.set("text-anchor", "middle")
        t_el.set("font-family", style["typography"]["font_family"])
        t_el.set("font-size", f"{style['typography']['title_font_size']:g}")
        t_el.set("font-weight", style["typography"]["title_font_weight"])
        t_el.set("fill", contrast_text_color(style["palette"]["background"], style["palette"]["text"]))
        t_el.text = title

    positions: dict[str, tuple[float, float, float, float]] = {}
    stage_colors = style["palette"]["stage_colors"]
    fill_cycle = style["palette"]["fill_cycle"]
    bindings: list[dict[str, Any]] = []

    cols = int(spec.get("cols") or math.ceil(math.sqrt(n_count))) if orientation == "grid" else n_count
    asset_color_map: dict[str, str] = {}
    for a_idx, aid in enumerate(sorted((assets_cfg.get("assets") or {}).keys())):
        asset_color_map[aid] = fill_cycle[a_idx % len(fill_cycle)]

    for idx, nspec in enumerate(nodes_spec):
        nid = str(nspec.get("id") or f"stage_{idx + 1}")
        label_raw = str(nspec.get("label") or nid)
        sub_raw = str(nspec.get("sublabel") or "")
        label, _ = apply_term_replacements(label_raw, term_pairs)
        sublabel, _ = apply_term_replacements(sub_raw, term_pairs)
        role = str(nspec.get("role") or nspec.get("stage") or "").lower()

        if orientation == "vertical":
            nx = (vw - box_w) / 2.0
            ny = top_pad + idx * (box_h + gap)
        elif orientation == "grid":
            r, c = divmod(idx, max(cols, 1))
            nx = pad_x + c * (box_w + gap)
            ny = top_pad + r * (box_h + gap)
        else:
            nx = pad_x + idx * (box_w + gap)
            ny = top_pad

        positions[nid] = (nx, ny, box_w, box_h)

        # Match asset first for consistent cross-series semantic color
        req_asset = str(nspec.get("asset") or "")
        matched = None
        if req_asset and req_asset in (assets_cfg.get("assets") or {}):
            matched = assets_cfg["assets"][req_asset]
        else:
            matched = match_asset_for_node(nid, [label, role], assets_cfg)

        fill = (
            stage_colors.get(role)
            or (asset_color_map.get(matched["asset_id"]) if matched else None)
            or fill_cycle[idx % len(fill_cycle)]
        )
        rect = ET.SubElement(root, qn("rect"))
        rect.set("id", nid)
        rect.set("x", f"{nx:g}")
        rect.set("y", f"{ny:g}")
        rect.set("width", f"{box_w:g}")
        rect.set("height", f"{box_h:g}")
        rect.set("rx", f"{style['geometry']['corner_radius']:g}")
        rect.set("ry", f"{style['geometry']['corner_radius']:g}")
        rect.set("fill", fill)
        rect.set("stroke", style["palette"]["node_stroke"])
        rect.set("stroke-width", f"{style['geometry']['stroke_width']:g}")

        text_cx = nx + box_w / 2.0
        avail_w = box_w - 16.0
        if matched and matched.get("resolved_path"):
            icon_size = min(box_h * 0.44, 30.0)
            ix = nx + 10.0
            iy = ny + (box_h - icon_size) / 2.0
            ug = ET.SubElement(root, qn("g"))
            ug.set("class", "unified-asset")
            ug.set("data-asset-id", matched["asset_id"])
            ug.set("data-node-id", nid)
            uel = ET.SubElement(ug, qn("use"))
            sym_ref = f"#{matched['symbol_id']}"
            uel.set("href", sym_ref)
            uel.set(f"{{{XLINK_NS}}}href", sym_ref)
            uel.set("x", f"{ix:g}")
            uel.set("y", f"{iy:g}")
            uel.set("width", f"{icon_size:g}")
            uel.set("height", f"{icon_size:g}")
            text_cx = (ix + icon_size + 8.0 + nx + box_w - 8.0) / 2.0
            avail_w = max(box_w - icon_size - 28.0, 24.0)
            bindings.append({"node_id": nid, "asset_id": matched["asset_id"], "symbol_id": matched["symbol_id"]})

        t_fill = contrast_text_color(fill, style["palette"]["text"], style["palette"]["text_on_dark"])
        lbl_fs = style["typography"]["label_font_size"]
        est_lw = estimate_text_width(label, lbl_fs)
        if est_lw > avail_w and est_lw > 0:
            lbl_fs = max(9.5, round(lbl_fs * (avail_w / est_lw), 1))
        lbl_el = ET.SubElement(root, qn("text"))
        lbl_el.set("x", f"{text_cx:g}")
        lbl_el.set("y", f"{ny + (box_h * 0.44 if sublabel else box_h * 0.56):g}")
        lbl_el.set("text-anchor", "middle")
        lbl_el.set("font-family", style["typography"]["font_family"])
        lbl_el.set("font-size", f"{lbl_fs:g}")
        lbl_el.set("font-weight", style["typography"]["label_font_weight"])
        lbl_el.set("fill", t_fill)
        lbl_el.text = label

        if sublabel:
            sub_fs = style["typography"]["caption_font_size"]
            est_sw = estimate_text_width(sublabel, sub_fs)
            if est_sw > avail_w and est_sw > 0:
                sub_fs = max(9.0, round(sub_fs * (avail_w / est_sw), 1))
            sub_el = ET.SubElement(root, qn("text"))
            sub_el.set("x", f"{text_cx:g}")
            sub_el.set("y", f"{ny + box_h * 0.72:g}")
            sub_el.set("text-anchor", "middle")
            sub_el.set("font-family", style["typography"]["font_family"])
            sub_el.set("font-size", f"{sub_fs:g}")
            sub_el.set("fill", t_fill)
            sub_el.text = sublabel

    # Edges (default sequential if omitted)
    if not edges_spec and len(nodes_spec) > 1:
        edges_spec = [
            {"from": str(nodes_spec[i].get("id") or f"stage_{i + 1}"), "to": str(nodes_spec[i + 1].get("id") or f"stage_{i + 2}")}
            for i in range(len(nodes_spec) - 1)
        ]

    arrow_ref = f"url(#{style['geometry']['arrow_marker_id']})"
    for edge in edges_spec:
        src_id = str(edge.get("from") or "")
        dst_id = str(edge.get("to") or "")
        if src_id not in positions or dst_id not in positions:
            continue
        sx, sy, sw_b, sh_b = positions[src_id]
        dx, dy, dw_b, dh_b = positions[dst_id]
        if abs((dx - sx)) >= abs((dy - sy)):
            x1, y1 = (sx + sw_b, sy + sh_b / 2.0) if dx >= sx else (sx, sy + sh_b / 2.0)
            x2, y2 = (dx - 2.0, dy + dh_b / 2.0) if dx >= sx else (dx + dw_b + 2.0, dy + dh_b / 2.0)
        else:
            x1, y1 = (sx + sw_b / 2.0, sy + sh_b) if dy >= sy else (sx + sw_b / 2.0, sy)
            x2, y2 = (dx + dw_b / 2.0, dy - 2.0) if dy >= sy else (dx + dw_b / 2.0, dy + dh_b + 2.0)

        line = ET.SubElement(root, qn("line"))
        line.set("x1", f"{x1:g}")
        line.set("y1", f"{y1:g}")
        line.set("x2", f"{x2:g}")
        line.set("y2", f"{y2:g}")
        line.set("stroke", style["palette"]["connector"])
        line.set("stroke-width", f"{style['geometry']['connector_stroke_width']:g}")
        line.set("marker-end", arrow_ref)

        elabel_raw = str(edge.get("label") or "")
        if elabel_raw:
            elabel, _ = apply_term_replacements(elabel_raw, term_pairs)
            et_el = ET.SubElement(root, qn("text"))
            et_el.set("x", f"{(x1 + x2) / 2.0:g}")
            et_el.set("y", f"{(y1 + y2) / 2.0 - 6.0:g}")
            et_el.set("text-anchor", "middle")
            et_el.set("font-family", style["typography"]["font_family"])
            et_el.set("font-size", f"{style['typography']['caption_font_size']:g}")
            et_el.set("fill", contrast_text_color(style["palette"]["background"], style["palette"]["text"]))
            et_el.text = elabel

    tree = ET.ElementTree(root)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if hasattr(ET, "indent"):
        ET.indent(tree, space="  ")
    tree.write(out_path, encoding="utf-8", xml_declaration=True)

    return {
        "mode": "add-figure",
        "output": str(out_path),
        "node_count": len(nodes_spec),
        "orientation": orientation,
        "asset_bindings": bindings,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Unify scientific SVG series or generate new figure reusing style & assets.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_unify = sub.add_parser("unify", help="Unify a series of existing SVG figures")
    p_unify.add_argument("--inputs", nargs="*", default=[], help="Input series SVG files")
    p_unify.add_argument("--from-brief", default=None, help="Auto-load inputs/style/assets/terms from inspect_case.py brief JSON")
    p_unify.add_argument("--style", default=None, help="Path to style.json")
    p_unify.add_argument("--assets-map", default=None, help="Path to assets_map.json")
    p_unify.add_argument("--assets-dir", default=None, help="Directory holding external asset SVG files")
    p_unify.add_argument("--terms", default=None, help="Path to terms.csv or glossary JSON")
    p_unify.add_argument("--out-dir", required=True, help="Directory for unified SVG files")
    p_unify.add_argument("--output-map", default=None, help="Optional JSON mapping input basename -> output filename")
    p_unify.add_argument("--style-out", default=None, help="Path to write reusable style_config.json")
    p_unify.add_argument("--asset-map-out", default=None, help="Path to write reusable asset_mapping.json")
    p_unify.add_argument("--report-out", default=None, help="Path to write unification report JSON")

    p_add = sub.add_parser("add-figure", help="Generate a newly added/replaced SVG reusing confirmed style & assets")
    p_add.add_argument("--spec", required=True, help="JSON spec describing the new/replaced figure")
    p_add.add_argument("--style", required=True, help="Path to confirmed style_config.json or style.json")
    p_add.add_argument("--assets-map", default=None, help="Path to confirmed asset_mapping.json or assets_map.json")
    p_add.add_argument("--assets-dir", default=None, help="Directory holding external asset SVG files")
    p_add.add_argument("--terms", default=None, help="Optional terms.csv path")
    p_add.add_argument("--out", required=True, help="Output SVG file path")

    args = parser.parse_args()

    if args.command == "unify":
        svg_paths = [Path(x) for x in args.inputs]
        style_path = Path(args.style) if args.style else None
        assets_map_path = Path(args.assets_map) if args.assets_map else None
        terms_path = Path(args.terms) if args.terms else None

        if args.from_brief:
            brief = json.loads(Path(args.from_brief).read_text(encoding="utf-8"))
            inv = brief.get("inputs") or {}
            if not svg_paths:
                svg_paths = [Path(x) for x in (inv.get("series_svgs") or [])]
            if not style_path and inv.get("style_files"):
                style_path = Path(inv["style_files"][0])
            if not assets_map_path and inv.get("assets_map_files"):
                assets_map_path = Path(inv["assets_map_files"][0])
            if not terms_path and inv.get("term_files"):
                terms_path = Path(inv["term_files"][0])

        raw_style = json.loads(style_path.read_text(encoding="utf-8")) if (style_path and style_path.is_file()) else {}
        style_cfg = normalize_style(raw_style)

        raw_assets = json.loads(assets_map_path.read_text(encoding="utf-8")) if (assets_map_path and assets_map_path.is_file()) else {}
        assets_base = Path(args.assets_dir) if args.assets_dir else (assets_map_path.parent if assets_map_path else (svg_paths[0].parent if svg_paths else Path(".")))
        assets_cfg = normalize_assets_map(raw_assets, assets_base)

        term_pairs, protected_terms = load_terms(terms_path)
        series_color_map = collect_series_color_map(svg_paths, style_cfg)

        out_dir = Path(args.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        name_map: dict[str, str] = {}
        if args.output_map and Path(args.output_map).is_file():
            name_map = json.loads(Path(args.output_map).read_text(encoding="utf-8"))

        results: list[dict[str, Any]] = []
        for sp in svg_paths:
            target_name = name_map.get(sp.name, sp.name)
            out_svg = out_dir / target_name
            res = unify_single_svg(sp, out_svg, style_cfg, series_color_map, assets_cfg, term_pairs)
            results.append(res)
            assets_cfg["stage_bindings"][target_name] = res["asset_bindings"]

        style_cfg["series_color_map"] = series_color_map
        style_cfg["protected_terms"] = protected_terms
        style_cfg["term_normalization_rules"] = [{"from": s, "to": d} for s, d in term_pairs]

        if args.style_out:
            so = Path(args.style_out)
            so.parent.mkdir(parents=True, exist_ok=True)
            so.write_text(json.dumps(style_cfg, ensure_ascii=False, indent=2), encoding="utf-8")

        if args.asset_map_out:
            ao = Path(args.asset_map_out)
            ao.parent.mkdir(parents=True, exist_ok=True)
            ao.write_text(json.dumps(assets_cfg, ensure_ascii=False, indent=2), encoding="utf-8")

        report = {
            "status": "ok",
            "figures_processed": len(results),
            "style_config_written": args.style_out,
            "asset_mapping_written": args.asset_map_out,
            "figures": results,
        }
        if args.report_out:
            ro = Path(args.report_out)
            ro.parent.mkdir(parents=True, exist_ok=True)
            ro.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

        print(json.dumps(report, ensure_ascii=False, indent=2))

    elif args.command == "add-figure":
        spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
        raw_style = json.loads(Path(args.style).read_text(encoding="utf-8"))
        style_cfg = raw_style if raw_style.get("schema_version") == "sci-series-style/v1" else normalize_style(raw_style)

        assets_cfg: dict[str, Any] = {"schema_version": "sci-series-assets/v1", "assets": {}, "stage_bindings": {}}
        if args.assets_map and Path(args.assets_map).is_file():
            raw_am = json.loads(Path(args.assets_map).read_text(encoding="utf-8"))
            if raw_am.get("schema_version") == "sci-series-assets/v1":
                assets_cfg = raw_am
            else:
                base_d = Path(args.assets_dir) if args.assets_dir else Path(args.assets_map).parent
                assets_cfg = normalize_assets_map(raw_am, base_d)

        term_pairs, _ = load_terms(Path(args.terms) if args.terms else None)
        res = build_new_figure(spec, style_cfg, assets_cfg, term_pairs, Path(args.out))
        print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
