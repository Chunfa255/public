#!/usr/bin/env python3
"""Non-blocking advisory visual, accessibility (grayscale/colorblind), font, and manifest auditor."""

from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image

SCRIPT_DIR = Path(__file__).resolve().parent
RULES_PATH = SCRIPT_DIR.parent / "resources" / "viz_rules.json"

# Viénot et al. (1999) linear sRGB simulation matrices for dichromacy
DEUTERANOPIA_M = np.array([
    [0.625, 0.375, 0.000],
    [0.700, 0.300, 0.000],
    [0.000, 0.300, 0.700],
])
PROTANOPIA_M = np.array([
    [0.567, 0.433, 0.000],
    [0.558, 0.442, 0.000],
    [0.000, 0.242, 0.758],
])


def load_rules() -> Dict[str, Any]:
    if RULES_PATH.exists():
        return json.loads(RULES_PATH.read_text(encoding="utf-8"))
    return {"journal_presets": {}, "palettes": {"forbidden_cmaps": ["jet", "rainbow", "hsv"]}}


def hex_to_rgb01(hx: str) -> Optional[np.ndarray]:
    s = hx.strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6 or not re.fullmatch(r"[0-9a-fA-F]{6}", s):
        return None
    return np.array([int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)], dtype=float) / 255.0


def relative_luminance(rgb: np.ndarray) -> float:
    return float(0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2])


