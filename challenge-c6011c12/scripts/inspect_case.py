#!/usr/bin/env python3
"""Inspect Harbor case inputs, output_contract, SVG series structure, style/asset/term files, and runtime tools."""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import re
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"


def local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def parse_float(val: str | None, default: float = 0.0) -> float:
    if val is None:
        return default
    m = re.search(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", str(val))
    if not m:
        return default
    try:
        return float(m.group(0))
    except ValueError:
        return default


def parse_style_attr(style_str: str | None) -> dict[str, str]:
    result: dict[str, str] = {}
    if not style_str:
        return result
    for part in style_str.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            k = k.strip().lower()
            v = v.strip()
            if k:
                result[k] = v
    return result


def get_visual_prop(elem: ET.Element, name: str) -> str | None:
    style_map = parse_style_attr(elem.get("style"))
    if name in style_map:
        return style_map[name]
    val = elem.get(name)
    return val.strip() if isinstance(val, str) and val.strip() else None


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


def normalize_color(val: str | None) -> str | None:
    if not val:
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
    return v


def extract_text_content(elem: ET.Element) -> str:
    parts = [t.strip() for t in elem.itertext() if t and t.strip()]
    return " ".join(parts).strip()


def infer_orientation(centers: list[tuple[float, float]]) -> str:
    if len(centers) <= 1:
        return "single"
    xs = [c[0] for c in centers]
    ys = [c[1] for c in centers]
    x_span = max(xs) - min(xs)
    y_span = max(ys) - min(ys)
    # Detect distinct rows/cols for grid
    distinct_x = len({round(x / 40.0) for x in xs})
    distinct_y = len({round(y / 40.0) for y in ys})
    if distinct_x >= 2 and distinct_y >= 2 and min(x_span, y_span) > 0.35 * max(x_span, y_span, 1.0):
        return "grid"
    if x_span >= y_span * 1.15:
        return "horizontal"
    if y_span >= x_span * 1.15:
        return "vertical"
    return "horizontal" if x_span >= y_span else "vertical"


def inspect_svg(svg_path: Path) -> dict[str, Any]:
    try:
        tree = ET.parse(svg_path)
        root = tree.getroot()
    except Exception as exc:
        return {"path": str(svg_path), "valid_xml": False, "error": str(exc)}

    vx, vy, vw, vh = parse_viewbox(root)
    canvas_area = max(vw * vh, 1.0)

    colors: set[str] = set()
    fonts: set[str] = set()
    font_sizes: set[float] = set()
    stroke_widths: set[float] = set()
    texts: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []
    connectors = 0
    symbols: list[str] = []
    uses: list[str] = []

    def walk(elem: ET.Element, ox: float, oy: float, in_defs: bool) -> None:
        nonlocal connectors
        tag = local_tag(elem.tag)
        if tag in ("defs", "marker", "clipPath", "mask", "pattern"):
            if tag == "defs":
                for ch in elem:
                    if local_tag(ch.tag) == "symbol":
                        sid = ch.get("id")
                        if sid:
                            symbols.append(sid)
                    walk(ch, ox, oy, True)
            return

        tx, ty = parse_translate(elem.get("transform"))
        cx_off, cy_off = ox + tx, oy + ty

        if not in_defs:
            fill = normalize_color(get_visual_prop(elem, "fill"))
            stroke = normalize_color(get_visual_prop(elem, "stroke"))
            if fill:
                colors.add(fill)
            if stroke:
                colors.add(stroke)
            sw = get_visual_prop(elem, "stroke-width")
            if sw:
                sw_val = parse_float(sw, -1.0)
                if sw_val > 0:
                    stroke_widths.add(round(sw_val, 3))

            if tag == "use":
                href = elem.get("href") or elem.get(f"{{{XLINK_NS}}}href") or ""
                if href:
                    uses.append(href)

            elif tag == "text":
                txt = extract_text_content(elem)
                ff = get_visual_prop(elem, "font-family")
                fs = get_visual_prop(elem, "font-size")
                if ff:
                    fonts.add(ff)
                if fs:
                    fs_val = parse_float(fs, 0.0)
                    if fs_val > 0:
                        font_sizes.add(round(fs_val, 2))
                if txt:
                    texts.append(
                        {
                            "text": txt,
                            "x": round(parse_float(elem.get("x"), 0.0) + cx_off, 2),
                            "y": round(parse_float(elem.get("y"), 0.0) + cy_off, 2),
                            "font_family": ff,
                            "font_size": parse_float(fs, 0.0) if fs else None,
                            "fill": fill,
                        }
                    )

            elif tag in ("rect", "circle", "ellipse"):
                if tag == "rect":
                    x = parse_float(elem.get("x"), 0.0) + cx_off
                    y = parse_float(elem.get("y"), 0.0) + cy_off
                    w = parse_float(elem.get("width"), 0.0)
                    h = parse_float(elem.get("height"), 0.0)
                    area = w * h
                elif tag == "circle":
                    r = parse_float(elem.get("r"), 0.0)
                    cx = parse_float(elem.get("cx"), 0.0) + cx_off
                    cy = parse_float(elem.get("cy"), 0.0) + cy_off
                    x, y, w, h = cx - r, cy - r, 2 * r, 2 * r
                    area = 3.14159 * r * r
                else:
                    rx = parse_float(elem.get("rx"), 0.0)
                    ry = parse_float(elem.get("ry"), 0.0)
                    cx = parse_float(elem.get("cx"), 0.0) + cx_off
                    cy = parse_float(elem.get("cy"), 0.0) + cy_off
                    x, y, w, h = cx - rx, cy - ry, 2 * rx, 2 * ry
                    area = 3.14159 * rx * ry

                elem_id = (elem.get("id") or "").lower()
                is_bg = (
                    (area / canvas_area >= 0.80)
                    or ("bg" in elem_id and area / canvas_area >= 0.5)
                    or ("background" in elem_id)
                )
                is_tiny = w < 14 or h < 14
                if not is_bg and not is_tiny:
                    nodes.append(
                        {
                            "id": elem.get("id") or f"{tag}_{len(nodes) + 1}",
                            "tag": tag,
                            "bbox": [round(x, 2), round(y, 2), round(w, 2), round(h, 2)],
                            "center": [round(x + w / 2.0, 2), round(y + h / 2.0, 2)],
                            "fill": fill,
                            "stroke": stroke,
                            "rx": parse_float(elem.get("rx"), 0.0) if tag == "rect" else None,
                            "labels": [],
                        }
                    )

            elif tag in ("line", "polyline", "path"):
                connectors += 1

        for child in elem:
            walk(child, cx_off, cy_off, in_defs)

    walk(root, 0.0, 0.0, False)

    # Associate texts with enclosing or nearest logical nodes
    for t in texts:
        tx, ty = t["x"], t["y"]
        matched = False
        for n in nodes:
            nx, ny, nw, nh = n["bbox"]
            if (nx - 6) <= tx <= (nx + nw + 6) and (ny - 6) <= ty <= (ny + nh + 12):
                n["labels"].append(t["text"])
                matched = True
                break
        if not matched:
            t["outside_node"] = True

    centers = [(n["center"][0], n["center"][1]) for n in nodes]
    orientation = infer_orientation(centers)

    return {
        "path": str(svg_path),
        "name": svg_path.name,
        "valid_xml": True,
        "viewBox": [round(vx, 2), round(vy, 2), round(vw, 2), round(vh, 2)],
        "node_count": len(nodes),
        "layout_orientation": orientation,
        "connector_count": connectors,
        "nodes": nodes,
        "texts": [t["text"] for t in texts],
        "colors_used": sorted(colors),
        "fonts_used": sorted(fonts),
        "font_sizes_used": sorted(font_sizes),
        "stroke_widths_used": sorted(stroke_widths),
        "symbols_defined": symbols,
        "uses_referenced": uses,
    }


def extract_asset_filenames(assets_map_data: Any) -> set[str]:
    names: set[str] = set()

    def walk(obj: Any) -> None:
        if isinstance(obj, str):
            if obj.lower().endswith(".svg"):
                names.add(Path(obj).name.lower())
        elif isinstance(obj, dict):
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for item in obj:
                walk(item)

    walk(assets_map_data)
    return names


def probe_tools() -> dict[str, Any]:
    py_mods = ["PIL", "matplotlib", "cairosvg", "svglib", "lxml", "yaml", "playwright"]
    bins = ["rsvg-convert", "inkscape", "resvg", "magick", "convert", "chromium", "google-chrome", "msedge"]
    return {
        "python_modules": {m: bool(importlib.util.find_spec(m)) for m in py_mods},
        "cli_binaries": {b: shutil.which(b) for b in bins if shutil.which(b)},
    }


def load_json_safe(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"_error": str(exc)}


def load_env_resources(explicit: str | None, input_dir: Path) -> dict[str, Any] | None:
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    candidates.extend(
        [
            input_dir / "environment" / "resources.yaml",
            Path("/app/environment/resources.yaml"),
            Path("/environment/resources.yaml"),
            Path("environment/resources.yaml"),
        ]
    )
    for cand in candidates:
        if cand.is_file():
            raw = cand.read_text(encoding="utf-8", errors="replace")
            data: Any = raw[:4000]
            try:
                import yaml  # type: ignore

                data = yaml.safe_load(raw)
            except Exception:
                pass
            return {"path": str(cand), "content": data}
    return None


def inspect_terms_csv(path: Path) -> dict[str, Any]:
    rows: list[dict[str, str]] = []
    headers: list[str] = []
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            headers = list(reader.fieldnames or [])
            for row in reader:
                rows.append({k: (v or "").strip() for k, v in row.items() if k is not None})
    except Exception as exc:
        return {"path": str(path), "error": str(exc)}
    return {"path": str(path), "headers": headers, "row_count": len(rows), "sample_rows": rows[:20]}


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect case contract, SVG series, assets, style, and terms.")
    parser.add_argument("--case", default="/input/case.json", help="Path to case.json")
    parser.add_argument("--task", default="/input/task.md", help="Path to task.md")
    parser.add_argument("--input-dir", default="/input", help="Root input directory")
    parser.add_argument("--env-resources", default=None, help="Optional path to environment/resources.yaml")
    parser.add_argument("--out", default=None, help="Optional output JSON path")
    args = parser.parse_args()

    input_dir = Path(args.input_dir)
    case_path = Path(args.case)
    task_path = Path(args.task)

    case_data = load_json_safe(case_path) if case_path.is_file() else {}
    task_text = task_path.read_text(encoding="utf-8", errors="replace") if task_path.is_file() else ""

    all_files = sorted([p for p in input_dir.rglob("*") if p.is_file()]) if input_dir.exists() else []
    style_files: list[Path] = []
    assets_map_files: list[Path] = []
    term_files: list[Path] = []
    all_svgs: list[Path] = []
    raster_files: list[Path] = []
    other_files: list[Path] = []

    for p in all_files:
        if p.resolve() in {case_path.resolve() if case_path.exists() else None, task_path.resolve() if task_path.exists() else None}:
            continue
        low = p.name.lower()
        suf = p.suffix.lower()
        if suf == ".svg":
            all_svgs.append(p)
        elif suf in (".json", ".yaml", ".yml") and "style" in low:
            style_files.append(p)
        elif suf in (".json", ".yaml", ".yml") and ("asset" in low or "icon" in low or "map" in low):
            assets_map_files.append(p)
        elif suf in (".csv", ".tsv") or ("term" in low or "glossary" in low):
            term_files.append(p)
        elif suf in (".png", ".jpg", ".jpeg", ".webp"):
            raster_files.append(p)
        else:
            other_files.append(p)

    # Identify asset SVGs vs series SVGs
    known_asset_names: set[str] = set()
    assets_map_payloads: dict[str, Any] = {}
    for am in assets_map_files:
        payload = load_json_safe(am)
        assets_map_payloads[str(am)] = payload
        known_asset_names |= extract_asset_filenames(payload)

    series_svgs: list[Path] = []
    asset_svgs: list[Path] = []
    for s in all_svgs:
        parts_low = {part.lower() for part in s.parts}
        if (
            s.name.lower() in known_asset_names
            or "assets" in parts_low
            or "icons" in parts_low
        ):
            asset_svgs.append(s)
        else:
            series_svgs.append(s)

    # Fallback: if no series SVGs matched because everything was in an assets folder, keep all
    if not series_svgs and asset_svgs:
        series_svgs = asset_svgs
        asset_svgs = []

    style_payloads = {str(sf): load_json_safe(sf) for sf in style_files}
    term_summaries = [inspect_terms_csv(tf) for tf in term_files if tf.suffix.lower() in (".csv", ".tsv")]

    series_info = [inspect_svg(p) for p in series_svgs]
    asset_info = [inspect_svg(p) for p in asset_svgs]

    brief = {
        "case_id": case_data.get("case_id") if isinstance(case_data, dict) else None,
        "case_keys": sorted(case_data.keys()) if isinstance(case_data, dict) else [],
        "output_contract": case_data.get("output_contract") if isinstance(case_data, dict) else None,
        "case_metadata": {
            k: v
            for k, v in (case_data.items() if isinstance(case_data, dict) else [])
            if k not in ("output_contract",)
        },
        "task_md_excerpt": task_text[:3000],
        "environment_resources": load_env_resources(args.env_resources, input_dir),
        "tools_available": probe_tools(),
        "inputs": {
            "series_svgs": [str(p) for p in series_svgs],
            "asset_svgs": [str(p) for p in asset_svgs],
            "style_files": [str(p) for p in style_files],
            "assets_map_files": [str(p) for p in assets_map_files],
            "term_files": [str(p) for p in term_files],
            "raster_files": [str(p) for p in raster_files],
            "other_files": [str(p) for p in other_files],
        },
        "style_payloads": style_payloads,
        "assets_map_payloads": assets_map_payloads,
        "terms_summary": term_summaries,
        "series_analysis": series_info,
        "asset_analysis": asset_info,
    }

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(brief, ensure_ascii=False, indent=2), encoding="utf-8")

    # Compact console summary to save agent context budget
    summary = {
        "case_id": brief["case_id"],
        "output_contract_keys": sorted(brief["output_contract"].keys()) if isinstance(brief["output_contract"], dict) else brief["output_contract"],
        "series_count": len(series_info),
        "series_overview": [
            {
                "name": s.get("name"),
                "viewBox": s.get("viewBox"),
                "node_count": s.get("node_count"),
                "orientation": s.get("layout_orientation"),
                "fonts": s.get("fonts_used"),
                "colors": s.get("colors_used"),
            }
            for s in series_info
        ],
        "asset_svgs": [p.name for p in asset_svgs],
        "style_files": [p.name for p in style_files],
        "assets_map_files": [p.name for p in assets_map_files],
        "term_files": [p.name for p in term_files],
        "raster_files": [p.name for p in raster_files],
        "has_env_resources": brief["environment_resources"] is not None,
        "brief_written": args.out,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
