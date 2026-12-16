#!/usr/bin/env python3
"""Non-blocking advisory auditor for unified scientific SVG series, configs, previews, and result.json."""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

# Import structural helpers from inspect_case in the same scripts directory
sys.path.insert(0, str(Path(__file__).resolve().parent))
import inspect_case as ic  # noqa: E402
import unify_series as us  # noqa: E402


def check_png_visual(png_path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {"path": str(png_path), "exists": png_path.is_file()}
    if not png_path.is_file():
        return info
    raw = png_path.read_bytes()
    info["bytes"] = len(raw)
    info["valid_png_header"] = raw[:8] == b"\x89PNG\r\n\x1a\n"
    if not info["valid_png_header"]:
        return info
    try:
        from PIL import Image  # type: ignore
    except ImportError:
        info["decode_status"] = "unavailable"
        return info

    try:
        with Image.open(png_path) as im:
            rgb = im.convert("RGB")
            info["dimensions"] = list(rgb.size)
            extrema = rgb.getextrema()
            # Flat/blank check: every channel min == max
            info["is_blank"] = all(lo == hi for lo, hi in extrema)
        info["decode_status"] = "ok"
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        info["decode_status"] = "failed"
        info["decode_error"] = str(exc)
    return info


def check_svg_geometry(svg_path: Path) -> list[str]:
    warnings: list[str] = []
    try:
        root = ET.parse(svg_path).getroot()
    except Exception as exc:
        return [f"{svg_path.name}: XML parse error: {exc}"]

    vx, vy, vw, vh = ic.parse_viewbox(root)
    parent_map = {ch: p for p in root.iter() for ch in p}

    def get_offset(el: ET.Element) -> tuple[float, float]:
        ox, oy = 0.0, 0.0
        cur: ET.Element | None = el
        while cur is not None:
            tx, ty = ic.parse_translate(cur.get("transform"))
            ox += tx
            oy += ty
            cur = parent_map.get(cur)
        return (ox, oy)

    def in_defs(el: ET.Element) -> bool:
        cur: ET.Element | None = el
        while cur is not None:
            if ic.local_tag(cur.tag) in ("defs", "symbol", "marker", "clipPath"):
                return True
            cur = parent_map.get(cur)
        return False

    text_boxes: list[tuple[str, float, float, float, float]] = []
    for el in root.iter():
        if in_defs(el):
            continue
        if ic.local_tag(el.tag) == "text":
            txt = ic.extract_text_content(el)
            if not txt:
                continue
            ox, oy = get_offset(el)
            x = ic.parse_float(el.get("x"), 0.0) + ox
            y = ic.parse_float(el.get("y"), 0.0) + oy
            fs = ic.parse_float(ic.get_visual_prop(el, "font-size"), 13.0)
            w = us.estimate_text_width(txt, fs)
            anchor = (ic.get_visual_prop(el, "text-anchor") or "start").lower()
            x0 = x - w / 2.0 if anchor == "middle" else (x - w if anchor == "end" else x)
            x1 = x0 + w
            y0 = y - fs * 0.85
            y1 = y + fs * 0.20
            if x0 < vx - 4 or x1 > vx + vw + 4 or y0 < vy - 4 or y1 > vy + vh + 4:
                warnings.append(f"{svg_path.name}: text '{txt[:28]}' may clip outside viewBox")
            text_boxes.append((txt, x0, y0, x1, y1))

    # Pairwise text overlap check
    for i in range(len(text_boxes)):
        t1, ax0, ay0, ax1, ay1 = text_boxes[i]
        for j in range(i + 1, len(text_boxes)):
            t2, bx0, by0, bx1, by1 = text_boxes[j]
            ix = min(ax1, bx1) - max(ax0, bx0)
            iy = min(ay1, by1) - max(ay0, by0)
            if ix > 3.0 and iy > 3.0:
                warnings.append(f"{svg_path.name}: possible text overlap between '{t1[:20]}' and '{t2[:20]}'")

    return warnings


def audit_result_contract(result_path: Path, case_path: Path | None) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    if not result_path.is_file():
        return ([f"Missing result.json at {result_path}"], warnings)
    try:
        res = json.loads(result_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return ([f"Invalid JSON in {result_path}: {exc}"], warnings)

    if not isinstance(res, dict):
        return (["result.json root must be a JSON object"], warnings)

    if not res.get("case_id"):
        errors.append("result.json missing non-empty 'case_id'")

    if case_path and case_path.is_file():
        case_data = json.loads(case_path.read_text(encoding="utf-8"))
        if case_data.get("case_id") and res.get("case_id") != case_data.get("case_id"):
            errors.append(f"case_id mismatch: result={res.get('case_id')} vs case={case_data.get('case_id')}")
        oc = case_data.get("output_contract")
        if isinstance(oc, dict):
            req_fields = oc.get("required_fields") or oc.get("fields") or oc.get("required")
            if isinstance(req_fields, list):
                for key in req_fields:
                    if isinstance(key, str) and key not in res:
                        errors.append(f"result.json missing output_contract required field: '{key}'")
            elif isinstance(req_fields, dict):
                for key in req_fields:
                    if key not in res:
                        errors.append(f"result.json missing output_contract required field: '{key}'")
            else:
                # If output_contract maps field names directly
                meta_keys = {"schema", "description", "format", "notes", "version", "required_files"}
                for key in oc:
                    if key not in meta_keys and key not in res:
                        warnings.append(f"output_contract key '{key}' not present at top level of result.json")

    return (errors, warnings)


def main() -> None:
    parser = argparse.ArgumentParser(description="Advisory auditor for unified scientific figure series.")
    parser.add_argument("--input-svgs", nargs="*", default=[], help="Original input series SVGs")
    parser.add_argument("--output-svgs", nargs="+", required=True, help="Unified output SVGs")
    parser.add_argument("--style-config", default=None, help="Path to unified style_config.json or style.json")
    parser.add_argument("--asset-mapping", default=None, help="Path to unified asset_mapping.json")
    parser.add_argument("--terms", default=None, help="Path to terms.csv (if provided by case)")
    parser.add_argument("--previews", nargs="*", default=[], help="Optional rendered PNG preview files")
    parser.add_argument("--result", default=None, help="Optional path to /app/output/result.json")
    parser.add_argument("--case", default=None, help="Optional path to /input/case.json")
    parser.add_argument("--out", default=None, help="Optional output audit JSON path")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero if any error is detected")
    args = parser.parse_args()

    errors: list[str] = []
    warnings: list[str] = []

    in_infos = {Path(p).name: ic.inspect_svg(Path(p)) for p in args.input_svgs if Path(p).is_file()}
    out_paths = [Path(p) for p in args.output_svgs]
    out_infos: list[dict[str, Any]] = []

    all_fonts: set[str] = set()
    all_strokes: set[float] = set()
    all_uses: list[str] = []
    all_out_texts: list[str] = []

    for op in out_paths:
        if not op.is_file():
            errors.append(f"Missing output SVG: {op}")
            continue
        info = ic.inspect_svg(op)
        out_infos.append(info)
        if not info.get("valid_xml"):
            errors.append(f"Invalid XML in output SVG {op.name}: {info.get('error')}")
            continue
        all_fonts.update(info.get("fonts_used") or [])
        all_strokes.update(info.get("stroke_widths_used") or [])
        all_uses.extend(info.get("uses_referenced") or [])
        all_out_texts.extend(info.get("texts") or [])

        # Geometry check
        warnings.extend(check_svg_geometry(op))

        # Parity check against matching input SVG
        if op.name in in_infos:
            inp = in_infos[op.name]
            if inp.get("node_count") != info.get("node_count"):
                errors.append(
                    f"{op.name}: node_count changed ({inp.get('node_count')} -> {info.get('node_count')})"
                )
            if inp.get("layout_orientation") != info.get("layout_orientation"):
                warnings.append(
                    f"{op.name}: layout_orientation shifted ({inp.get('layout_orientation')} -> {info.get('layout_orientation')})"
                )
            # Check numeric tokens preserved
            in_nums = set(re.findall(r"\b\d+(?:\.\d+)?\b", " ".join(inp.get("texts") or [])))
            out_nums = set(re.findall(r"\b\d+(?:\.\d+)?\b", " ".join(info.get("texts") or [])))
            missing_nums = sorted(in_nums - out_nums)
            if missing_nums:
                warnings.append(f"{op.name}: numeric tokens not found in output texts: {missing_nums}")

    # Cross-figure font consistency
    if len(all_fonts) > 1:
        warnings.append(f"Multiple font families detected across series: {sorted(all_fonts)}")

    # Style config check
    if args.style_config:
        sp = Path(args.style_config)
        if not sp.is_file():
            errors.append(f"Missing style config: {sp}")
        else:
            scfg = json.loads(sp.read_text(encoding="utf-8"))
            expected_ff = (scfg.get("typography") or {}).get("font_family") or scfg.get("font_family")
            if expected_ff and all_fonts and expected_ff not in all_fonts:
                warnings.append(f"Expected font_family '{expected_ff}' not found in output SVGs: {sorted(all_fonts)}")

    # Asset mapping check
    if args.asset_mapping:
        ap = Path(args.asset_mapping)
        if not ap.is_file():
            errors.append(f"Missing asset mapping: {ap}")
        else:
            acfg = json.loads(ap.read_text(encoding="utf-8"))
            if (acfg.get("assets") or {}) and not all_uses:
                warnings.append("Assets were declared in asset_mapping.json, but no <use> references appear in output SVGs")

    # Terms normalization check
    if args.terms and Path(args.terms).is_file():
        pairs, protected = us.load_terms(Path(args.terms))
        joined = "\n".join(all_out_texts)
        for src, dst in pairs:
            if src == dst:
                continue
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9\s\-/]*[A-Za-z0-9]", src) or re.fullmatch(r"[A-Za-z0-9]+", src):
                pat = re.compile(rf"(?<![A-Za-z0-9]){re.escape(src)}(?![A-Za-z0-9])", flags=re.IGNORECASE)
            else:
                pat = re.compile(re.escape(src))
            # Only warn if source still appears AND is not a substring of canonical dst
            if src.lower() not in dst.lower() and pat.search(joined):
                warnings.append(f"Non-canonical term '{src}' still present in output (expected '{dst}')")

    # PNG previews check
    preview_checks = []
    for pr in args.previews:
        pchk = check_png_visual(Path(pr))
        preview_checks.append(pchk)
        if not pchk.get("exists"):
            errors.append(f"Missing PNG preview: {pr}")
        elif not pchk.get("valid_png_header"):
            errors.append(f"Invalid PNG header: {pr}")
        elif pchk.get("decode_status") == "failed":
            errors.append(f"Cannot decode PNG preview: {pr}: {pchk['decode_error']}")
        elif pchk.get("decode_status") == "unavailable":
            warnings.append(f"PNG preview decoding not verified (Pillow unavailable): {pr}")
        elif pchk.get("is_blank"):
            errors.append(f"Blank/flat PNG preview: {pr}")

    # result.json contract check
    if args.result:
        r_errs, r_warns = audit_result_contract(Path(args.result), Path(args.case) if args.case else None)
        errors.extend(r_errs)
        warnings.extend(r_warns)

    report = {
        "passed": len(errors) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "series_metrics": {
            "output_svg_count": len(out_infos),
            "fonts_across_series": sorted(all_fonts),
            "stroke_widths_across_series": sorted(all_strokes),
            "asset_uses_count": len(all_uses),
            "previews_checked": preview_checks,
        },
    }

    if args.out:
        op_out = Path(args.out)
        op_out.parent.mkdir(parents=True, exist_ok=True)
        op_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.strict and not report["passed"]:
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