def audit_palette_accessibility(
    hex_colors: List[str],
    redundant_encoding: str = "none",
    colormap: Optional[str] = None,
    rules: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    findings: List[Dict[str, str]] = []
    forbidden = set((rules or {}).get("palettes", {}).get("forbidden_cmaps", ["jet", "rainbow", "hsv"]))

    if colormap and colormap.lower() in forbidden:
        findings.append({
            "severity": "error",
            "code": "forbidden_rainbow_colormap",
            "message": f"Colormap '{colormap}' fails perceptual uniformity, grayscale printing, and colorblind accessibility.",
            "fix": "Switch to 'cividis'/'viridis' (sequential) or 'PuOr'/'RdBu_r' (diverging).",
        })

    rgbs = [(hx, hex_to_rgb01(hx)) for hx in hex_colors]
    valid = [(hx, c) for hx, c in rgbs if c is not None]
    min_deut = None
    min_prot = None
    min_gray = None

    if len(valid) >= 2:
        deut_dists, prot_dists, gray_dists = [], [], []
        for i in range(len(valid)):
            for j in range(i + 1, len(valid)):
                c1, c2 = valid[i][1], valid[j][1]
                d_deut = float(np.linalg.norm(DEUTERANOPIA_M @ c1 - DEUTERANOPIA_M @ c2))
                d_prot = float(np.linalg.norm(PROTANOPIA_M @ c1 - PROTANOPIA_M @ c2))
                d_gray = abs(relative_luminance(c1) - relative_luminance(c2))
                deut_dists.append((d_deut, valid[i][0], valid[j][0]))
                prot_dists.append((d_prot, valid[i][0], valid[j][0]))
                gray_dists.append((d_gray, valid[i][0], valid[j][0]))

        min_deut = min(deut_dists, key=lambda x: x[0])
        min_prot = min(prot_dists, key=lambda x: x[0])
        min_gray = min(gray_dists, key=lambda x: x[0])

        has_redundant = str(redundant_encoding).lower() not in {"", "none", "color_only"}
        if min_deut[0] < 0.11 or min_prot[0] < 0.11:
            findings.append({
                "severity": "warning" if has_redundant else "error",
                "code": "colorblind_pair_too_close",
                "message": (
                    f"Palette pair close under simulated red-green CVD: "
                    f"deuteranopia min_dist={min_deut[0]:.3f} ({min_deut[1]} vs {min_deut[2]}), "
                    f"protanopia min_dist={min_prot[0]:.3f} ({min_prot[1]} vs {min_prot[2]})."
                ),
                "fix": "Use Okabe-Ito palette and pair hues with distinct markers/linestyles or direct labels.",
            })
        if min_gray[0] < 0.06 and not has_redundant:
            findings.append({
                "severity": "warning",
                "code": "grayscale_luminance_overlap",
                "message": f"Two series colors ({min_gray[1]} vs {min_gray[2]}) have nearly identical grayscale luminance (delta_Y={min_gray[0]:.3f}) without redundant marker/linestyle encoding.",
                "fix": "Add distinct markers, linestyles, hatching, or direct text labels for grayscale legibility.",
            })

    return {
        "colors_checked": [hx for hx, _ in valid],
        "redundant_encoding": redundant_encoding,
        "min_deuteranopia_distance": round(min_deut[0], 4) if min_deut else None,
        "min_protanopia_distance": round(min_prot[0], 4) if min_prot else None,
        "min_grayscale_luminance_delta": round(min_gray[0], 4) if min_gray else None,
        "findings": findings,
    }


def inspect_png_visual(image_path: Path, preset_spec: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], List[Dict[str, str]]]:
    findings: List[Dict[str, str]] = []
    with Image.open(image_path) as im:
        rgb = im.convert("RGB")
        w_px, h_px = rgb.size
        dpi_info = im.info.get("dpi")
        dpi_x = float(dpi_info[0]) if dpi_info and len(dpi_info) >= 1 else None
        arr = np.asarray(rgb, dtype=np.float32)

    # Background color estimated from 4 corners
    corners = np.array([arr[0, 0], arr[0, -1], arr[-1, 0], arr[-1, -1]])
    bg = np.median(corners, axis=0)
    dist = np.max(np.abs(arr - bg[None, None, :]), axis=2)
    ink_mask = dist > 18.0

    ink_ratio = float(np.mean(ink_mask))
    whitespace_ratio = 1.0 - ink_ratio

    # Edge clipping check on outermost 2px strip
    edge_hits: Dict[str, float] = {
        "top": float(np.mean(ink_mask[:2, :])),
        "bottom": float(np.mean(ink_mask[-2:, :])),
        "left": float(np.mean(ink_mask[:, :2])),
        "right": float(np.mean(ink_mask[:, -2:])),
    }
    clipped_edges = [edge for edge, ratio in edge_hits.items() if ratio > 0.002]
    if clipped_edges:
        findings.append({
            "severity": "warning",
            "code": "possible_edge_clipping",
            "message": f"Non-background pixels touch outer 2px border on edges: {clipped_edges}. Text, ticks, or legend may be clipped.",
            "fix": "Increase savefig pad_inches (e.g., 0.08-0.12), use bbox_inches='tight', or move external legends inward/above.",
        })

    if ink_ratio < 0.01:
        findings.append({
            "severity": "error",
            "code": "nearly_blank_canvas",
            "message": f"Image ink ratio is only {ink_ratio:.4f}; plot may be empty or filtered to 0 rows.",
            "fix": "Verify input dataframe rows after cleaning and ensure plotting calls wrote to the saved figure.",
        })
    elif whitespace_ratio < 0.30:
        findings.append({
            "severity": "warning",
            "code": "overcrowded_canvas",
            "message": f"Whitespace ratio is very low ({whitespace_ratio:.2f}); visual elements or annotations may overlap.",
            "fix": "Increase figure size, facet crowded groups, reduce marker size/alpha, or simplify gridlines.",
        })

    # Resolution & column-width check
    effective_dpi = dpi_x if (dpi_x and dpi_x > 10) else None
    if effective_dpi is not None and effective_dpi < 295:
        findings.append({
            "severity": "warning",
            "code": "low_dpi_metadata",
            "message": f"PNG DPI metadata is {effective_dpi:.1f} (< 300 DPI publication standard).",
            "fix": "Export PNG with dpi=300 (or 600 for line art) via viz_kit.save_publication_figure.",
        })

    if preset_spec:
        expected_w_px = preset_spec["width_in"] * preset_spec.get("dpi", 300)
        if w_px < expected_w_px * 0.72:
            findings.append({
                "severity": "warning",
                "code": "pixel_width_below_journal_target",
                "message": f"Rendered width {w_px}px is notably below target '{preset_spec.get('label', '')}' ({int(expected_w_px)}px at 300 DPI).",
                "fix": f"Set figsize width to ~{preset_spec['width_in']} in at 300 DPI.",
            })

    metrics = {
        "width_px": w_px,
        "height_px": h_px,
        "aspect_ratio": round(w_px / max(1, h_px), 3),
        "dpi_metadata": round(effective_dpi, 1) if effective_dpi else None,
        "ink_ratio": round(ink_ratio, 4),
        "whitespace_ratio": round(whitespace_ratio, 4),
        "edge_ink_ratios": {k: round(v, 5) for k, v in edge_hits.items()},
    }
    return metrics, findings


