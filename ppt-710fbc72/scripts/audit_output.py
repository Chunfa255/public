#!/usr/bin/env python3
"""Step 5: Non-blocking (advisory) XML, visual PNG, and result.json provenance auditor."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

from PIL import Image, ImageStat  # type: ignore
from pptx import Presentation  # type: ignore
from pptx.enum.shapes import MSO_SHAPE_TYPE  # type: ignore

EMU_PER_INCH = 914400.0
PROMPT_STUB_RE = re.compile(r"^(click to add|单击此处添加|点击添加)", re.I)
FIG_REF_RE = re.compile(r"\b((?:Fig(?:ure)?|Table)\.?\s*[S]?\d+|(?:图|表)\s*\d+)", re.I)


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

    tpl_match = True
    tpl_layouts: set[str] = set()
    if template_path and template_path.is_file():
        tpl = Presentation(str(template_path))
        tw, th = tpl.slide_width / EMU_PER_INCH, tpl.slide_height / EMU_PER_INCH
        tpl_match = abs(w_in - tw) < 0.02 and abs(h_in - th) < 0.02
        tpl_layouts = {lay.name for lay in tpl.slide_layouts}
        if not tpl_match:
            errors.append(
                {
                    "slide": 0,
                    "code": "template_dimension_mismatch",
                    "message": f"Output {w_in:.2f}x{h_in:.2f}in differs from template {tw:.2f}x{th:.2f}in.",
                }
            )

    oob_tol = float(thresholds.get("out_of_bounds_tol_in", 0.06))
    ov_warn = float(thresholds.get("overlap_area_warn_ratio", 0.05))
    ov_err = float(thresholds.get("overlap_area_error_ratio", 0.15))
    min_body_pt = float(thresholds.get("min_body_font_pt", 11.0))
    min_cap_pt = float(thresholds.get("min_caption_font_pt", 9.0))
    ar_warn = float(thresholds.get("aspect_distortion_warn_pct", 3.0))
    ar_err = float(thresholds.get("aspect_distortion_error_pct", 6.0))
    jitter_warn = float(thresholds.get("title_anchor_jitter_warn_in", 0.18))

    non_blank_slides = 0
    master_inherited_slides = 0
    notes_present_count = 0
    max_dist_pct = 0.0
    title_tops: list[float] = []
    layouts_used: dict[str, int] = {}
    body_fig_refs: set[str] = set()
    caption_fig_labels: set[str] = set()

    for s_idx, slide in enumerate(prs.slides, 1):
        lname = slide.slide_layout.name
        layouts_used[lname] = layouts_used.get(lname, 0) + 1
        if not tpl_layouts or lname in tpl_layouts:
            master_inherited_slides += 1
        if "blank" not in lname.lower() and "空白" not in lname:
            non_blank_slides += 1

        if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
            notes_present_count += 1

        boxes: list[tuple[str, tuple[float, float, float, float]]] = []
        for sh in slide.shapes:
            x0 = sh.left / EMU_PER_INCH
            y0 = sh.top / EMU_PER_INCH
            bw = sh.width / EMU_PER_INCH
            bh = sh.height / EMU_PER_INCH
            x1 = x0 + bw
            y1 = y0 + bh

            # Skip full-slide decorative background shapes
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

            if sh == slide.shapes.title and s_idx > 1:
                title_tops.append(y0)

            if sh.shape_type == MSO_SHAPE_TYPE.PICTURE:
                try:
                    nw, nh = sh.image.size
                    nat_ar = nw / nh if nh else 1.0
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
                    warnings.append(
                        {
                            "slide": s_idx,
                            "code": "untouched_placeholder_stub",
                            "shape": sh.name,
                            "message": f"Placeholder '{sh.name}' still contains default prompt text.",
                        }
                    )
                is_footer_or_caption = (
                    (y0 > h_in * 0.86)
                    or (bh <= 0.45 and len(full_txt) < 180)
                    or bool(re.match(r"^(?:Fig(?:ure)?|Table|图|表|Source|来源)\b", full_txt, re.I))
                )
                min_allowed = min_cap_pt if is_footer_or_caption else min_body_pt
                smallest_pt = None
                for p in sh.text_frame.paragraphs:
                    for r in p.runs:
                        if r.text.strip() and r.font.size is not None:
                            pt = r.font.size.pt
                            if smallest_pt is None or pt < smallest_pt:
                                smallest_pt = pt
                if smallest_pt is not None and smallest_pt < min_allowed:
                    warnings.append(
                        {
                            "slide": s_idx,
                            "code": "font_below_readability_floor",
                            "shape": sh.name,
                            "message": f"Text in '{sh.name}' uses {smallest_pt:.1f}pt (< {min_allowed:.1f}pt floor).",
                        }
                    )
                # Track figure/table mentions vs captions
                for m in FIG_REF_RE.findall(full_txt):
                    norm_ref = re.sub(r"\s+", " ", m.lower().replace("figure", "fig").replace(".", ""))
                    if is_footer_or_caption or full_txt.lower().startswith(("fig", "table", "图", "表")):
                        caption_fig_labels.add(norm_ref)
                    else:
                        body_fig_refs.add(norm_ref)
                boxes.append((sh.name, (x0, y0, x1, y1)))

        # Pairwise overlap check on this slide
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

    # Check figure references mentioned in body that have no caption label (informational warning)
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
                    "message": f"Declared font '{sub.get('declared_font')}' was substituted during PDF export.",
                }
            )

    if not previews_dir or not previews_dir.is_dir():
        return vis_summary, errors, warnings

    pngs = sorted(previews_dir.glob("slide_*.png"))
    vis_summary["checked_pngs"] = len(pngs)
    blank_thresh = float(thresholds.get("blank_slide_ink_ratio", 0.008))
    edge_px = int(thresholds.get("edge_bleed_margin_px", 4))
    edge_frac = float(thresholds.get("edge_bleed_ink_fraction", 0.15))
    img_std_min = float(thresholds.get("missing_image_std_threshold", 2.0))

    pic_by_slide: dict[int, list[dict[str, Any]]] = {}
    for pb in slide_picture_boxes:
        pic_by_slide.setdefault(pb["slide"], []).append(pb)

    for idx, png in enumerate(pngs, 1):
        try:
            with Image.open(png) as im_raw:
                im = im_raw.convert("RGB")
                w, h = im.size
                # Estimate background color from 4 corners
                corners = [im.getpixel((2, 2)), im.getpixel((w - 3, 2)), im.getpixel((2, h - 3)), im.getpixel((w - 3, h - 3))]
                bg = tuple(int(sum(c[ch] for c in corners) / 4) for ch in range(3))

                # Downsample slightly for fast ink-ratio check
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

                # Edge clipping check (skip 2px outer frame and ignore solid uniform master header/footer bands)
                inset = 2
                strips = {
                    "top": im.crop((inset, inset, max(inset + 1, w - inset), min(h, inset + edge_px))),
                    "bottom": im.crop((inset, max(0, h - inset - edge_px), max(inset + 1, w - inset), max(1, h - inset))),
                    "left": im.crop((inset, inset, min(w, inset + edge_px), max(inset + 1, h - inset))),
                    "right": im.crop((max(0, w - inset - edge_px), inset, max(1, w - inset), max(inset + 1, h - inset))),
                }
                for side, crop in strips.items():
                    c_pxs = list(crop.get_flattened_data()) if hasattr(crop, "get_flattened_data") else list(crop.getdata())
                    ink_edge = sum(1 for p in c_pxs if abs(p[0] - bg[0]) + abs(p[1] - bg[1]) + abs(p[2] - bg[2]) > 50)
                    frac = ink_edge / max(1, len(c_pxs))
                    # Non-uniform strong ink along inner edge indicates text/figure clipping rather than solid master band
                    std_strip = sum(ImageStat.Stat(crop).stddev) / 3.0
                    if frac > edge_frac and std_strip > 18.0:
                        warnings.append(
                            {
                                "slide": idx,
                                "code": "rendered_edge_bleed_or_clip",
                                "message": f"Rendered {png.name} has non-uniform ink touching the {side} edge (frac={frac:.2f}, std={std_strip:.1f}).",
                            }
                        )

                # Missing rendered image check inside PPTX picture bounding boxes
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
            warnings.append({"slide": idx, "code": "png_read_error", "message": str(exc)})

    return vis_summary, errors, warnings


def audit_result_contract(result_path: Path | None, case_path: Path | None) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    info: dict[str, Any] = {"result_checked": False}
    if not result_path or not result_path.is_file():
        return info, errors, warnings

    info["result_checked"] = True
    try:
        res = json.loads(result_path.read_text(encoding="utf-8"))
    except Exception as exc:
        errors.append({"slide": 0, "code": "invalid_result_json", "message": f"Cannot parse result.json: {exc}"})
        return info, errors, warnings

    for req_key in ("case_id", "status", "sources", "uncertainty", "change_records"):
        if req_key not in res:
            errors.append({"slide": 0, "code": "missing_envelope_key", "message": f"result.json missing mandatory key '{req_key}'."})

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
            oc = case_data.get("output_contract")
            if isinstance(oc, dict):
                required_fields = oc.get("required_fields") or oc.get("fields") or (list(oc.keys()) if not {"required_fields", "fields", "schema"} & set(oc.keys()) else [])
                if isinstance(required_fields, dict):
                    required_fields = list(required_fields.keys())
                if isinstance(required_fields, list):
                    missing = [f for f in required_fields if isinstance(f, str) and f not in res]
                    if missing:
                        errors.append(
                            {
                                "slide": 0,
                                "code": "missing_output_contract_fields",
                                "message": f"result.json missing output_contract fields: {missing}",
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
    if "pdf_font_substitution" in codes:
        hints.append("Set preferred_latin_font / preferred_cjk_font in deck_spec.json to fonts reported by inspect_case.py (fc-list) and document the fallback in change_records.")
    if "missing_output_contract_fields" in codes or "missing_envelope_key" in codes:
        hints.append("Update /app/output/result.json to include case_id, status, sources, uncertainty, change_records, and every output_contract key.")
    return hints


def main() -> None:
    parser = argparse.ArgumentParser(description="Advisory XML, rendered-PNG, and result.json auditor.")
    parser.add_argument("--pptx", required=True, help="Generated .pptx path")
    parser.add_argument("--template", default=None, help="Target template .pptx path")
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
