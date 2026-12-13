#!/usr/bin/env python3
"""Multi-backend SVG-to-PNG preview renderer with deterministic Pillow fallback."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

XLINK_NS = "http://www.w3.org/1999/xlink"


def local_tag(tag: str) -> str:
    return tag.split("}", 1)[1] if "}" in tag else tag


def parse_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    m = re.search(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", str(val))
    return float(m.group(0)) if m else default


def parse_style(style_str: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    if not style_str:
        return out
    for part in style_str.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip().lower()] = v.strip()
    return out


def get_prop(el: ET.Element, key: str, default: str | None = None) -> str | None:
    smap = parse_style(el.get("style"))
    if key in smap:
        return smap[key]
    v = el.get(key)
    return v.strip() if isinstance(v, str) and v.strip() else default


def parse_viewbox(root: ET.Element) -> tuple[float, float, float, float]:
    vb = root.get("viewBox") or root.get("viewbox")
    if vb:
        nums = [parse_float(tok) for tok in re.split(r"[\s,]+", vb.strip()) if tok]
        if len(nums) == 4 and nums[2] > 0 and nums[3] > 0:
            return (nums[0], nums[1], nums[2], nums[3])
    w = parse_float(root.get("width"), 800.0)
    h = parse_float(root.get("height"), 400.0)
    return (0.0, 0.0, w if w > 0 else 800.0, h if h > 0 else 400.0)


def parse_color_rgba(val: str | None) -> tuple[int, int, int, int] | None:
    if not val:
        return None
    v = val.strip().lower()
    if v in ("none", "transparent") or v.startswith("url("):
        return None
    if re.fullmatch(r"#[0-9a-f]{3}", v):
        r, g, b = (int(v[i] * 2, 16) for i in (1, 2, 3))
        return (r, g, b, 255)
    if re.fullmatch(r"#[0-9a-f]{6}", v):
        return (int(v[1:3], 16), int(v[3:5], 16), int(v[5:7], 16), 255)
    m = re.fullmatch(r"rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", v)
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)), 255)
    named = {
        "white": (255, 255, 255, 255),
        "black": (0, 0, 0, 255),
        "red": (220, 38, 38, 255),
        "blue": (37, 99, 235, 255),
        "green": (22, 163, 74, 255),
        "gray": (100, 116, 139, 255),
        "grey": (100, 116, 139, 255),
        "orange": (234, 88, 12, 255),
    }
    return named.get(v)


def try_cairosvg(svg_path: Path, png_path: Path, scale: float) -> bool:
    try:
        import cairosvg  # type: ignore

        cairosvg.svg2png(url=str(svg_path), write_to=str(png_path), scale=scale)
        return png_path.is_file() and png_path.stat().st_size > 0
    except Exception:
        return False


def try_cli_renderer(svg_path: Path, png_path: Path, scale: float) -> str | None:
    if shutil.which("rsvg-convert"):
        cmd = ["rsvg-convert", "-z", str(scale), "-o", str(png_path), str(svg_path)]
        if subprocess.run(cmd, capture_output=True).returncode == 0 and png_path.is_file() and png_path.stat().st_size > 0:
            return "rsvg-convert"
    if shutil.which("resvg"):
        cmd = ["resvg", "--zoom", str(scale), str(svg_path), str(png_path)]
        if subprocess.run(cmd, capture_output=True).returncode == 0 and png_path.is_file() and png_path.stat().st_size > 0:
            return "resvg"
    if shutil.which("inkscape"):
        dpi = int(round(96 * scale))
        cmd = ["inkscape", str(svg_path), f"--export-dpi={dpi}", f"--export-filename={png_path}"]
        if subprocess.run(cmd, capture_output=True).returncode == 0 and png_path.is_file() and png_path.stat().st_size > 0:
            return "inkscape"
    for magick_bin in ("magick", "convert"):
        if shutil.which(magick_bin):
            dpi = int(round(96 * scale))
            cmd = [magick_bin, "-density", str(dpi), str(svg_path), str(png_path)]
            if subprocess.run(cmd, capture_output=True).returncode == 0 and png_path.is_file() and png_path.stat().st_size > 0:
                return magick_bin
    return None


def find_ttf_font(bold: bool = False) -> str | None:
    candidates = (
        [
            "C:/Windows/Fonts/arialbd.ttf",
            "C:/Windows/Fonts/msyhbd.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ]
        if bold
        else [
            "C:/Windows/Fonts/arial.ttf",
            "C:/Windows/Fonts/msyh.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        ]
    )
    for c in candidates:
        if os.path.isfile(c):
            return c
    return None


def parse_svg_path_points(d: str) -> list[list[tuple[float, float]]]:
    """Parse common SVG path commands (M/L/H/V/C/Q/Z, upper & lower) into polylines."""
    tokens = re.findall(r"[A-Za-z]|[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", d or "")
    subpaths: list[list[tuple[float, float]]] = []
    cur_path: list[tuple[float, float]] = []
    cx, cy = 0.0, 0.0
    sx, sy = 0.0, 0.0
    i = 0
    cmd = ""
    while i < len(tokens):
        if re.fullmatch(r"[A-Za-z]", tokens[i]):
            cmd = tokens[i]
            i += 1
            if cmd in ("Z", "z"):
                if cur_path:
                    cur_path.append((sx, sy))
                    subpaths.append(cur_path)
                    cur_path = []
                cx, cy = sx, sy
                continue
        if cmd in ("M", "m") and i + 1 < len(tokens):
            if cur_path:
                subpaths.append(cur_path)
            nx, ny = float(tokens[i]), float(tokens[i + 1])
            i += 2
            cx, cy = (cx + nx, cy + ny) if cmd == "m" else (nx, ny)
            sx, sy = cx, cy
            cur_path = [(cx, cy)]
            cmd = "l" if cmd == "m" else "L"
        elif cmd in ("L", "l") and i + 1 < len(tokens):
            nx, ny = float(tokens[i]), float(tokens[i + 1])
            i += 2
            cx, cy = (cx + nx, cy + ny) if cmd == "l" else (nx, ny)
            cur_path.append((cx, cy))
        elif cmd in ("H", "h") and i < len(tokens):
            nx = float(tokens[i])
            i += 1
            cx = cx + nx if cmd == "h" else nx
            cur_path.append((cx, cy))
        elif cmd in ("V", "v") and i < len(tokens):
            ny = float(tokens[i])
            i += 1
            cy = cy + ny if cmd == "v" else ny
            cur_path.append((cx, cy))
        elif cmd in ("Q", "q") and i + 3 < len(tokens):
            x1, y1, x2, y2 = (float(tokens[i + k]) for k in range(4))
            i += 4
            if cmd == "q":
                x1, y1, x2, y2 = cx + x1, cy + y1, cx + x2, cy + y2
            for step in range(1, 9):
                t = step / 8.0
                px = (1 - t) ** 2 * cx + 2 * (1 - t) * t * x1 + t**2 * x2
                py = (1 - t) ** 2 * cy + 2 * (1 - t) * t * y1 + t**2 * y2
                cur_path.append((px, py))
            cx, cy = x2, y2
        elif cmd in ("C", "c") and i + 5 < len(tokens):
            x1, y1, x2, y2, x3, y3 = (float(tokens[i + k]) for k in range(6))
            i += 6
            if cmd == "c":
                x1, y1, x2, y2, x3, y3 = cx + x1, cy + y1, cx + x2, cy + y2, cx + x3, cy + y3
            for step in range(1, 11):
                t = step / 10.0
                px = (1 - t) ** 3 * cx + 3 * (1 - t) ** 2 * t * x1 + 3 * (1 - t) * t**2 * x2 + t**3 * x3
                py = (1 - t) ** 3 * cy + 3 * (1 - t) ** 2 * t * y1 + 3 * (1 - t) * t**2 * y2 + t**3 * y3
                cur_path.append((px, py))
            cx, cy = x3, y3
        else:
            i += 1
    if cur_path:
        subpaths.append(cur_path)
    return subpaths


def render_with_pillow(svg_path: Path, png_path: Path, scale: float) -> bool:
    """High-DPI supersampled pure-Python Pillow fallback SVG renderer."""
    try:
        from PIL import Image, ImageDraw, ImageFont  # type: ignore
    except Exception:
        return False

    tree = ET.parse(svg_path)
    root = tree.getroot()
    vx, vy, vw, vh = parse_viewbox(root)

    # Render at 2x target scale and downsample with LANCZOS for crisp anti-aliasing
    ss = 2.0
    eff_scale = scale * ss
    img_w = max(64, int(round(vw * eff_scale)))
    img_h = max(64, int(round(vh * eff_scale)))
    img = Image.new("RGBA", (img_w, img_h), (255, 255, 255, 255))
    draw = ImageDraw.Draw(img)

    # Index <symbol> definitions inside <defs>
    symbols: dict[str, ET.Element] = {}
    for el in root.iter():
        if local_tag(el.tag) == "symbol" and el.get("id"):
            symbols[el.get("id", "")] = el

    font_cache: dict[tuple[bool, int], Any] = {}
    ttf_reg = find_ttf_font(False)
    ttf_bold = find_ttf_font(True) or ttf_reg

    def get_font(px_size: float, bold: bool) -> Any:
        sz = max(8, int(round(px_size)))
        key = (bold, sz)
        if key not in font_cache:
            fp = ttf_bold if bold else ttf_reg
            if fp:
                try:
                    font_cache[key] = ImageFont.truetype(fp, sz)
                except Exception:
                    font_cache[key] = ImageFont.load_default()
            else:
                font_cache[key] = ImageFont.load_default()
        return font_cache[key]

    def draw_arrowhead(x1: float, y1: float, x2: float, y2: float, color: tuple[int, int, int, int], sw_px: float) -> None:
        ang = math.atan2(y2 - y1, x2 - x1)
        head_len = max(9.0 * eff_scale * 0.55, sw_px * 3.8)
        head_w = head_len * 0.45
        p1 = (x2, y2)
        p2 = (x2 - head_len * math.cos(ang) + head_w * math.sin(ang), y2 - head_len * math.sin(ang) - head_w * math.cos(ang))
        p3 = (x2 - head_len * math.cos(ang) - head_w * math.sin(ang), y2 - head_len * math.sin(ang) + head_w * math.cos(ang))
        draw.polygon([p1, p2, p3], fill=color)

    def render_elem(el: ET.Element, ox: float, oy: float, sx: float, sy: float) -> None:
        tag = local_tag(el.tag)
        if tag in ("defs", "marker", "clipPath", "mask", "title", "desc", "metadata", "style"):
            return

        # Parse translate/scale on this element
        tx, ty, lsx, lsy = 0.0, 0.0, 1.0, 1.0
        tf = el.get("transform") or ""
        for m in re.finditer(r"translate\(\s*([^,\s)]+)(?:[,\s]+([^)]+))?\s*\)", tf):
            tx += parse_float(m.group(1), 0.0)
            ty += parse_float(m.group(2), 0.0) if m.group(2) else 0.0
        for m in re.finditer(r"scale\(\s*([^,\s)]+)(?:[,\s]+([^)]+))?\s*\)", tf):
            s1 = parse_float(m.group(1), 1.0)
            s2 = parse_float(m.group(2), s1) if m.group(2) else s1
            lsx *= s1
            lsy *= s2

        nox = ox + tx * sx
        noy = oy + ty * sy
        nsx = sx * lsx
        nsy = sy * lsy

        def pt(x: float, y: float) -> tuple[float, float]:
            return ((nox + x * nsx - vx) * eff_scale, (noy + y * nsy - vy) * eff_scale)

        fill = parse_color_rgba(get_prop(el, "fill"))
        stroke = parse_color_rgba(get_prop(el, "stroke"))
        sw_px = max(1, int(round(parse_float(get_prop(el, "stroke-width"), 1.5) * eff_scale * min(nsx, nsy))))

        if tag == "rect":
            x = parse_float(el.get("x"), 0.0)
            y = parse_float(el.get("y"), 0.0)
            w = parse_float(el.get("width"), 0.0)
            h = parse_float(el.get("height"), 0.0)
            rx = parse_float(el.get("rx"), 0.0) * eff_scale * nsx
            p0 = pt(x, y)
            p1 = pt(x + w, y + h)
            box = [p0[0], p0[1], p1[0], p1[1]]
            if rx > 0.5:
                draw.rounded_rectangle(box, radius=rx, fill=fill, outline=stroke, width=sw_px if stroke else 0)
            else:
                draw.rectangle(box, fill=fill, outline=stroke, width=sw_px if stroke else 0)

        elif tag in ("circle", "ellipse"):
            cx = parse_float(el.get("cx"), 0.0)
            cy = parse_float(el.get("cy"), 0.0)
            rx = parse_float(el.get("r") if tag == "circle" else el.get("rx"), 0.0)
            ry = parse_float(el.get("r") if tag == "circle" else el.get("ry"), 0.0)
            p0 = pt(cx - rx, cy - ry)
            p1 = pt(cx + rx, cy + ry)
            draw.ellipse([p0[0], p0[1], p1[0], p1[1]], fill=fill, outline=stroke, width=sw_px if stroke else 0)

        elif tag == "line":
            p1 = pt(parse_float(el.get("x1")), parse_float(el.get("y1")))
            p2 = pt(parse_float(el.get("x2")), parse_float(el.get("y2")))
            col = stroke or (30, 41, 59, 255)
            draw.line([p1, p2], fill=col, width=sw_px)
            if get_prop(el, "marker-end"):
                draw_arrowhead(p1[0], p1[1], p2[0], p2[1], col, sw_px)

        elif tag in ("polyline", "polygon"):
            nums = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", el.get("points") or "")]
            pts = [pt(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]
            if len(pts) >= 2:
                if tag == "polygon":
                    draw.polygon(pts, fill=fill, outline=stroke)
                else:
                    col = stroke or (30, 41, 59, 255)
                    draw.line(pts, fill=col, width=sw_px)
                    if get_prop(el, "marker-end"):
                        draw_arrowhead(pts[-2][0], pts[-2][1], pts[-1][0], pts[-1][1], col, sw_px)

        elif tag == "path":
            subpaths = parse_svg_path_points(el.get("d") or "")
            for sp in subpaths:
                pts = [pt(x, y) for x, y in sp]
                if len(pts) >= 2:
                    if fill and len(pts) >= 3:
                        draw.polygon(pts, fill=fill)
                    if stroke:
                        draw.line(pts, fill=stroke, width=sw_px)
                    if get_prop(el, "marker-end") and len(pts) >= 2:
                        draw_arrowhead(pts[-2][0], pts[-2][1], pts[-1][0], pts[-1][1], stroke or fill or (30, 41, 59, 255), sw_px)

        elif tag == "use":
            href = (el.get("href") or el.get(f"{{{XLINK_NS}}}href") or "").lstrip("#")
            sym = symbols.get(href)
            if sym is not None:
                ux = parse_float(el.get("x"), 0.0)
                uy = parse_float(el.get("y"), 0.0)
                uw = parse_float(el.get("width"), 24.0)
                uh = parse_float(el.get("height"), 24.0)
                svx, svy, svw, svh = parse_viewbox(sym)
                sc_x = (uw / svw) * nsx
                sc_y = (uh / svh) * nsy
                sc = min(sc_x, sc_y)
                u_ox = nox + ux * nsx - svx * sc
                u_oy = noy + uy * nsy - svy * sc
                for sch in sym:
                    render_elem(sch, u_ox, u_oy, sc, sc)

        elif tag == "text":
            txt = " ".join(s.strip() for s in el.itertext() if s and s.strip())
            if txt:
                x = parse_float(el.get("x"), 0.0)
                y = parse_float(el.get("y"), 0.0)
                px, py = pt(x, y)
                fs = parse_float(get_prop(el, "font-size"), 13.0) * eff_scale * min(nsx, nsy)
                bold = (get_prop(el, "font-weight") or "").lower() in ("bold", "600", "700", "800")
                font = get_font(fs, bold)
                col = fill or (30, 41, 59, 255)
                anchor_attr = (get_prop(el, "text-anchor") or "start").lower()
                pil_anchor = {"middle": "ms", "end": "rs"}.get(anchor_attr, "ls")
                try:
                    draw.text((px, py), txt, fill=col, font=font, anchor=pil_anchor)
                except Exception:
                    draw.text((px, py - fs * 0.8), txt, fill=col, font=font)

        if tag != "use":
            for ch in el:
                render_elem(ch, nox, noy, nsx, nsy)

    render_elem(root, 0.0, 0.0, 1.0, 1.0)

    final_w = max(32, int(round(vw * scale)))
    final_h = max(32, int(round(vh * scale)))
    out_img = img.resize((final_w, final_h), Image.Resampling.LANCZOS)
    png_path.parent.mkdir(parents=True, exist_ok=True)
    out_img.save(png_path, format="PNG")
    return png_path.is_file() and png_path.stat().st_size > 0


def render_one(svg_path: Path, png_path: Path, scale: float) -> dict[str, Any]:
    png_path.parent.mkdir(parents=True, exist_ok=True)
    if try_cairosvg(svg_path, png_path, scale):
        backend = "cairosvg"
    else:
        cli_be = try_cli_renderer(svg_path, png_path, scale)
        if cli_be:
            backend = cli_be
        elif render_with_pillow(svg_path, png_path, scale):
            backend = "pillow-fallback"
        else:
            return {"svg": str(svg_path), "png": str(png_path), "ok": False, "backend": None, "error": "No renderer succeeded"}

    size_px = None
    try:
        from PIL import Image  # type: ignore

        with Image.open(png_path) as im:
            size_px = list(im.size)
    except Exception:
        pass

    return {
        "svg": str(svg_path),
        "png": str(png_path),
        "ok": True,
        "backend": backend,
        "bytes": png_path.stat().st_size,
        "dimensions": size_px,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Render SVG figure(s) to PNG previews.")
    parser.add_argument("inputs", nargs="+", help="Input SVG file(s) or directory")
    parser.add_argument("--out-dir", default=None, help="Directory for PNG outputs (defaults to same dir as SVG)")
    parser.add_argument("--scale", type=float, default=2.0, help="Render scale factor (default: 2.0)")
    args = parser.parse_args()

    svgs: list[Path] = []
    for item in args.inputs:
        p = Path(item)
        if p.is_dir():
            svgs.extend(sorted(p.glob("*.svg")))
        elif p.is_file():
            svgs.append(p)

    results = []
    for sp in svgs:
        out_png = (Path(args.out_dir) / f"{sp.stem}.png") if args.out_dir else sp.with_suffix(".png")
        results.append(render_one(sp, out_png, args.scale))

    all_ok = bool(results) and all(r.get("ok") for r in results)
    print(json.dumps({"ok": all_ok, "rendered": len(results), "results": results}, ensure_ascii=False, indent=2))
    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
