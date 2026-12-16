#!/usr/bin/env python3
"""Advisory visual QC and pixel-diff inspection for edited scientific figures.

Compares original.png vs candidate figure.png and outputs:
1. qc_compare.png : Side-by-side [Original | Candidate | Amplified Diff Heatmap]
2. qc_crops.png   : High-res zoomed [Original vs Candidate] crops of top changed regions / user ROIs
3. qc_report.json : Geometry, aspect ratio, collateral-drift ratio, 3x3 spatial diff grid,
                    edge-clipping risk, and optional OCR verification (if OCR backend installed).

Always advisory (exit code 0 when inputs are readable) so it guides targeted refinement
without trapping the agent in retry loops.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from unicode_typography import fold_confusables


MODE_DRIFT_THRESHOLDS = {
    "surgical": 15.0,
    "formula": 22.0,
    "title_delete": 28.0,
    "translation": 60.0,
    "bilingual": 65.0,
    "auto": 45.0,
}


def parse_rois(roi_str: str) -> list[tuple[float, float, float, float]]:
    rois: list[tuple[float, float, float, float]] = []
    if not roi_str.strip():
        return rois
    for part in roi_str.split(";"):
        part = part.strip()
        if not part:
            continue
        vals = [float(x.strip()) for x in part.split(",")]
        if len(vals) == 4:
            x0, y0, x1, y1 = vals
            rois.append((max(0.0, min(1.0, x0)), max(0.0, min(1.0, y0)), max(0.0, min(1.0, x1)), max(0.0, min(1.0, y1))))
    return rois


def find_changed_boxes(mask_2d: Any, grid_cols: int = 24, grid_rows: int = 16, max_boxes: int = 4) -> list[tuple[float, float, float, float]]:
    """Find top changed bounding boxes via coarse grid clustering (pure numpy, no scipy/cv2 required)."""
    import numpy as np

    h, w = mask_2d.shape
    ch = max(1, h // grid_rows)
    cw = max(1, w // grid_cols)
    active = np.zeros((grid_rows, grid_cols), dtype=bool)
    cell_scores = np.zeros((grid_rows, grid_cols), dtype=float)

    for r in range(grid_rows):
        y0 = r * ch
        y1 = h if r == grid_rows - 1 else (r + 1) * ch
        for c in range(grid_cols):
            x0 = c * cw
            x1 = w if c == grid_cols - 1 else (c + 1) * cw
            ratio = float(mask_2d[y0:y1, x0:x1].mean())
            cell_scores[r, c] = ratio
            if ratio >= 0.015:
                active[r, c] = True

    visited = np.zeros_like(active, dtype=bool)
    clusters: list[tuple[float, int, int, int, int]] = []

    for r in range(grid_rows):
        for c in range(grid_cols):
            if not active[r, c] or visited[r, c]:
                continue
            stack = [(r, c)]
            visited[r, c] = True
            min_r = max_r = r
            min_c = max_c = c
            score = 0.0
            while stack:
                cr, cc = stack.pop()
                min_r, max_r = min(min_r, cr), max(max_r, cr)
                min_c, max_c = min(min_c, cc), max(max_c, cc)
                score += float(cell_scores[cr, cc])
                for dr in (-1, 0, 1):
                    for dc in (-1, 0, 1):
                        nr, nc = cr + dr, cc + dc
                        if 0 <= nr < grid_rows and 0 <= nc < grid_cols and active[nr, nc] and not visited[nr, nc]:
                            visited[nr, nc] = True
                            stack.append((nr, nc))
            clusters.append((score, min_c, min_r, max_c + 1, max_r + 1))

    clusters.sort(key=lambda x: x[0], reverse=True)
    boxes: list[tuple[float, float, float, float]] = []
    for _, c0, r0, c1, r1 in clusters[:max_boxes]:
        # Add generous 3% margin around detected change box
        x0 = max(0.0, c0 / grid_cols - 0.03)
        y0 = max(0.0, r0 / grid_rows - 0.03)
        x1 = min(1.0, c1 / grid_cols + 0.03)
        y1 = min(1.0, r1 / grid_rows + 0.03)
        boxes.append((round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)))
    return boxes


def try_ocr(image_path: Path) -> dict[str, Any]:
    """Optional OCR helper. Never fails if OCR libraries are absent."""
    # Try rapidocr_onnxruntime first (handles Chinese + English well out of the box)
    try:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore

        engine = RapidOCR()
        result, _ = engine(str(image_path))
        texts = [item[1] for item in (result or []) if len(item) >= 2 and item[1]]
        return {"status": "ok", "backend": "rapidocr_onnxruntime", "text": "\n".join(texts), "line_count": len(texts)}
    except Exception:
        pass

    # Fallback to pytesseract if tesseract CLI is installed
    if shutil.which("tesseract"):
        try:
            import pytesseract  # type: ignore
            from PIL import Image  # type: ignore

            with Image.open(image_path) as im:
                # Try chi_sim+eng, fallback to eng
                try:
                    txt = pytesseract.image_to_string(im, lang="chi_sim+eng")
                    lang_used = "chi_sim+eng"
                except Exception:
                    txt = pytesseract.image_to_string(im, lang="eng")
                    lang_used = "eng"
            lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
            return {"status": "ok", "backend": f"pytesseract({lang_used})", "text": "\n".join(lines), "line_count": len(lines)}
        except Exception as exc:
            return {"status": "error", "backend": "pytesseract", "error": str(exc)}

    return {
        "status": "unavailable",
        "backend": None,
        "note": "No OCR backend installed; inspect qc_compare.png and qc_crops.png visually or via multimodal tool.",
    }


def make_compare_sheet(orig_rgb: Any, cand_rgb: Any, diff_l1: Any, out_path: Path, header_text: str) -> None:
    import numpy as np
    from PIL import Image, ImageDraw  # type: ignore

    # Target panel width ~720px so full 3-panel sheet stays crisp yet compact (~2200px wide)
    target_w = min(760, max(420, orig_rgb.width))
    scale = target_w / float(orig_rgb.width)
    target_h = max(240, int(round(orig_rgb.height * scale)))

    p_orig = orig_rgb.resize((target_w, target_h), Image.Resampling.LANCZOS)
    p_cand = cand_rgb.resize((target_w, target_h), Image.Resampling.LANCZOS)

    # Amplified diff heatmap: red highlights changed regions over faded grayscale original
    gray = np.array(p_orig.convert("L"), dtype=np.float32)
    diff_small = np.array(
        Image.fromarray(np.clip(diff_l1, 0, 255).astype(np.uint8)).resize((target_w, target_h), Image.Resampling.BILINEAR),
        dtype=np.float32,
    )
    amp = np.clip(diff_small * 4.0, 0, 255)
    base = 255.0 - (255.0 - gray) * 0.35
    r_ch = np.clip(base + amp * 0.9, 0, 255)
    g_ch = np.clip(base - amp * 0.75, 0, 255)
    b_ch = np.clip(base - amp * 0.85, 0, 255)
    heat = np.stack([r_ch, g_ch, b_ch], axis=-1).astype(np.uint8)
    p_heat = Image.fromarray(heat, mode="RGB")

    pad = 16
    top_bar = 44
    label_bar = 26
    canvas_w = target_w * 3 + pad * 4
    canvas_h = top_bar + label_bar + target_h + pad * 2
    sheet = Image.new("RGB", (canvas_w, canvas_h), (248, 249, 251))
    draw = ImageDraw.Draw(sheet)

    draw.rectangle([0, 0, canvas_w, top_bar], fill=(24, 34, 48))
    draw.text((pad, 14), header_text, fill=(255, 255, 255))

    panels = [
        ("ORIGINAL", p_orig),
        ("CANDIDATE (EDITED)", p_cand),
        ("AMPLIFIED DIFF HEATMAP (RED = CHANGED)", p_heat),
    ]
    for i, (title, im) in enumerate(panels):
        x = pad + i * (target_w + pad)
        y_lbl = top_bar + 6
        y_img = top_bar + label_bar
        draw.text((x, y_lbl), title, fill=(30, 41, 59))
        sheet.paste(im, (x, y_img))
        draw.rectangle([x - 1, y_img - 1, x + target_w, y_img + target_h], outline=(203, 213, 225), width=1)

    sheet.save(out_path, format="PNG")


def make_crops_sheet(
    orig_rgb: Any,
    cand_aligned_rgb: Any,
    boxes: list[tuple[float, float, float, float]],
    out_path: Path,
    box_titles: list[str] | None = None,
) -> None:
    from PIL import Image, ImageDraw  # type: ignore

    if not boxes:
        return

    w, h = orig_rgb.size
    col_w = 560
    pad = 16
    row_label_h = 24
    rows_img: list[tuple[str, Any, Any]] = []

    for idx, (x0, y0, x1, y1) in enumerate(boxes, start=1):
        px0, py0 = int(round(x0 * w)), int(round(y0 * h))
        px1, py1 = max(px0 + 16, int(round(x1 * w))), max(py0 + 16, int(round(y1 * h)))
        c_orig = orig_rgb.crop((px0, py0, px1, py1))
        c_cand = cand_aligned_rgb.crop((px0, py0, px1, py1))
        cw, ch = c_orig.size
        scale = min(2.0, col_w / float(max(1, cw)))
        nw, nh = max(60, int(round(cw * scale))), max(40, int(round(ch * scale)))
        nh = min(nh, 420)
        prefix = f"{box_titles[idx - 1]}  |  " if (box_titles and idx - 1 < len(box_titles)) else f"Region #{idx}  "
        rows_img.append(
            (
                f"{prefix}box=({x0:.2f}, {y0:.2f}, {x1:.2f}, {y1:.2f})  orig_px={cw}x{ch}",
                c_orig.resize((nw, nh), Image.Resampling.LANCZOS),
                c_cand.resize((nw, nh), Image.Resampling.LANCZOS),
            )
        )

    total_h = pad + sum(row_label_h + r[1].height + pad for r in rows_img) + 34
    total_w = col_w * 2 + pad * 3
    sheet = Image.new("RGB", (total_w, total_h), (248, 249, 251))
    draw = ImageDraw.Draw(sheet)
    draw.rectangle([0, 0, total_w, 34], fill=(24, 34, 48))
    draw.text((pad, 10), "ZOOMED REGION INSPECTION: LEFT = ORIGINAL   |   RIGHT = CANDIDATE", fill=(255, 255, 255))

    y = 34 + pad
    for label, im_o, im_c in rows_img:
        draw.text((pad, y), label, fill=(30, 41, 59))
        y += row_label_h
        sheet.paste(im_o, (pad, y))
        sheet.paste(im_c, (pad * 2 + col_w, y))
        draw.rectangle([pad - 1, y - 1, pad + im_o.width, y + im_o.height], outline=(148, 163, 184), width=1)
        draw.rectangle([pad * 2 + col_w - 1, y - 1, pad * 2 + col_w + im_c.width, y + im_c.height], outline=(59, 130, 246), width=1)
        y += im_o.height + pad

    sheet.save(out_path, format="PNG")


def _srgb_luminance(rgb: tuple[int, int, int]) -> float:
    lin = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in (c / 255.0 for c in rgb)]
    return float(0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2])


def _expected_text_from_label(item: dict[str, Any], lang: str) -> str:
    if isinstance(item.get("expected"), str) and item["expected"].strip():
        return item["expected"].strip()
    if lang in ("bilingual", "zh-en"):
        parts = [str(item[k]).strip() for k in ("zh", "en") if item.get(k)]
        return " ".join(parts)
    if lang == "en-zh":
        parts = [str(item[k]).strip() for k in ("en", "zh") if item.get(k)]
        return " ".join(parts)
    if lang in ("zh", "en") and item.get(lang):
        return str(item[lang]).strip()
    for k in ("zh", "en", "target"):
        if item.get(k):
            return str(item[k]).strip()
    return ""


def run_per_box_checks(
    plan_path: str,
    orig_rgb: Any,
    cand_aligned: Any,
    changed_mask: Any,
    skip_ocr: bool,
    warnings: list[str],
    suggested_fixes: list[str],
) -> tuple[list[dict[str, Any]], list[tuple[float, float, float, float]], list[str]]:
    """Run per-ID box change, edge-clipping, contrast, and anti-swap OCR checks."""
    import numpy as np
    from PIL import Image  # type: ignore

    plan = json.loads(Path(plan_path).read_text(encoding="utf-8", errors="replace"))
    lang = str(plan.get("language") or "")
    labels = plan.get("labels") or []
    w, h = orig_rgb.size
    arr_c = np.asarray(cand_aligned, dtype=np.int16)

    per_box: list[dict[str, Any]] = []
    norm_boxes: list[tuple[float, float, float, float]] = []
    titles: list[str] = []
    ocr_enabled = not skip_ocr

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        for idx, item in enumerate(labels):
            if not isinstance(item, dict) or not isinstance(item.get("box"), list) or len(item["box"]) != 4:
                continue
            lid = str(item.get("id") or f"L{idx + 1:02d}")
            bx, by, bw, bh = [int(v) for v in item["box"]]
            x0, y0 = max(0, bx), max(0, by)
            x1, y1 = min(w, bx + bw), min(h, by + bh)
            if x1 <= x0 or y1 <= y0:
                continue
            before = str(item.get("before") or "").strip()
            expected = _expected_text_from_label(item, lang)

            box_chg_pct = round(float(changed_mask[y0:y1, x0:x1].mean()) * 100.0, 2)
            if before and expected and before != expected and box_chg_pct < 0.05:
                warnings.append(f"Box '{lid}' had <0.05% pixel change; target edit may have been skipped.")
                suggested_fixes.append(f"Verify box '{lid}' changed from '{before}' to '{expected}'.")

            # Estimate perimeter background & peak contrast + 1px inner border ink risk
            sub = arr_c[y0:y1, x0:x1]
            ring = np.concatenate([sub[0, :], sub[-1, :], sub[:, 0], sub[:, -1]], axis=0)
            bg_med = np.median(ring, axis=0)
            dists = np.abs(sub - bg_med).mean(axis=2)
            ink_edge = bool(
                (dists[0, :] > 25).any()
                or (dists[-1, :] > 25).any()
                or (dists[:, 0] > 25).any()
                or (dists[:, -1] > 25).any()
            )
            if ink_edge:
                warnings.append(f"Box '{lid}' shows ink touching 1px inner border (potential overflow/clipping).")

            back_lum = _srgb_luminance(tuple(int(v) for v in np.clip(bg_med, 0, 255))) + 0.05
            # Peak contrast pixel inside box
            max_idx = int(np.argmax(dists))
            py, px = divmod(max_idx, sub.shape[1])
            fg_lum = _srgb_luminance(tuple(int(v) for v in np.clip(sub[py, px], 0, 255))) + 0.05
            peak_contrast = round(max(back_lum, fg_lum) / min(back_lum, fg_lum), 2)
            if peak_contrast < 3.0:
                warnings.append(f"Box '{lid}' low peak contrast ({peak_contrast}); inspect readability.")

            box_ocr_txt = ""
            box_ocr_status = "skipped"
            if ocr_enabled:
                crop_im = cand_aligned.crop((x0, y0, x1, y1))
                cw_i, ch_i = crop_im.size
                up = crop_im.resize((max(32, cw_i * 2), max(32, ch_i * 2)), Image.Resampling.LANCZOS)
                crop_p = tmp / f"box_{idx}.png"
                up.save(crop_p, format="PNG")
                ores = try_ocr(crop_p)
                box_ocr_status = str(ores.get("status"))
                if box_ocr_status == "ok":
                    box_ocr_txt = str(ores.get("text") or "").strip()
                elif box_ocr_status == "unavailable":
                    ocr_enabled = False

            per_box.append(
                {
                    "id": lid,
                    "box": [x0, y0, x1 - x0, y1 - y0],
                    "before": before,
                    "expected": expected,
                    "changed_pixel_pct": box_chg_pct,
                    "ink_touching_border": ink_edge,
                    "peak_contrast": peak_contrast,
                    "ocr_status": box_ocr_status,
                    "ocr_text": box_ocr_txt,
                }
            )
            norm_boxes.append((round(x0 / w, 4), round(y0 / h, 4), round(x1 / w, 4), round(y1 / h, 4)))
            titles.append(f"[{lid}]")

    # Anti-swap cross-check across all boxes when per-box OCR text is available
    for i, rec_i in enumerate(per_box):
        if rec_i["ocr_status"] != "ok":
            continue
        obs_folded = fold_confusables(rec_i["ocr_text"]).lower().replace(" ", "")
        exp_i = rec_i["expected"]
        exp_i_folded = fold_confusables(exp_i).lower().replace(" ", "") if exp_i else ""
        matched_self = bool(exp_i_folded and exp_i_folded in obs_folded)
        if exp_i and not matched_self:
            for j, rec_j in enumerate(per_box):
                if i == j or not rec_j["expected"]:
                    continue
                exp_j_folded = fold_confusables(rec_j["expected"]).lower().replace(" ", "")
                if exp_j_folded and exp_j_folded in obs_folded:
                    rec_i["swapped_with"] = rec_j["id"]
                    warnings.append(
                        f"SWAPPED_LABELS_SUSPECTED: Box '{rec_i['id']}' OCR text '{rec_i['ocr_text']}' "
                        f"matches expected text of '{rec_j['id']}' instead of '{rec_i['id']}'!"
                    )
                    suggested_fixes.append(
                        f"Verify label assignment in qc_crops.png: '{rec_i['id']}' vs '{rec_j['id']}' may be swapped."
                    )
                    break

    return per_box, norm_boxes, titles


def main() -> int:
    parser = argparse.ArgumentParser(description="Advisory visual QC for G04 scientific figure editing.")
    parser.add_argument("--original", required=True, help="Path to original figure PNG")
    parser.add_argument("--candidate", required=True, help="Path to edited candidate figure PNG")
    parser.add_argument("--out-dir", default="/app/work/qc", help="Output directory for QC images and JSON report")
    parser.add_argument("--mode", default="auto", choices=sorted(MODE_DRIFT_THRESHOLDS.keys()), help="Edit mode for drift heuristic")
    parser.add_argument("--rois", default="", help="Optional semicolon-separated normalized ROIs: x0,y0,x1,y1;...")
    parser.add_argument("--plan", default="", help="Optional plan.json with labeled pixel boxes for per-ID anti-swap QC")
    parser.add_argument("--must-contain", nargs="*", default=[], help="Optional target strings to verify if OCR is available")
    parser.add_argument("--must-not-contain", nargs="*", default=[], help="Optional obsolete/deleted strings that should be absent")
    parser.add_argument("--skip-ocr", action="store_true", help="Skip optional OCR check")
    args = parser.parse_args()

    orig_path = Path(args.original)
    cand_path = Path(args.candidate)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    warnings: list[str] = []
    suggested_fixes: list[str] = []
    report: dict[str, Any] = {
        "original": str(orig_path),
        "candidate": str(cand_path),
        "mode": args.mode,
        "warnings": warnings,
        "suggested_fixes": suggested_fixes,
    }

    if not orig_path.exists():
        report["status"] = "error"
        warnings.append(f"Original image not found: {orig_path}")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if not cand_path.exists():
        report["status"] = "error"
        warnings.append(f"Candidate image not found: {cand_path}")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    try:
        import numpy as np
        from PIL import Image  # type: ignore
    except Exception as exc:
        report["status"] = "limited_no_pil_numpy"
        warnings.append(f"PIL/numpy unavailable: {exc}")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    with Image.open(orig_path) as im_o, Image.open(cand_path) as im_c:
        ow, oh = im_o.size
        cw, ch = im_c.size
        orig_rgb = im_o.convert("RGB")
        cand_rgb = im_c.convert("RGB")

    ar_o = ow / float(oh) if oh else 1.0
    ar_c = cw / float(ch) if ch else 1.0
    ar_diff_pct = abs(ar_c - ar_o) / ar_o * 100.0
    res_ratio = min(cw / float(ow), ch / float(oh))

    report["geometry"] = {
        "original_size": [ow, oh],
        "candidate_size": [cw, ch],
        "exact_size_match": (ow == cw and oh == ch),
        "aspect_ratio_original": round(ar_o, 4),
        "aspect_ratio_candidate": round(ar_c, 4),
        "aspect_ratio_drift_pct": round(ar_diff_pct, 2),
        "resolution_scale_min": round(res_ratio, 3),
        "candidate_bytes": cand_path.stat().st_size,
    }

    if ar_diff_pct > 2.5:
        warnings.append(f"Aspect ratio drifted by {ar_diff_pct:.2f}% ({ow}x{oh} -> {cw}x{ch}).")
        suggested_fixes.append(f"Lock output canvas ratio to {ow}:{oh} in the image-editing prompt.")
    if res_ratio < 0.75:
        warnings.append(f"Candidate resolution dropped significantly ({ow}x{oh} -> {cw}x{ch}).")
        suggested_fixes.append("Request high-resolution output matching or close to original dimensions.")

    # Align candidate to original grid for pixel diff comparison
    cand_aligned = cand_rgb if (ow == cw and oh == ch) else cand_rgb.resize((ow, oh), Image.Resampling.LANCZOS)
    arr_o = np.asarray(orig_rgb, dtype=np.int16)
    arr_c = np.asarray(cand_aligned, dtype=np.int16)

    # Check blank / single-color candidate
    if float(arr_c.std()) < 3.0:
        warnings.append("Candidate image appears nearly blank or uniform single-color.")
        suggested_fixes.append("Regenerate image; verify image model response decoding and saving.")

    diff_l1 = np.abs(arr_o - arr_c).mean(axis=2)  # 0..255
    changed_mask = diff_l1 > 20.0
    major_mask = diff_l1 > 55.0

    changed_pct = round(float(changed_mask.mean()) * 100.0, 2)
    major_pct = round(float(major_mask.mean()) * 100.0, 2)
    mean_abs_diff = round(float(diff_l1.mean()), 2)

    # 3x3 spatial diff grid
    grid_names = [
        ["top_left", "top_center", "top_right"],
        ["mid_left", "mid_center", "mid_right"],
        ["bot_left", "bot_center", "bot_right"],
    ]
    spatial_grid: dict[str, float] = {}
    for r in range(3):
        y0, y1 = r * oh // 3, (r + 1) * oh // 3 if r < 2 else oh
        for c in range(3):
            x0, x1 = c * ow // 3, (c + 1) * ow // 3 if c < 2 else ow
            spatial_grid[grid_names[r][c]] = round(float(changed_mask[y0:y1, x0:x1].mean()) * 100.0, 2)

    # Edge clipping risk: changed pixels within 3px border
    border = 3
    edge_mask = np.zeros_like(changed_mask, dtype=bool)
    edge_mask[:border, :] = True
    edge_mask[-border:, :] = True
    edge_mask[:, :border] = True
    edge_mask[:, -border:] = True
    edge_changed_pct = round(float((changed_mask & edge_mask).sum()) / float(max(1, edge_mask.sum())) * 100.0, 2)

    report["diff_metrics"] = {
        "changed_pixel_pct": changed_pct,
        "major_change_pct": major_pct,
        "mean_abs_diff": mean_abs_diff,
        "edge_border_changed_pct": edge_changed_pct,
        "spatial_3x3_changed_pct": spatial_grid,
    }

    if changed_pct < 0.02:
        warnings.append("Candidate is virtually identical to original (<0.02% changed pixels); edit may not have applied.")
        suggested_fixes.append("Make the target edit location and BEFORE -> AFTER replacement more explicit in the edit prompt.")

    drift_limit = MODE_DRIFT_THRESHOLDS.get(args.mode, 45.0)
    if changed_pct > drift_limit:
        warnings.append(
            f"Changed pixel area ({changed_pct}%) exceeds typical '{args.mode}' threshold ({drift_limit}%). "
            "Inspect qc_compare.png to verify non-target regions did not drift."
        )
        suggested_fixes.append("Tighten preservation constraints: explicitly lock colors, arrows, layout, and untouched labels.")

    if edge_changed_pct > 5.0:
        warnings.append(f"Outer 3px border changed by {edge_changed_pct}%; check for edge clipping or canvas shift.")
        suggested_fixes.append("Ensure adequate outer margin so titles and edge labels are not clipped.")

    # Optional per-box anti-swap, edge-clipping, and contrast checks when --plan is provided
    per_box_checks: list[dict[str, Any]] = []
    plan_norm_boxes: list[tuple[float, float, float, float]] = []
    plan_titles: list[str] = []
    if args.plan and Path(args.plan).is_file():
        per_box_checks, plan_norm_boxes, plan_titles = run_per_box_checks(
            args.plan, orig_rgb, cand_aligned, changed_mask, args.skip_ocr, warnings, suggested_fixes
        )
        report["per_box_checks"] = per_box_checks

    # Generate diagnostic sheets
    compare_path = out_dir / "qc_compare.png"
    header = f"QC [{args.mode}] | Orig {ow}x{oh} vs Cand {cw}x{ch} | Changed: {changed_pct}% | Major: {major_pct}%"
    make_compare_sheet(orig_rgb, cand_rgb, diff_l1, compare_path, header)

    user_rois = parse_rois(args.rois)
    auto_boxes = find_changed_boxes(changed_mask, max_boxes=4)
    crop_boxes = user_rois if user_rois else (plan_norm_boxes if plan_norm_boxes else auto_boxes)
    crops_path = out_dir / "qc_crops.png"
    if crop_boxes:
        make_crops_sheet(orig_rgb, cand_aligned, crop_boxes, crops_path, box_titles=plan_titles if crop_boxes == plan_norm_boxes else None)

    report["artifacts"] = {
        "compare_sheet": str(compare_path),
        "crops_sheet": str(crops_path) if crop_boxes else None,
        "inspected_boxes_norm": crop_boxes,
    }

    # Optional OCR check
    if not args.skip_ocr:
        ocr_res = try_ocr(cand_path)
        ocr_summary: dict[str, Any] = {"status": ocr_res.get("status"), "backend": ocr_res.get("backend")}
        if ocr_res.get("status") == "ok":
            txt = ocr_res.get("text") or ""
            txt_folded = fold_confusables(txt)
            ocr_summary["line_count"] = ocr_res.get("line_count", 0)
            ocr_summary["sample_text"] = txt[:600]
            if args.must_contain:
                missing = [s for s in args.must_contain if s not in txt]
                confusable_only = [s for s in missing if fold_confusables(s) in txt_folded]
                hard_missing = [s for s in missing if s not in confusable_only]
                ocr_summary["must_contain_missing_in_ocr"] = hard_missing
                if confusable_only:
                    ocr_summary["must_contain_confusable_matches"] = confusable_only
                    warnings.append(
                        f"Confusable Unicode check: {confusable_only} matched only after folding (e.g. μ/µ or −/-); "
                        "verify exact glyph shape in qc_crops.png."
                    )
                if hard_missing:
                    warnings.append(f"OCR did not find expected strings (verify visually in qc_crops.png): {hard_missing}")
            if args.must_not_contain:
                present = [s for s in args.must_not_contain if s in txt]
                ocr_summary["must_not_contain_found_in_ocr"] = present
                if present:
                    warnings.append(f"OCR still detected obsolete/deleted strings (verify visually): {present}")
                    suggested_fixes.append(f"Explicitly ensure complete removal/replacement of: {present}")
        else:
            ocr_summary["note"] = ocr_res.get("note") or ocr_res.get("error")
        report["ocr_check"] = ocr_summary

    report["status"] = "pass_with_warnings" if warnings else "pass"

    report_path = out_dir / "qc_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    # Compact stdout
    compact = {
        "status": report["status"],
        "report_json": str(report_path),
        "compare_sheet": str(compare_path),
        "crops_sheet": report["artifacts"]["crops_sheet"],
        "geometry": report["geometry"],
        "diff_metrics": {
            "changed_pixel_pct": changed_pct,
            "major_change_pct": major_pct,
            "edge_border_changed_pct": edge_changed_pct,
        },
        "ocr_status": (report.get("ocr_check") or {}).get("status", "skipped"),
        "warnings": warnings,
        "suggested_fixes": suggested_fixes,
    }
    print(json.dumps(compact, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