def inspect_vector_file(vector_path: Path) -> Tuple[Dict[str, Any], List[Dict[str, str]]]:
    findings: List[Dict[str, str]] = []
    ext = vector_path.suffix.lower()
    info: Dict[str, Any] = {"path": str(vector_path), "size_bytes": vector_path.stat().st_size}

    if ext == ".pdf":
        raw = vector_path.read_bytes()
        has_type3 = b"/Subtype /Type3" in raw or b"/Subtype/Type3" in raw
        has_truetypes = b"/Subtype /TrueType" in raw or b"/Subtype/TrueType" in raw or b"/FontFile2" in raw
        info.update({"has_type3_bitmap_font": has_type3, "has_embedded_truetype": has_truetypes})
        if has_type3:
            findings.append({
                "severity": "warning",
                "code": "pdf_type3_font_detected",
                "message": "PDF contains Type 3 bitmap fonts which many journals reject.",
                "fix": "Set plt.rcParams['pdf.fonttype'] = 42 before saving PDF.",
            })
    elif ext == ".svg":
        txt = vector_path.read_text(encoding="utf-8", errors="replace")
        has_tofu = "\ufffd" in txt
        has_viewbox = "viewBox" in txt
        info.update({"has_replacement_char": has_tofu, "has_viewBox": has_viewbox})
        if has_tofu:
            findings.append({
                "severity": "error",
                "code": "svg_missing_glyph_replacement",
                "message": "SVG contains Unicode replacement character (U+FFFD), indicating missing font glyphs.",
                "fix": "Select an installed CJK/Unicode font or replace unsupported glyphs.",
            })
    return info, findings


