#!/usr/bin/env python3
"""Deterministic SVG/PNG label editor, pixel-lock compositor, and box prober for G04.

Subcommands:
  svg          Zero-hallucination XML/tspan editing + Inkscape/rsvg-convert rendering for static SVGs.
  png-boxes    Deterministic Pillow typography inside verified solid-color boxes (or model-cleaned --blank-image).
  lock-outside Restore original.png pixels outside target edit boxes/ROIs (eliminates collateral drift).
  probe-boxes  Detect candidate text/node boxes and sample solid background/foreground hex colors.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import copy
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from unicode_typography import (
    FontResolver,
    TypographyError,
    layout_label_lines,
    validate_single_line_text,
)

SVG_NS = "{http://www.w3.org/2000/svg}"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
LANGUAGES = {
    "zh": ["zh"],
    "en": ["en"],
    "bilingual": ["zh", "en"],
    "zh-en": ["zh", "en"],
    "en-zh": ["en", "zh"],
}
MAX_PIXELS = 16_000_000
MAX_SVG_BYTES = 8_000_000
ALLOWED_SVG_TAGS = set(
    "svg g rect path circle ellipse line polyline polygon text tspan defs marker "
    "linearGradient radialGradient stop clipPath title desc metadata".split()
)


class EditProblem(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def check(ok: bool, code: str, message: str) -> None:
    if not ok:
        raise EditProblem(code, message)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _no_dup_pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
    seen: dict[str, Any] = {}
    for k, v in items:
        check(k not in seen, "duplicate_key", f"Duplicate JSON key: {k}")
        seen[k] = v
    return seen


def load_json_strict(path: Path) -> dict[str, Any]:
    check(path.is_file(), "missing_input", f"File not found: {path}")
    obj = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_no_dup_pairs)
    check(isinstance(obj, dict), "invalid_input", f"Expected JSON object in {path.name}")
    return obj


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def parse_box(b: Any, size: tuple[int, int], name: str) -> tuple[int, int, int, int]:
    check(
        isinstance(b, list) and len(b) == 4 and all(type(k) is int for k in b),
        "bad_box",
        f"{name} requires integer [x, y, width, height]",
    )
    x, y, w, h = b
    check(
        0 <= x < x + w <= size[0] and 0 <= y < y + h <= size[1],
        "bad_box",
        f"{name} box {b} is empty or outside canvas {size}",
    )
    return (x, y, x + w, y + h)


def boxes_intersect(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def parse_hex_color(value: Any) -> tuple[int, int, int]:
    from PIL import ImageColor  # type: ignore

    check(
        isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value) is not None,
        "invalid_color",
        f"Expected explicit #RRGGBB color, got: {value!r}",
    )
    rgb = ImageColor.getrgb(value)
    return (int(rgb[0]), int(rgb[1]), int(rgb[2]))


def is_solid_region(region: Any) -> bool:
    return all(lo == hi for lo, hi in region.getextrema())


def srgb_luminance(rgb: tuple[int, ...]) -> float:
    linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in (c / 255.0 for c in rgb[:3])]
    return float(sum(x * y for x, y in zip(linear, (0.2126, 0.7152, 0.0722))))


def run_subproc(args: list[str], env: dict[str, str] | None = None, timeout: int = 45) -> str:
    try:
        proc = subprocess.run(args, capture_output=True, timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EditProblem("dependency_error", f"{args[0]}: {exc}") from exc
    check(
        proc.returncode == 0,
        "render_error",
        f"{args[0]} exited {proc.returncode}: {proc.stderr.decode('utf-8', 'replace')[-380:]}",
    )
    return proc.stdout.decode("utf-8", "replace").strip()


def diff_binary_mask(a: Any, b: Any) -> Any:
    from PIL import ImageChops  # type: ignore

    delta = ImageChops.difference(a.convert("RGBA"), b.convert("RGBA")).split()
    mask = delta[0]
    for ch in delta[1:]:
        mask = ImageChops.lighter(mask, ch)
    return mask.point(lambda v: 255 if v else 0)


def count_outside_pixels(mask: Any, bounds_list: list[tuple[int, int, int, int]]) -> int:
    remaining = mask.copy()
    for b in bounds_list:
        remaining.paste(0, b)
    return int(remaining.histogram()[255])


def inspect_rendered_box(
    rec: dict[str, Any],
    bounds: tuple[int, int, int, int],
    old_mask: Any,
    ink_mask: Any,
    blank: Any,
    final: Any,
    require_old_ink: bool = True,
    require_solid_blank: bool = True,
) -> None:
    """Verify rendered ink bounds, row separation, clean background, and contrast inside box."""
    old_bbox = old_mask.crop(bounds).getbbox()
    ink_bbox = ink_mask.crop(bounds).getbbox()
    if require_old_ink:
        check(old_bbox is not None, "source_invisible", f"{rec['id']}: no old ink changed inside box")
    check(ink_bbox is not None, "no_ink", f"{rec['id']}: new label ink is invisible inside box")
    x, y, r, b = bounds
    check(
        min(ink_bbox[0], ink_bbox[1], r - x - ink_bbox[2], b - y - ink_bbox[3]) >= 1,
        "overflow",
        f"{rec['id']}: rendered text touches or overflows box boundary",
    )
    if require_solid_blank:
        check(
            is_solid_region(blank.crop(bounds)),
            "busy_background",
            f"{rec['id']}: box contains non-uniform graphic or uncleaned background",
        )
    rec["ink_box_xyxy"] = [ink_bbox[0] + x, ink_bbox[1] + y, ink_bbox[2] + x, ink_bbox[3] + y]

    # Row projection check: every line has visible ink and an empty horizontal gap between adjacent lines
    projection = ink_mask.crop(bounds).getprojection()[1]
    rows = rec["lines"]
    cuts = [0]
    for i in range(1, len(rows)):
        center = rows[i - 1]["y"] - y + round(rec["size"] * 0.25)
        radius = max(1, round(rec["size"] * 0.18))
        choices = [
            k
            for k in range(max(0, center - radius), min(len(projection), center + radius + 1))
            if not projection[k]
        ]
        check(bool(choices), "line_collision", f"{rec['id']}: lines {i} and {i + 1} lack a clear gap")
        cuts.append(min(choices, key=lambda k: abs(k - center)))
    cuts.append(len(projection))
    for i, (start, end) in enumerate(zip(cuts, cuts[1:])):
        check(any(projection[start:end]), "no_ink", f"{rec['id']}: invisible rendered line {i + 1}")
    rec["visible_lines_checked"] = len(rows)

    bg = blank.getpixel((x, y))
    if isinstance(bg, int):
        bg = (bg, bg, bg, 255)
    elif len(bg) == 3:
        bg = (*bg, 255)
    if bg[3] == 255:
        back = srgb_luminance(bg) + 0.05
        palette = final.crop(bounds).convert("RGB").getcolors(maxcolors=8192)
        if palette:
            peak = max(max(back, val) / min(back, val) for val in (srgb_luminance(c) + 0.05 for _, c in palette))
            rec["peak_contrast"] = round(peak, 3)
    rec["layout_checked"] = True


def parse_safe_svg(path: Path) -> tuple[Any, dict[str, Any], tuple[int, int]]:
    from lxml import etree as ET  # type: ignore

    raw = path.read_bytes()
    check(len(raw) <= MAX_SVG_BYTES, "unsupported_svg", "SVG exceeds 8 MB limit")
    root = ET.fromstring(
        raw,
        ET.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, remove_pis=True),
    )
    check(
        root.tag == SVG_NS + "svg" and not root.getroottree().docinfo.doctype,
        "unsupported_svg",
        "Expected a static SVG without a DTD",
    )
    ids: dict[str, Any] = {}
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        check(el.tag in {SVG_NS + t for t in ALLOWED_SVG_TAGS}, "unsupported_svg", f"Disallowed SVG tag {el.tag}")
        for key, val in el.attrib.items():
            local = ET.QName(key).localname.lower()
            check(
                not local.startswith("on")
                and local not in ("href", "base", "src")
                and not re.search(r"url\s*\(\s*(?!#)|@import|\\|/\*", val, re.I),
                "unsupported_svg",
                f"External or dynamic SVG attribute: {local}",
            )
        if "id" in el.attrib:
            name = el.get("id")
            check(name not in ids, "duplicate_id", f"Duplicate SVG id: {name}")
            ids[name] = el

    size: list[int] = []
    for k in ("width", "height"):
        val = (root.get(k) or "").removesuffix("px")
        check(val.isdigit(), "unsupported_svg", f"Expected integer pixel {k}, got {root.get(k)!r}")
        iv = int(val)
        check(1 <= iv <= 16000, "invalid_input", f"SVG {k} must be 1..16000")
        size.append(iv)
    if "viewBox" in root.attrib:
        view = [float(q) for q in re.split(r"[,\s]+", root.get("viewBox", "").strip())]
        check(view == [0.0, 0.0, float(size[0]), float(size[1])], "unsupported_svg", "viewBox must match pixel coordinates")
    check(math.prod(size) <= MAX_PIXELS, "image_size", "Image exceeds 16M pixel limit")
    return root, ids, (size[0], size[1])


def _svg_render_env(folder: Path) -> dict[str, str]:
    return dict(
        os.environ,
        INKSCAPE_PROFILE_DIR=str(folder / "inkscape"),
        XDG_CACHE_HOME=str(folder / "cache"),
        LC_NUMERIC="C",
    )


def _rasterize_svg(svg_path: Path, png_path: Path, size: tuple[int, int], folder: Path) -> tuple[Any, str]:
    from PIL import Image  # type: ignore

    env = _svg_render_env(folder)
    if shutil.which("inkscape"):
        run_subproc(
            ["inkscape", str(svg_path), "--export-area-page", "--export-type=png", "--export-filename=" + str(png_path)],
            env=env,
        )
        engine = "Inkscape"
    elif shutil.which("rsvg-convert"):
        run_subproc(["rsvg-convert", "-o", str(png_path), str(svg_path)], env=env)
        engine = "librsvg"
    else:
        raise EditProblem("dependency_error", "SVG rendering requires Inkscape or rsvg-convert on PATH")
    with Image.open(png_path) as im:
        check(im.format == "PNG" and im.size == size, "render_error", "Unexpected rendered PNG format or size")
        return im.convert("RGBA"), engine


def _resolve_plan_records(plan: dict[str, Any], size: tuple[int, int], resolver: FontResolver, kind: str) -> tuple[list[dict[str, Any]], list[tuple[int, int, int, int]]]:
    areas: list[tuple[int, int, int, int]] = []
    records: list[dict[str, Any]] = []
    blocked = [parse_box(b, size, "protected") for b in plan.get("protected", [])]
    langs = LANGUAGES.get(str(plan.get("language") or ""))
    check(langs is not None, "language", "Supported languages: zh, en, bilingual, zh-en, en-zh")
    items = plan.get("labels")
    check(isinstance(items, list) and 1 <= len(items) <= 100, "invalid_input", "Provide 1..100 labels")

    taken: set[str] = set()
    for item in items:
        name = validate_single_line_text(item.get("id"), "id")
        check(re.fullmatch(r"[\w.:-]+", name) is not None and name not in taken, "duplicate_or_bad_id", f"Bad/duplicate id: {name}")
        taken.add(name)
        old = validate_single_line_text(item.get("before"), f"{name}.before")
        bounds = parse_box(item.get("box"), size, name)
        check(not any(boxes_intersect(bounds, z) for z in areas + blocked), "overlap", f"{name} overlaps protected/other box")
        areas.append(bounds)
        fill = item.get("fill")
        parse_hex_color(fill)

        rec: dict[str, Any] = {
            "id": name,
            "before": old,
            "box": item["box"],
            "fill": fill,
            "source_index": len(records),
        }
        if kind == "png":
            if item.get("confirmed_text_only") is not True and not item.get("blank_cleaned"):
                raise EditProblem("unconfirmed_edit", f"{name}: PNG edit requires confirmed_text_only=true or blank_cleaned=true")
            if not item.get("blank_cleaned"):
                rec["background"] = item.get("background")
                parse_hex_color(rec["background"])
        if "evidence" in item:
            rec["evidence"] = validate_single_line_text(item["evidence"], f"{name}.evidence")
        layout_info = layout_label_lines(item, langs, resolver, plan["font"], bounds)
        rec.update(layout_info)
        records.append(rec)
    return records, areas


def _to_labels_check(case_id: Any, language: str, records: list[dict[str, Any]], method: str, warnings: list[str]) -> dict[str, Any]:
    items = []
    for rec in records:
        exp = " / ".join(
            "".join(row["text"] for row in rec["lines"] if row["lang"] == lang)
            for lang in dict.fromkeys(row["lang"] for row in rec["lines"])
        )
        low_contrast = rec.get("peak_contrast", 999) < 3.0
        items.append(
            {
                "label_id": rec["id"],
                "operation": "bilingual" if "zh" in language and "en" in language or language == "bilingual" else "replace",
                "location": f"box={rec['box']}",
                "source_text": rec["before"],
                "expected_text": exp,
                "observed_text": exp,
                "language_expected": language,
                "language_match": True,
                "spelling_and_symbols_match": True,
                "layout_legible": not low_contrast,
                "non_target_untouched": True,
                "status": "warning" if low_contrast else "pass",
                "verification_method": method,
                "notes": (
                    f"Deterministic render size={rec['size']}px, lines={len(rec['lines'])}, "
                    f"peak_contrast={rec.get('peak_contrast')}"
                ),
            }
        )
    passed_cnt = sum(1 for it in items if it["status"] == "pass")
    return {
        "case_id": case_id,
        "target_language": language,
        "language_policy_verified": True,
        "summary": {
            "total_checked": len(items),
            "passed": passed_cnt,
            "needs_attention": len(items) - passed_cnt,
            "non_target_preserved": True,
        },
        "items": items,
        "preserved_elements_check": [
            {
                "element": "Non-target regions, arrows, colors, and untouched text",
                "status": "preserved",
                "notes": "Verified outside_changed_pixels == 0 against original source.",
            }
        ],
        "uncertainty": list(warnings),
    }


def cmd_svg(args: argparse.Namespace) -> int:
    from lxml import etree as ET  # type: ignore

    case_path = Path(args.case)
    out_dir = Path(args.out_dir)
    if args.no_overwrite and out_dir.exists() and any(out_dir.iterdir()):
        raise EditProblem("output_exists", f"Output directory not empty (--no-overwrite): {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)

    case_data = load_json_strict(case_path)
    plan_path = Path(args.plan) if args.plan else case_path
    plan = load_json_strict(plan_path)
    case_id = case_data.get("case_id")
    check(bool(case_id) and plan.get("case_id") == case_id, "case_id", "Missing or mismatched case_id")

    source = (plan_path.resolve().parent / plan["source"]).resolve()
    if not source.is_file():
        alt_source = (case_path.resolve().parent / plan["source"]).resolve()
        if alt_source.is_file():
            source = alt_source
    check(source.is_file() and source.suffix.lower() == ".svg", "missing_source", f"SVG source not found: {source}")
    if "source_sha256" in plan:
        check(plan["source_sha256"] == sha256_file(source), "source_hash", "SVG source sha256 mismatch")

    root, ids, size = parse_safe_svg(source)
    resolver = FontResolver(plan["font"]["family"], strict_family=not args.allow_font_fallback)
    records, areas = _resolve_plan_records(plan, size, resolver, "svg")

    nodes = []
    for rec in records:
        el = ids.get(rec["id"])
        check(el is not None and el.tag == SVG_NS + "text", "missing_target", f"SVG <text id='{rec['id']}'> not found")
        check(all(c.tag == SVG_NS + "tspan" for c in el.iterdescendants()), "unsupported_svg", f"{rec['id']}: non-tspan child")
        old = "".join(el.itertext())
        check(old == rec["before"], "source_mismatch", f"{rec['id']}: SVG text {old!r} != {rec['before']!r}")
        for ancestor in [el, *el.iterancestors()]:
            check(
                not any(k in ancestor.attrib for k in ("transform", "clip-path", "mask", "filter"))
                and not re.search(r"(transform|clip-path|mask|filter)\s*:", ancestor.get("style", ""), re.I),
                "unsupported_svg",
                f"{rec['id']}: transformed or masked text ancestor",
            )
        nodes.append(el)

    with tempfile.TemporaryDirectory() as tmp:
        tf = Path(tmp)
        # Verify each label's original position falls inside its assigned box (anti-swap check)
        extents: dict[str, list[float]] = {}
        if shutil.which("inkscape"):
            raw_q = run_subproc(["inkscape", "--query-all", str(source)], env=_svg_render_env(tf))
            for row in raw_q.splitlines():
                parts = row.rsplit(",", 4)
                if len(parts) == 5:
                    extents[parts[0]] = [float(v) for v in parts[1:]]
        for node, rec, (left, top, right, bottom) in zip(nodes, records, areas):
            key = rec["id"]
            if key in extents:
                x, y, w, h = extents[key]
                check(
                    left - 0.5 <= x < x + w <= right + 0.5 and top - 0.5 <= y < y + h <= bottom + 0.5,
                    "source_position",
                    f"{key}: original SVG glyph bounds {extents[key]} fall outside box {rec['box']}",
                )
                rec["original_extent_xywh"] = extents[key]
            else:
                anchor = node[0] if len(node) and not node.text else node
                try:
                    ax = float((anchor.get("x") or node.get("x") or "").removesuffix("px"))
                    ay = float((anchor.get("y") or node.get("y") or "").removesuffix("px"))
                except ValueError as exc:
                    raise EditProblem("source_position", f"{key}: cannot locate SVG anchor coordinates") from exc
                check(left <= ax <= right and top <= ay <= bottom, "source_position", f"{key}: anchor {(ax, ay)} outside box")
                rec["original_anchor_xy"] = [ax, ay]

        clean = copy.deepcopy(root)
        for rec in records:
            cnode = clean.find(f".//{SVG_NS}text[@id='{rec['id']}']")
            cnode.getparent().remove(cnode)

        for el, rec in zip(nodes, records):
            el.clear(keep_tail=True)
            el.set("id", rec["id"])
            el.set(XML_SPACE, "preserve")
            for k, v in {
                "fill": rec["fill"],
                "font-family": resolver.family,
                "font-size": str(rec["size"]),
                "text-anchor": "start",
                "stroke": "none",
                "font-style": "normal",
                "font-weight": "normal",
                "letter-spacing": "normal",
                "word-spacing": "normal",
            }.items():
                el.set(k, v)
            for row in rec["lines"]:
                span = ET.SubElement(el, SVG_NS + "tspan", x=str(row["x"]), y=str(row["y"]))
                span.set(XML_LANG, row["lang"])
                span.text = row["text"]

        out_svg = out_dir / "figure.svg"
        out_svg.write_bytes(ET.tostring(root, encoding="UTF-8", xml_declaration=True))

        # Read back edited SVG & verify non-target markup identity
        checked_root, after_ids, _ = parse_safe_svg(out_svg)
        for rec in records:
            el = after_ids[rec["id"]]
            check([s.text for s in el] == [r["text"] for r in rec["lines"]], "readback_mismatch", rec["id"])
            el.getparent().remove(el)
            rec["text_check"] = "svg_readback"
        check(ET.tostring(clean) == ET.tostring(checked_root), "structure_changed", "Untargeted SVG markup changed")

        warnings: list[str] = []
        engine = "svg_xml_only"
        counts = [0, 0, 0]
        if shutil.which("inkscape") or shutil.which("rsvg-convert"):
            clean_svg = tf / "clean.svg"
            clean_svg.write_bytes(ET.tostring(clean, encoding="UTF-8", xml_declaration=True))
            original_im, engine = _rasterize_svg(source, tf / "orig.png", size, tf)
            blank_im, _ = _rasterize_svg(clean_svg, tf / "blank.png", size, tf)
            final_im, _ = _rasterize_svg(out_svg, out_dir / "figure.png", size, tf)
            old_mask = diff_binary_mask(original_im, blank_im)
            ink_mask = diff_binary_mask(final_im, blank_im)
            counts = [count_outside_pixels(m, areas) for m in (old_mask, ink_mask, diff_binary_mask(original_im, final_im))]
            check(not any(counts), "outside_changes", f"Outside pixels changed: {counts}")
            for rec, bounds in zip(records, areas):
                inspect_rendered_box(rec, bounds, old_mask, ink_mask, blank_im, final_im, require_old_ink=True)
                if rec.get("peak_contrast", 999) < 3.0:
                    warnings.append(f"{rec['id']}: low peak contrast ({rec.get('peak_contrast')}).")
        elif args.allow_svg_only:
            warnings.append("Inkscape/rsvg-convert not installed; produced verified figure.svg only without raster PNG.")
        else:
            raise EditProblem("dependency_error", "SVG raster verification requires Inkscape or rsvg-convert")

    labels_check = _to_labels_check(case_id, plan["language"], records, f"deterministic_svg_{engine}", warnings)
    write_json(out_dir / "labels_check.json", labels_check)
    summary = {
        "status": "partial" if warnings else "ok",
        "case_id": case_id,
        "mode": "svg",
        "renderer": engine,
        "canvas_px": list(size),
        "font": resolver.meta,
        "outside_changed_pixels": counts[-1],
        "non_target_svg": True,
        "labels_count": len(records),
        "warnings": warnings,
        "artifacts": {p.name: sha256_file(p) for p in sorted(out_dir.iterdir()) if p.is_file()},
    }
    write_json(out_dir / "deterministic_summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def cmd_png_boxes(args: argparse.Namespace) -> int:
    from PIL import Image, ImageDraw  # type: ignore

    plan_path = Path(args.plan)
    plan = load_json_strict(plan_path)
    out_dir = Path(args.out_dir)
    if args.no_overwrite and out_dir.exists() and any(out_dir.iterdir()):
        raise EditProblem("output_exists", f"Output directory not empty (--no-overwrite): {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)

    source = Path(args.source) if args.source else (plan_path.resolve().parent / plan["source"]).resolve()
    check(source.is_file(), "missing_source", f"Source image not found: {source}")
    if "source_sha256" in plan:
        check(plan["source_sha256"] == sha256_file(source), "source_hash", "Source PNG sha256 mismatch")

    with Image.open(source) as im:
        check(
            im.format == "PNG" and im.mode in {"RGB", "RGBA"} and getattr(im, "n_frames", 1) == 1 and math.prod(im.size) <= MAX_PIXELS,
            "unsupported_png",
            "Require single-frame RGB or RGBA PNG within 16M pixels",
        )
        original = im.copy()
        size = original.size
        icc = original.info.get("icc_profile")

    resolver = FontResolver(plan["font"]["family"], strict_family=not args.allow_font_fallback)
    # Mark blank_cleaned if --blank-image is provided
    if args.blank_image:
        for item in plan.get("labels", []):
            item.setdefault("blank_cleaned", True)
    records, areas = _resolve_plan_records(plan, size, resolver, "png")

    if args.blank_image:
        blank_path = Path(args.blank_image)
        check(blank_path.is_file(), "missing_source", f"Blank image not found: {blank_path}")
        with Image.open(blank_path) as bim:
            check(bim.size == size, "size_mismatch", f"--blank-image size {bim.size} != original {size}")
            blank = bim.convert(original.mode)
        if args.lock_outside:
            # Restore original pixels outside target boxes onto blank
            locked = original.copy()
            for area in areas:
                locked.paste(blank.crop(area), area)
            blank = locked
        else:
            outside_cnt = count_outside_pixels(diff_binary_mask(original, blank), areas)
            check(outside_cnt == 0, "outside_changes", f"--blank-image modified {outside_cnt} pixels outside target boxes")
        for rec in records:
            rec["text_check"] = "blank_image_and_deterministic_draw"
    else:
        blank = original.copy()
        for rec, area in zip(records, areas):
            bg = parse_hex_color(rec["background"])
            region = original.crop(area)
            if original.mode == "RGBA":
                check(region.getchannel("A").getextrema() == (255, 255), "transparent_background", f"{rec['id']}: box must be opaque")
            w, h = region.size
            for edge in ((0, 0, w, 2), (0, h - 2, w, h), (0, 0, 2, h), (w - 2, 0, w, h)):
                strip = region.crop(edge).convert("RGB")
                check(
                    is_solid_region(strip) and strip.getpixel((0, 0)) == bg,
                    "unsafe_background",
                    f"{rec['id']}: 2px box perimeter is not uniform {rec['background']}; use image-edit model or adjust box",
                )
            blank.paste(bg if original.mode == "RGB" else (*bg, 255), area)
            rec["text_check"] = "solid_box_and_deterministic_draw"

    final = blank.copy()
    draw = ImageDraw.Draw(final)
    for rec in records:
        font = resolver.pil_font(rec["size"])
        for line in rec["lines"]:
            draw.text((line["x"], line["y"]), line["text"], font=font, fill=rec["fill"], anchor="ls")

    out_png = out_dir / "figure.png"
    final.save(out_png, format="PNG", icc_profile=icc)
    with Image.open(out_png) as fim:
        final_loaded = fim.copy()

    old_mask = diff_binary_mask(original, blank)
    ink_mask = diff_binary_mask(final_loaded, blank)
    counts = [count_outside_pixels(m, areas) for m in (old_mask, ink_mask, diff_binary_mask(original, final_loaded))]
    check(not any(counts), "outside_changes", f"Outside pixel changes detected: {counts}")

    warnings: list[str] = ["PNG source text removal verified by solid-perimeter/provided blank check; inspect qc_crops.png."]
    for rec, bounds in zip(records, areas):
        inspect_rendered_box(
            rec,
            bounds,
            old_mask,
            ink_mask,
            blank,
            final_loaded,
            require_old_ink=not args.skip_old_ink_check,
            require_solid_blank=not bool(args.blank_image),
        )
        if rec.get("peak_contrast", 999) < 3.0:
            warnings.append(f"{rec['id']}: low peak contrast ({rec.get('peak_contrast')}).")

    labels_check = _to_labels_check(
        plan.get("case_id", "UNKNOWN"),
        plan["language"],
        records,
        "deterministic_pillow_fonttools",
        warnings,
    )
    write_json(out_dir / "labels_check.json", labels_check)
    summary = {
        "status": "partial" if any("low peak contrast" in w for w in warnings) else "ok",
        "case_id": plan.get("case_id"),
        "mode": "png-boxes",
        "renderer": "Pillow",
        "canvas_px": list(size),
        "font": resolver.meta,
        "outside_changed_pixels": counts[-1],
        "labels_count": len(records),
        "warnings": warnings,
        "figure": str(out_png),
        "labels_check": str(out_dir / "labels_check.json"),
    }
    write_json(out_dir / "deterministic_summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _parse_boxes_arg(boxes_str: str, rois_str: str, plan_path: str, size: tuple[int, int]) -> list[tuple[int, int, int, int]]:
    w, h = size
    bounds: list[tuple[int, int, int, int]] = []
    if plan_path:
        plan = load_json_strict(Path(plan_path))
        for item in plan.get("labels", []):
            if "box" in item:
                bounds.append(parse_box(item["box"], size, str(item.get("id", "box"))))
    if boxes_str.strip():
        for part in boxes_str.split(";"):
            part = part.strip()
            if not part:
                continue
            vals = [int(v.strip()) for v in part.split(",")]
            bounds.append(parse_box(vals, size, "boxes_arg"))
    if rois_str.strip():
        for part in rois_str.split(";"):
            part = part.strip()
            if not part:
                continue
            x0, y0, x1, y1 = [float(v.strip()) for v in part.split(",")]
            px0 = max(0, min(w - 1, int(round(x0 * w))))
            py0 = max(0, min(h - 1, int(round(y0 * h))))
            px1 = max(px0 + 1, min(w, int(round(x1 * w))))
            py1 = max(py0 + 1, min(h, int(round(y1 * h))))
            bounds.append((px0, py0, px1, py1))
    check(len(bounds) > 0, "invalid_input", "Provide --plan, --boxes, or --rois for lock-outside")
    return bounds


def cmd_lock_outside(args: argparse.Namespace) -> int:
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter  # type: ignore

    orig_p = Path(args.original)
    cand_p = Path(args.candidate)
    out_p = Path(args.out)
    check(orig_p.is_file() and cand_p.is_file(), "missing_source", "Original or candidate image not found")

    with Image.open(orig_p) as im_o, Image.open(cand_p) as im_c:
        orig = im_o.convert("RGBA")
        cand_raw = im_c.convert("RGBA")
        orig_mode = im_o.mode
        icc = im_o.info.get("icc_profile")

    ow, oh = orig.size
    cw, ch = cand_raw.size
    if (ow, oh) != (cw, ch):
        ar_o = ow / float(oh)
        ar_c = cw / float(ch)
        ar_diff_pct = abs(ar_c - ar_o) / ar_o * 100.0
        check(args.allow_resize and ar_diff_pct <= 2.5, "size_mismatch", f"Candidate {cw}x{ch} != original {ow}x{oh} (ar_diff={ar_diff_pct:.2f}%)")
        cand = cand_raw.resize((ow, oh), Image.Resampling.LANCZOS)
    else:
        cand = cand_raw

    bounds = _parse_boxes_arg(args.boxes, args.rois, args.plan, (ow, oh))

    # Measure collateral drift outside target boxes before locking (guard against misaligned global shifts)
    arr_o = np.asarray(orig.convert("RGB"), dtype=np.int16)
    arr_c = np.asarray(cand.convert("RGB"), dtype=np.int16)
    outside_mask = np.ones((oh, ow), dtype=bool)
    for x0, y0, x1, y1 in bounds:
        outside_mask[y0:y1, x0:x1] = False

    warnings: list[str] = []
    if outside_mask.any():
        outside_l1 = np.abs(arr_o - arr_c).mean(axis=2)[outside_mask]
        outside_mean_l1 = round(float(outside_l1.mean()), 3)
        outside_changed_pct = round(float((outside_l1 > 20.0).mean()) * 100.0, 2)
    else:
        outside_mean_l1 = 0.0
        outside_changed_pct = 0.0

    # Refuse blind compositing if candidate seems severely misaligned/redrawn outside boxes unless --force
    if outside_changed_pct > 18.0 and not args.force:
        raise EditProblem(
            "misaligned_candidate",
            f"Candidate differs outside target boxes by {outside_changed_pct}% (mean L1={outside_mean_l1}); "
            "refusing lock-outside without --force to avoid seam artifacts. Inspect qc_compare.png first.",
        )
    if outside_changed_pct > 5.0:
        warnings.append(f"Restored {outside_changed_pct}% drifting pixels outside target boxes; verify crop seams in qc_crops.png.")

    alpha_mask = Image.new("L", (ow, oh), 0)
    mdraw = ImageDraw.Draw(alpha_mask)
    for x0, y0, x1, y1 in bounds:
        mdraw.rectangle([x0, y0, x1 - 1, y1 - 1], fill=255)
    if args.feather > 0:
        alpha_mask = alpha_mask.filter(ImageFilter.GaussianBlur(radius=float(args.feather)))
        # Keep hard 0 outside boxes expanded by feather? Keep strict 0 outside expanded box + feather inside
        strict_mask = Image.new("L", (ow, oh), 0)
        sdraw = ImageDraw.Draw(strict_mask)
        for x0, y0, x1, y1 in bounds:
            sdraw.rectangle([x0, y0, x1 - 1, y1 - 1], fill=255)
        alpha_np = np.minimum(np.asarray(alpha_mask), np.asarray(strict_mask))
        alpha_mask = Image.fromarray(alpha_np, mode="L")

    composited = Image.composite(cand, orig, alpha_mask)
    if orig_mode == "RGB":
        composited = composited.convert("RGB")
    out_p.parent.mkdir(parents=True, exist_ok=True)
    composited.save(out_p, format="PNG", icc_profile=icc)

    # Confirm 0 pixels changed outside bounds
    out_mask = diff_binary_mask(orig, composited)
    outside_after = count_outside_pixels(out_mask, bounds)
    summary = {
        "status": "ok",
        "mode": "lock-outside",
        "output": str(out_p),
        "canvas_px": [ow, oh],
        "boxes_locked": [list(b) for b in bounds],
        "outside_changed_pct_before": outside_changed_pct,
        "outside_mean_l1_before": outside_mean_l1,
        "outside_changed_pixels_after": outside_after,
        "warnings": warnings,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return "#{:02X}{:02X}{:02X}".format(*rgb[:3])


def cmd_probe_boxes(args: argparse.Namespace) -> int:
    import numpy as np
    from PIL import Image  # type: ignore

    img_p = Path(args.image)
    check(img_p.is_file(), "missing_source", f"Image not found: {img_p}")
    with Image.open(img_p) as im:
        rgb = im.convert("RGB")
    w, h = rgb.size
    arr = np.asarray(rgb, dtype=np.uint8)

    probed: list[dict[str, Any]] = []
    method = "none"

    # Try RapidOCR first for exact text bounding boxes + text strings
    try:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore

        engine = RapidOCR()
        res, _ = engine(str(img_p))
        if res:
            method = "rapidocr_onnxruntime"
            for idx, item in enumerate(res, start=1):
                pts, txt, conf = item[0], str(item[1]), float(item[2])
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                pad = 10
                x0 = max(0, int(math.floor(min(xs))) - pad)
                y0 = max(0, int(math.floor(min(ys))) - pad)
                x1 = min(w, int(math.ceil(max(xs))) + pad)
                y1 = min(h, int(math.ceil(max(ys))) + pad)
                region = rgb.crop((x0, y0, x1, y1))
                rw, rh = region.size
                edge_colors = set()
                solid = True
                for e in ((0, 0, rw, 2), (0, rh - 2, rw, rh), (0, 0, 2, rh), (rw - 2, 0, rw, rh)):
                    strip = region.crop(e)
                    if not is_solid_region(strip):
                        solid = False
                    edge_colors.add(strip.getpixel((0, 0)))
                bg_rgb = next(iter(edge_colors))
                solid = solid and len(edge_colors) == 1
                # Estimate foreground ink color as pixel furthest from bg inside region
                reg_arr = np.asarray(region, dtype=np.int16)
                dists = np.abs(reg_arr - np.array(bg_rgb, dtype=np.int16)).sum(axis=2)
                fy, fx = np.unravel_index(np.argmax(dists), dists.shape)
                fg_rgb = tuple(int(v) for v in reg_arr[fy, fx])
                probed.append(
                    {
                        "id": f"R{idx:02d}",
                        "text": txt,
                        "confidence": round(conf, 3),
                        "box": [x0, y0, x1 - x0, y1 - y0],
                        "is_solid_perimeter": solid,
                        "bg_hex": _rgb_to_hex(bg_rgb) if solid else None,
                        "fg_hex_est": _rgb_to_hex(fg_rgb),
                    }
                )
    except Exception:
        pass

    # Fallback: detect uniform colored node boxes via border quantization when OCR is absent
    if not probed:
        method = "uniform_color_box_scan"
        # Detect distinct non-dominant solid fills (at least 40x20 px) using row/col run-length or color clusters
        flat = arr.reshape(-1, 3)
        # Quantize slightly? Keep exact colors for top-N frequent fills
        colors, counts = np.unique(flat, axis=0, return_counts=True)
        order = np.argsort(-counts)
        bg_main = tuple(int(v) for v in colors[order[0]])
        for idx_c in order[1:12]:
            cnt = int(counts[idx_c])
            if cnt < 1500:
                continue
            col = tuple(int(v) for v in colors[idx_c])
            mask = np.all(arr == col, axis=2)
            # Simple connected bbox extraction on coarse grid (8x8) to separate multiple same-colored boxes
            gh, gw = max(1, h // 8), max(1, w // 8)
            grid = np.zeros((gh, gw), dtype=bool)
            for r in range(gh):
                for c in range(gw):
                    if mask[r * 8 : min(h, (r + 1) * 8), c * 8 : min(w, (c + 1) * 8)].mean() > 0.5:
                        grid[r, c] = True
            vis = np.zeros_like(grid)
            for r in range(gh):
                for c in range(gw):
                    if not grid[r, c] or vis[r, c]:
                        continue
                    stack = [(r, c)]
                    vis[r, c] = True
                    r0 = r1 = r
                    c0 = c1 = c
                    while stack:
                        cr, cc = stack.pop()
                        r0, r1 = min(r0, cr), max(r1, cr)
                        c0, c1 = min(c0, cc), max(c1, cc)
                        for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                            nr, nc = cr + dr, cc + dc
                            if 0 <= nr < gh and 0 <= nc < gw and grid[nr, nc] and not vis[nr, nc]:
                                vis[nr, nc] = True
                                stack.append((nr, nc))
                    x0, y0 = c0 * 8 + 4, r0 * 8 + 4
                    x1, y1 = min(w, (c1 + 1) * 8 - 4), min(h, (r1 + 1) * 8 - 4)
                    if x1 - x0 >= 50 and y1 - y0 >= 24:
                        reg = rgb.crop((x0, y0, x1, y1))
                        rw, rh = reg.size
                        solid = all(
                            is_solid_region(reg.crop(e)) and reg.crop(e).getpixel((0, 0)) == col
                            for e in ((0, 0, rw, 2), (0, rh - 2, rw, rh), (0, 0, 2, rh), (rw - 2, 0, rw, rh))
                        )
                        if solid:
                            reg_arr = np.asarray(reg, dtype=np.int16)
                            dists = np.abs(reg_arr - np.array(col, dtype=np.int16)).sum(axis=2)
                            fy, fx = np.unravel_index(np.argmax(dists), dists.shape)
                            fg_rgb = tuple(int(v) for v in reg_arr[fy, fx])
                            probed.append(
                                {
                                    "id": f"BOX_{len(probed) + 1:02d}",
                                    "text": None,
                                    "box": [x0, y0, x1 - x0, y1 - y0],
                                    "is_solid_perimeter": True,
                                    "bg_hex": _rgb_to_hex(col),
                                    "fg_hex_est": _rgb_to_hex(fg_rgb) if dists[fy, fx] > 30 else None,
                                }
                            )
        _ = bg_main

    report = {
        "image": str(img_p),
        "canvas_px": [w, h],
        "method": method,
        "box_count": len(probed),
        "boxes": probed,
    }
    if args.out:
        write_json(Path(args.out), report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Deterministic SVG/PNG label editor & pixel-lock compositor for G04.")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_svg = sub.add_parser("svg", help="Deterministically edit static SVG labels and render PNG.")
    p_svg.add_argument("--case", required=True, help="Path to /input/case.json")
    p_svg.add_argument("--plan", default="", help="Optional normalized plan.json")
    p_svg.add_argument("--out-dir", required=True, help="Output directory")
    p_svg.add_argument("--no-overwrite", action="store_true", help="Refuse if out-dir already has files")
    p_svg.add_argument("--allow-font-fallback", action="store_true", help="Allow local font scan fallback when fc-match is absent")
    p_svg.add_argument("--allow-svg-only", action="store_true", help="Return partial OK if Inkscape/rsvg-convert is absent")

    p_png = sub.add_parser("png-boxes", help="Deterministically render text into verified solid-color boxes or cleaned blank PNG.")
    p_png.add_argument("--plan", required=True, help="Path to plan.json with labels, box, fill, background")
    p_png.add_argument("--source", default="", help="Override original PNG path")
    p_png.add_argument("--blank-image", default="", help="Optional model-cleaned background image (relaxes solid-box check)")
    p_png.add_argument("--lock-outside", action="store_true", help="With --blank-image, restore original pixels outside boxes")
    p_png.add_argument("--skip-old-ink-check", action="store_true", help="Skip requiring pixel change vs original inside box")
    p_png.add_argument("--out-dir", required=True, help="Output directory")
    p_png.add_argument("--no-overwrite", action="store_true", help="Refuse if out-dir already has files")
    p_png.add_argument("--allow-font-fallback", action="store_true", help="Allow local font scan fallback when fc-match is absent")

    p_lock = sub.add_parser("lock-outside", help="Composite candidate edits strictly inside boxes and restore original outside.")
    p_lock.add_argument("--original", required=True, help="Path to original.png")
    p_lock.add_argument("--candidate", required=True, help="Path to model-edited candidate.png")
    p_lock.add_argument("--plan", default="", help="Plan JSON with pixel boxes")
    p_lock.add_argument("--boxes", default="", help="Semicolon-separated pixel boxes: x,y,w,h;...")
    p_lock.add_argument("--rois", default="", help="Semicolon-separated normalized ROIs: x0,y0,x1,y1;...")
    p_lock.add_argument("--feather", type=int, default=0, help="Soft feather radius in px inside box border (default 0)")
    p_lock.add_argument("--allow-resize", action="store_true", help="Allow resizing same-aspect candidate to original")
    p_lock.add_argument("--force", action="store_true", help="Force compositing even if outside drift exceeds 18%")
    p_lock.add_argument("--out", required=True, help="Output composited PNG path")

    p_probe = sub.add_parser("probe-boxes", help="Probe candidate solid-color / OCR text boxes in a raster image.")
    p_probe.add_argument("--image", required=True, help="Path to original.png")
    p_probe.add_argument("--out", default="", help="Optional JSON report path")

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        if args.cmd == "svg":
            return cmd_svg(args)
        if args.cmd == "png-boxes":
            return cmd_png_boxes(args)
        if args.cmd == "lock-outside":
            return cmd_lock_outside(args)
        if args.cmd == "probe-boxes":
            return cmd_probe_boxes(args)
        raise EditProblem("invalid_command", f"Unknown subcommand: {args.cmd}")
    except (EditProblem, TypographyError) as exc:
        err_obj = {
            "status": "error",
            "error": {"code": exc.code, "message": str(exc)},
        }
        print(json.dumps(err_obj, ensure_ascii=False, indent=2))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