def inspect_manifest(manifest: Dict[str, Any], rules: Dict[str, Any]) -> List[Dict[str, str]]:
    findings: List[Dict[str, str]] = []
    if not manifest.get("source_files"):
        findings.append({
            "severity": "warning",
            "code": "missing_source_provenance",
            "message": "Manifest does not list source_files.",
            "fix": "Record exact input file path(s) and SQL queries in figure manifest.",
        })
    if not manifest.get("caption") or len(str(manifest.get("caption", "")).strip()) < 25:
        findings.append({
            "severity": "warning",
            "code": "missing_or_short_caption",
            "message": "Standalone figure caption is missing or too brief.",
            "fix": "Provide a self-contained caption stating variables, units, n, error-bar meaning, and statistical test.",
        })
    axes = manifest.get("axes", [])
    if not axes:
        findings.append({
            "severity": "warning",
            "code": "missing_axis_metadata",
            "message": "Manifest does not declare axes labels, units, and scales.",
            "fix": "Record each panel's x/y labels, physical units, and linear/log scale.",
        })
    else:
        for ax in axes:
            if not ax.get("x_label") or not ax.get("y_label"):
                findings.append({
                    "severity": "warning",
                    "code": "incomplete_axis_label",
                    "message": f"Panel {ax.get('panel', '?')} is missing x_label or y_label in manifest.",
                    "fix": "Include explicit axis label and unit for every panel.",
                })
    ss = manifest.get("sample_sizes", {})
    if ss:
        raw_n = ss.get("total_raw")
        plot_n = ss.get("total_plotted")
        excl_n = ss.get("excluded")
        if raw_n is not None and plot_n is not None and excl_n is not None:
            if int(plot_n) + int(excl_n) != int(raw_n):
                findings.append({
                    "severity": "warning",
                    "code": "sample_count_mismatch",
                    "message": f"Manifest counts do not add up: total_plotted ({plot_n}) + excluded ({excl_n}) != total_raw ({raw_n}).",
                    "fix": "Reconcile raw, excluded/missing, and plotted sample counts.",
                })
    err_def = manifest.get("error_bar_definition")
    if err_def is None or str(err_def).strip() == "":
        findings.append({
            "severity": "warning",
            "code": "unspecified_error_bar_definition",
            "message": "error_bar_definition is unspecified in manifest.",
            "fix": "Explicitly state '95% CI', 'SD', 'SEM', 'IQR', or 'none' in both legend/caption and manifest.",
        })
    # Check for NaN/Inf in plotted_statistics
    stats_str = json.dumps(manifest.get("plotted_statistics", {}), allow_nan=True)
    if re.search(r"\b(NaN|Infinity|-Infinity)\b", stats_str):
        findings.append({
            "severity": "error",
            "code": "non_finite_plotted_statistic",
            "message": "Manifest plotted_statistics contains NaN or Infinity.",
            "fix": "Drop or handle missing/invalid values cleanly before computing summary statistics.",
        })
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description="Advisory visual, accessibility, font, and manifest inspector.")
    parser.add_argument("--image", type=Path, required=True, help="Rendered PNG image path.")
    parser.add_argument("--vector", type=Path, action="append", default=[], help="Optional PDF/SVG path(s).")
    parser.add_argument("--manifest", type=Path, default=None, help="Optional figure manifest JSON path.")
    parser.add_argument("--preset", type=str, default=None, help="Target journal preset name.")
    parser.add_argument("--out", type=Path, default=None, help="Optional output inspection JSON path.")
    args = parser.parse_args()

    rules = load_rules()
    all_findings: List[Dict[str, str]] = []
    manifest_obj: Optional[Dict[str, Any]] = None

    if args.manifest and args.manifest.exists():
        manifest_obj = json.loads(args.manifest.read_text(encoding="utf-8"))
        all_findings.extend(inspect_manifest(manifest_obj, rules))

    preset_name = args.preset or (manifest_obj.get("journal_preset") if manifest_obj else None)
    preset_spec = rules.get("journal_presets", {}).get(preset_name) if preset_name else None

    png_metrics: Dict[str, Any] = {}
    if args.image.exists():
        png_metrics, f_png = inspect_png_visual(args.image, preset_spec)
        all_findings.extend(f_png)
    else:
        all_findings.append({
            "severity": "error",
            "code": "missing_png",
            "message": f"PNG image not found: {args.image}",
            "fix": "Run the plotting script to export PNG at >=300 DPI.",
        })

    vector_reports: List[Dict[str, Any]] = []
    for vp in args.vector:
        if vp.exists():
            v_info, f_vec = inspect_vector_file(vp)
            vector_reports.append(v_info)
            all_findings.extend(f_vec)
        else:
            all_findings.append({
                "severity": "warning",
                "code": "missing_vector_file",
                "message": f"Vector file not found: {vp}",
                "fix": "Export PDF or SVG alongside PNG.",
            })

    palette_audit: Optional[Dict[str, Any]] = None
    if manifest_obj:
        pal = manifest_obj.get("palette", [])
        cmap = manifest_obj.get("colormap")
        red = manifest_obj.get("redundant_encoding", "none")
        palette_audit = audit_palette_accessibility(pal, redundant_encoding=red, colormap=cmap, rules=rules)
        all_findings.extend(palette_audit.pop("findings", []))

    n_err = sum(1 for f in all_findings if f["severity"] == "error")
    n_warn = sum(1 for f in all_findings if f["severity"] == "warning")
    status = "needs_attention" if n_err > 0 else ("pass_with_warnings" if n_warn > 0 else "pass")

    report = {
        "image": str(args.image),
        "preset": preset_name,
        "status": status,
        "error_count": n_err,
        "warning_count": n_warn,
        "png_metrics": png_metrics,
        "vector_checks": vector_reports,
        "palette_accessibility": palette_audit,
        "findings": all_findings,
    }

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"[inspect_figure] {args.image.name}: status={status} errors={n_err} warnings={n_warn}")
    if png_metrics:
        print(
            f"[inspect_figure] size={png_metrics['width_px']}x{png_metrics['height_px']}px "
            f"dpi={png_metrics['dpi_metadata']} whitespace={png_metrics['whitespace_ratio']:.2f} "
            f"edge_ink={png_metrics['edge_ink_ratios']}"
        )
    if palette_audit and palette_audit.get("min_deuteranopia_distance") is not None:
        print(
            f"[inspect_figure] cvd_min_dist: deut={palette_audit['min_deuteranopia_distance']:.3f} "
            f"prot={palette_audit['min_protanopia_distance']:.3f} "
            f"gray_dY={palette_audit['min_grayscale_luminance_delta']:.3f}"
        )
    for f in all_findings[:6]:
        print(f"  - [{f['severity'].upper()}] {f['code']}: {f['message']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
