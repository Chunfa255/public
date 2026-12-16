#!/usr/bin/env python3
"""Data-bound scientific figure generator with automated visual layout self-check.

Generates 300-DPI publication-style PNG figures directly from cleaned CSV data and
statistical analysis outputs, then inspects text bounding boxes (overlap/clipping)
and saved pixel buffers (blank canvas / border clipping) to emit concise advisory alerts.
"""

from __future__ import annotations

import argparse
import datetime
import decimal
import json
import math
import re
import sys
import textwrap
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.dont_write_bytecode = True

import matplotlib

matplotlib.use("Agg")  # Headless sandbox safe
import matplotlib.font_manager as fm
import matplotlib.image as mpimg
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

try:
    from scipy import stats  # type: ignore
except ImportError:
    stats = None  # type: ignore

QC_COL_SUFFIXES = ("__censored_raw", "__unit", "__outlier_flag", "__raw_orig_unit", "__imputed_flag")
QC_EXACT_NAMES = {"__duplicate_flag"}

# Colorblind-safe Okabe-Ito palette
OKABE_ITO = [
    "#0072B2",  # Blue
    "#D55E00",  # Vermilion
    "#009E73",  # Bluish green
    "#CC79A7",  # Reddish purple
    "#E69F00",  # Orange
    "#56B4E9",  # Sky blue
    "#F0E442",  # Yellow
    "#333333",  # Charcoal
]

BASE_LATIN_FONTS = ["DejaVu Sans", "Arial", "Liberation Sans"]
CJK_FONT_CANDIDATES = [
    "Noto Sans CJK SC",
    "Noto Sans CJK JP",
    "WenQuanYi Micro Hei",
    "WenQuanYi Zen Hei",
    "Microsoft YaHei",
    "SimHei",
    "PingFang SC",
    "Source Han Sans SC",
]
CJK_RE = re.compile(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]")
_AVAILABLE_CJK_FONTS: Optional[List[str]] = None


def _get_available_cjk_fonts() -> List[str]:
    global _AVAILABLE_CJK_FONTS
    if _AVAILABLE_CJK_FONTS is None:
        installed = {f.name for f in fm.fontManager.ttflist}
        _AVAILABLE_CJK_FONTS = [name for name in CJK_FONT_CANDIDATES if name in installed]
    return _AVAILABLE_CJK_FONTS


def configure_fonts_for_texts(texts: List[str]) -> Optional[str]:
    """Use CJK-capable font when Chinese/CJK characters are present; return warning if CJK needed but no CJK font installed."""
    has_cjk = any(CJK_RE.search(str(t)) for t in texts if t is not None)
    cjk_fonts = _get_available_cjk_fonts()
    if has_cjk and cjk_fonts:
        plt.rcParams["font.sans-serif"] = cjk_fonts + BASE_LATIN_FONTS
        return None
    plt.rcParams["font.sans-serif"] = BASE_LATIN_FONTS + cjk_fonts
    if has_cjk and not cjk_fonts:
        return "CJK text detected but no CJK font installed; glyphs may render as missing boxes."
    return None


def sanitize_json(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_json(v) for v in obj]
    if isinstance(obj, np.ndarray):
        return [sanitize_json(v) for v in obj.tolist()]
    if obj is pd.NA or obj is pd.NaT:
        return None
    if isinstance(obj, (pd.Timestamp, datetime.datetime, datetime.date)):
        return obj.isoformat()
    if isinstance(obj, decimal.Decimal):
        f = float(obj)
        return f if math.isfinite(f) else None
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        f = float(obj)
        return f if math.isfinite(f) else None
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    return obj


def detect_numeric_columns(df: pd.DataFrame) -> List[str]:
    cols: List[str] = []
    for c in df.columns:
        cs = str(c)
        if cs in QC_EXACT_NAMES or cs.endswith(QC_COL_SUFFIXES):
            continue
        if pd.api.types.is_bool_dtype(df[c]):
            continue
        if pd.api.types.is_numeric_dtype(df[c]):
            cols.append(cs)
            continue
        s_non_empty = df[c].dropna()
        s_non_empty = s_non_empty[s_non_empty.astype(str).str.strip() != ""]
        if len(s_non_empty) == 0:
            continue
        coerced = pd.to_numeric(s_non_empty, errors="coerce")
        n_fin = int(np.isfinite(coerced.to_numpy(dtype=float, na_value=np.nan)).sum())
        if n_fin >= max(1, int(0.5 * len(s_non_empty))):
            cols.append(cs)
    return cols


def _resolve_figsize(cfg: Dict[str, Any], default_w: float, default_h: float) -> Tuple[float, float]:
    fs = cfg.get("figsize")
    if isinstance(fs, (list, tuple)) and len(fs) == 2:
        try:
            w, h = float(fs[0]), float(fs[1])
            if math.isfinite(w) and math.isfinite(h) and 2.0 <= w <= 24.0 and 2.0 <= h <= 24.0:
                return w, h
        except Exception:
            pass
    return default_w, default_h


def load_tabular_file(data_path: Path) -> pd.DataFrame:
    """Load CSV/TSV preserving literal categorical labels ('None', 'NA', 'ND') via keep_default_na=False."""
    if data_path.stat().st_size == 0:
        return pd.DataFrame()
    raw_bytes = data_path.read_bytes()
    used_enc = "utf-8-sig"
    for enc in ("utf-8-sig", "utf-8", "gb18030", "cp1252", "latin1"):
        try:
            raw_bytes.decode(enc)
            used_enc = enc
            break
        except UnicodeDecodeError:
            continue
    sep = "\t" if data_path.suffix.lower() == ".tsv" else ","
    try:
        return pd.read_csv(data_path, sep=sep, encoding=used_enc, keep_default_na=False, na_values=[""])
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


plt.rcParams.update(
    {
        "font.sans-serif": BASE_LATIN_FONTS + CJK_FONT_CANDIDATES,
        "axes.unicode_minus": False,
        "figure.dpi": 150,
        "savefig.dpi": 300,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.grid": True,
        "grid.alpha": 0.25,
        "grid.linestyle": "--",
        "axes.titlesize": 12,
        "axes.labelsize": 10.5,
        "xtick.labelsize": 9.5,
        "ytick.labelsize": 9.5,
    }
)


def _boxes_overlap(b1, b2, pad: float = 1.0) -> bool:
    return not (
        b1.x1 - pad <= b2.x0
        or b2.x1 - pad <= b1.x0
        or b1.y1 - pad <= b2.y0
        or b2.y1 - pad <= b1.y0
    )


def audit_figure_and_png(fig: plt.Figure, png_path: Path, extra_warnings: Optional[List[str]] = None) -> Dict[str, Any]:
    """Check text bbox overlap/clipping on canvas and pixel integrity of rendered PNG."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    fig_bbox = fig.get_window_extent(renderer=renderer)
    # Plots are saved with bbox_inches="tight", so compare against the actual saved tight canvas bounds
    try:
        tb_in = fig.get_tightbbox(renderer)
        if tb_in is not None:
            tb_px = tb_in.transformed(fig.dpi_scale_trans)
            canvas_bbox = matplotlib.transforms.Bbox.union([fig_bbox, tb_px])
        else:
            canvas_bbox = fig_bbox
    except Exception:
        canvas_bbox = fig_bbox

    # Collect active (in-range) tick label artists to ignore Matplotlib's off-axis spare ticks
    # and group same-axis rotated tick labels so diagonal AABBs don't trigger false overlaps
    ignored_ticks = set()
    tick_group_map: Dict[int, Tuple[str, int, float, float]] = {}
    for ax in fig.axes:
        xlo, xhi = sorted(ax.get_xlim())
        ylo, yhi = sorted(ax.get_ylim())
        x_trans = ax.get_xaxis_transform()
        y_trans = ax.get_yaxis_transform()
        for tick in ax.xaxis.get_major_ticks() + ax.xaxis.get_minor_ticks():
            loc = tick.get_loc()
            if loc < xlo - 1e-9 or loc > xhi + 1e-9:
                ignored_ticks.add(tick.label1)
                ignored_ticks.add(tick.label2)
            else:
                anchor_x = float(x_trans.transform((loc, 0.0))[0])
                tick_group_map[id(tick.label1)] = ("xtick", id(ax), float(tick.label1.get_rotation() or 0.0), anchor_x)
                tick_group_map[id(tick.label2)] = ("xtick", id(ax), float(tick.label2.get_rotation() or 0.0), anchor_x)
        for tick in ax.yaxis.get_major_ticks() + ax.yaxis.get_minor_ticks():
            loc = tick.get_loc()
            if loc < ylo - 1e-9 or loc > yhi + 1e-9:
                ignored_ticks.add(tick.label1)
                ignored_ticks.add(tick.label2)
            else:
                anchor_y = float(y_trans.transform((0.0, loc))[1])
                tick_group_map[id(tick.label1)] = ("ytick", id(ax), float(tick.label1.get_rotation() or 0.0), anchor_y)
                tick_group_map[id(tick.label2)] = ("ytick", id(ax), float(tick.label2.get_rotation() or 0.0), anchor_y)

    text_boxes: List[Tuple[str, Any, Optional[Tuple[str, int, float, float]], float]] = []
    out_of_bounds: List[str] = []
    for txt in fig.findobj(match=matplotlib.text.Text):
        if txt in ignored_ticks:
            continue
        content = txt.get_text().strip()
        if not content or not txt.get_visible():
            continue
        try:
            bb = txt.get_window_extent(renderer=renderer)
        except Exception:
            continue
        if bb.width <= 0 or bb.height <= 0:
            continue
        font_px = float(txt.get_fontsize()) * float(fig.dpi) / 72.0
        text_boxes.append((content[:40], bb, tick_group_map.get(id(txt)), font_px))
        if (
            bb.x0 < canvas_bbox.x0 - 2
            or bb.y0 < canvas_bbox.y0 - 2
            or bb.x1 > canvas_bbox.x1 + 2
            or bb.y1 > canvas_bbox.y1 + 2
        ):
            out_of_bounds.append(content[:40])

    overlaps: List[str] = []
    for i in range(len(text_boxes)):
        lbl_i, bb_i, grp_i, fs_i = text_boxes[i]
        for j in range(i + 1, len(text_boxes)):
            lbl_j, bb_j, grp_j, fs_j = text_boxes[j]
            # For same-axis rotated xticklabels (e.g. 22-45 deg on heatmaps), check tick anchor pitch instead of naive AABB
            if (
                grp_i is not None
                and grp_j is not None
                and grp_i[0] == "xtick"
                and grp_j[0] == "xtick"
                and grp_i[1] == grp_j[1]
                and abs(grp_i[2]) >= 15.0
                and abs(grp_j[2]) >= 15.0
            ):
                min_pitch = 0.72 * max(fs_i, fs_j)
                if abs(grp_i[3] - grp_j[3]) < min_pitch:
                    overlaps.append(f"'{lbl_i}' <-> '{lbl_j}'")
            elif _boxes_overlap(bb_i, bb_j):
                overlaps.append(f"'{lbl_i}' <-> '{lbl_j}'")
            if len(overlaps) >= 8:
                break
        if len(overlaps) >= 8:
            break

    # Pixel checks on saved PNG
    img = mpimg.imread(str(png_path))
    h, w = img.shape[0], img.shape[1]
    rgb = img[:, :, :3]
    if rgb.max() > 1.0:
        rgb = rgb / 255.0
    non_white = np.any(rgb < 0.96, axis=2)
    ink_ratio = float(np.mean(non_white))

    border_mask = np.zeros((h, w), dtype=bool)
    bw = max(2, min(4, h // 200))
    border_mask[:bw, :] = True
    border_mask[-bw:, :] = True
    border_mask[:, :bw] = True
    border_mask[:, -bw:] = True
    border_ink_ratio = float(np.mean(non_white[border_mask]))

    warnings: List[str] = list(extra_warnings or [])
    if ink_ratio < 0.008:
        warnings.append(f"Nearly blank canvas (ink_ratio={ink_ratio:.4f}).")
    if border_ink_ratio > 0.05:
        warnings.append(f"High ink density on outer border ({border_ink_ratio:.3f}); possible label/axis clipping.")
    if out_of_bounds:
        warnings.append(f"Text artists extend past figure canvas: {out_of_bounds[:5]}")
    if overlaps:
        warnings.append(f"Potential text overlaps detected: {overlaps[:5]}")

    return {
        "png_path": str(png_path),
        "pixels": [int(w), int(h)],
        "file_bytes": int(png_path.stat().st_size),
        "ink_ratio": round(ink_ratio, 4),
        "border_ink_ratio": round(border_ink_ratio, 4),
        "text_artists_checked": len(text_boxes),
        "overlaps": overlaps,
        "out_of_bounds": out_of_bounds,
        "warnings": warnings,
        "status": "ok" if not warnings else "needs_visual_review",
    }


def make_group_plot(df: pd.DataFrame, cfg: Dict[str, Any], out_path: Path) -> Dict[str, Any]:
    xcol, ycol = cfg.get("x"), cfg.get("y")
    if not xcol or not ycol or xcol not in df.columns or ycol not in df.columns:
        return {"status": "missing_column", "png_path": str(out_path), "warnings": [f"Missing column(s): x={xcol}, y={ycol}"]}
    if xcol == ycol:
        return {"status": "invalid_arguments", "png_path": str(out_path), "warnings": ["x and y columns must be distinct for group plot."]}
    sub = df[[xcol, ycol]].copy()
    sub[ycol] = pd.to_numeric(sub[ycol], errors="coerce")
    sub = sub.dropna(subset=[xcol, ycol])
    sub = sub[np.isfinite(sub[ycol].to_numpy(dtype=float))]
    if sub.empty:
        return {"status": "empty_data", "png_path": str(out_path), "warnings": ["No valid rows for group plot."]}

    groups = sorted(sub[xcol].astype(str).unique().tolist())
    data_list = [sub.loc[sub[xcol].astype(str) == g, ycol].to_numpy(dtype=float) for g in groups]

    title_txt = cfg.get("title") or f"{ycol} by {xcol}"
    subtitle = cfg.get("subtitle") or "Box: median & IQR | Points: observations | Diamond: mean ± 95% CI"
    font_warn = configure_fonts_for_texts([title_txt, subtitle, cfg.get("xlabel") or xcol, cfg.get("ylabel") or ycol] + groups)

    max_lbl_len = max((len(g) for g in groups), default=0)
    def_w = min(max(6.8, 1.55 * len(groups) + 2.2), 12.5)
    def_h = 5.6 if (len(groups) > 5 or max_lbl_len > 15) else 5.2
    fig, ax = plt.subplots(figsize=_resolve_figsize(cfg, def_w, def_h), constrained_layout=True)

    positions = np.arange(1, len(groups) + 1)
    bp = ax.boxplot(
        data_list,
        positions=positions,
        widths=0.40,
        patch_artist=True,
        showfliers=False,
        medianprops={"color": "#111111", "linewidth": 1.8},
        whiskerprops={"color": "#444444", "linewidth": 1.2},
        capprops={"color": "#444444", "linewidth": 1.2},
    )
    rng = np.random.default_rng(42)
    for idx, (patch, arr, pos) in enumerate(zip(bp["boxes"], data_list, positions)):
        color = OKABE_ITO[idx % len(OKABE_ITO)]
        patch.set_facecolor(color)
        patch.set_alpha(0.28)
        patch.set_edgecolor(color)
        patch.set_linewidth(1.5)
        jitter = rng.uniform(-0.13, 0.13, size=len(arr))
        ax.scatter(
            np.full(len(arr), pos) + jitter,
            arr,
            color=color,
            alpha=0.65,
            s=22 if len(arr) <= 150 else 10,
            edgecolors="white",
            linewidths=0.35,
            zorder=3,
        )
        # Overlay mean ± 95% CI diamond
        m = float(np.mean(arr))
        if len(arr) > 1 and np.std(arr, ddof=1) > 0:
            se = float(np.std(arr, ddof=1) / np.sqrt(len(arr)))
            t_mult = float(stats.t.ppf(0.975, df=len(arr) - 1)) if stats is not None else 1.959964
            ci = t_mult * se
            if not math.isfinite(ci):
                ci = 0.0
        else:
            ci = 0.0
        ax.errorbar(
            pos + 0.24,
            m,
            yerr=ci,
            fmt="D",
            color="#111111",
            markersize=5,
            capsize=3.5,
            linewidth=1.3,
            zorder=4,
            label="Mean ± 95% CI" if idx == 0 else None,
        )

    need_rotate = len(groups) > 5 or max_lbl_len > 15
    xlabels = [f"{textwrap.fill(g, 16)}\n(n={len(arr)})" for g, arr in zip(groups, data_list)]
    ax.set_xlim(0.45, len(groups) + 0.65)
    ax.set_xticks(positions)
    ax.set_xticklabels(xlabels, rotation=22 if need_rotate else 0, ha="right" if need_rotate else "center")
    ax.set_xlabel(cfg.get("xlabel") or xcol)
    ax.set_ylabel(cfg.get("ylabel") or ycol)
    ax.set_title(f"{title_txt}\n{subtitle}", pad=10)
    ax.legend(loc="best", frameon=True, framealpha=0.9, fontsize=8.8)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=300, bbox_inches="tight", pad_inches=0.20)
    audit = audit_figure_and_png(fig, out_path, extra_warnings=[font_warn] if font_warn else None)
    plt.close(fig)
    return audit


def make_scatter_plot(df: pd.DataFrame, cfg: Dict[str, Any], out_path: Path) -> Dict[str, Any]:
    xcol, ycol = cfg.get("x"), cfg.get("y")
    if not xcol or not ycol or xcol not in df.columns or ycol not in df.columns:
        return {"status": "missing_column", "png_path": str(out_path), "warnings": [f"Missing column(s): x={xcol}, y={ycol}"]}
    hue = cfg.get("hue")
    use_hue = bool(hue and hue in df.columns and hue not in (xcol, ycol))
    cols = list(dict.fromkeys([xcol, ycol] + ([hue] if use_hue else [])))
    sub = df[cols].copy()
    sub[xcol] = pd.to_numeric(sub[xcol], errors="coerce")
    sub[ycol] = pd.to_numeric(sub[ycol], errors="coerce")
    sub = sub.dropna(subset=[xcol, ycol])
    sub = sub[np.isfinite(sub[xcol].to_numpy(dtype=float)) & np.isfinite(sub[ycol].to_numpy(dtype=float))]
    if sub.empty:
        return {"status": "empty_data", "png_path": str(out_path), "warnings": ["No valid rows for scatter plot."]}

    hue_labels: List[str] = []
    if use_hue:
        sub[hue] = sub[hue].where(sub[hue].notna(), "(Missing)").astype(str)
        hue_labels = sorted(sub[hue].unique().tolist())

    title_txt = cfg.get("title") or f"{ycol} vs {xcol} (n={len(sub)})"
    font_warn = configure_fonts_for_texts([title_txt, cfg.get("xlabel") or xcol, cfg.get("ylabel") or ycol, hue or ""] + hue_labels)

    def_w = 8.4 if len(hue_labels) > 5 else 7.2
    fig, ax = plt.subplots(figsize=_resolve_figsize(cfg, def_w, 5.2), constrained_layout=True)
    if use_hue:
        for idx, gval in enumerate(hue_labels):
            gdf = sub[sub[hue] == gval]
            ax.scatter(
                gdf[xcol],
                gdf[ycol],
                color=OKABE_ITO[idx % len(OKABE_ITO)],
                alpha=0.72,
                s=28 if len(gdf) <= 200 else 14,
                edgecolors="white",
                linewidths=0.35,
                label=f"{gval} (n={len(gdf)})",
            )
    else:
        ax.scatter(
            sub[xcol],
            sub[ycol],
            color=OKABE_ITO[0],
            alpha=0.68,
            s=26 if len(sub) <= 250 else 12,
            edgecolors="white",
            linewidths=0.35,
            label=f"Observations (n={len(sub)})",
        )

    # Fit OLS trend line + 95% mean confidence band
    x_arr = sub[xcol].to_numpy(dtype=float)
    y_arr = sub[ycol].to_numpy(dtype=float)
    if len(x_arr) >= 3 and np.std(x_arr, ddof=1) > 0:
        if stats is not None:
            slope, intercept, r_val, p_val, _ = stats.linregress(x_arr, y_arr)
            t_crit = float(stats.t.ppf(0.975, df=len(x_arr) - 2))
        else:
            slope, intercept = [float(v) for v in np.polyfit(x_arr, y_arr, 1)]
            r_val = float(np.corrcoef(x_arr, y_arr)[0, 1]) if np.std(y_arr, ddof=1) > 0 else float("nan")
            p_val = float("nan")
            t_crit = 1.959964
        if math.isfinite(slope) and math.isfinite(intercept):
            x_grid = np.linspace(np.min(x_arr), np.max(x_arr), 120)
            y_grid = intercept + slope * x_grid
            resid = y_arr - (intercept + slope * x_arr)
            s_err = np.sqrt(np.sum(resid ** 2) / (len(x_arr) - 2))
            ssx = float(np.sum((x_arr - np.mean(x_arr)) ** 2))
            if ssx > 0:
                se_line = s_err * np.sqrt(1.0 / len(x_arr) + (x_grid - np.mean(x_arr)) ** 2 / ssx)
                r_str = f"{r_val:.3f}" if math.isfinite(r_val) else "NA"
                p_str = f"{p_val:.2e}" if math.isfinite(p_val) else "NA"
                ax.plot(x_grid, y_grid, color="#222222", linewidth=1.8, label=f"OLS fit (r={r_str}, p={p_str})")
                ax.fill_between(x_grid, y_grid - t_crit * se_line, y_grid + t_crit * se_line, color="#222222", alpha=0.12, label="95% CI of mean")

    if len(hue_labels) > 5:
        ax.legend(title=hue if use_hue else None, frameon=True, framealpha=0.9, fontsize=8.2, bbox_to_anchor=(1.02, 1.0), loc="upper left")
    else:
        ax.legend(title=hue if use_hue else None, frameon=True, framealpha=0.9, fontsize=8.5, loc="best")

    ax.set_xlabel(cfg.get("xlabel") or xcol)
    ax.set_ylabel(cfg.get("ylabel") or ycol)
    ax.set_title(title_txt, pad=10)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=300, bbox_inches="tight", pad_inches=0.20)
    audit = audit_figure_and_png(fig, out_path, extra_warnings=[font_warn] if font_warn else None)
    plt.close(fig)
    return audit


def make_corr_heatmap(df: pd.DataFrame, cfg: Dict[str, Any], out_path: Path) -> Dict[str, Any]:
    raw_cols = cfg.get("columns")
    truncated_note = None
    if raw_cols:
        cols = list(dict.fromkeys(c for c in raw_cols if c in df.columns))
    else:
        all_num = detect_numeric_columns(df)
        if len(all_num) > 20:
            truncated_note = f"Auto-selected first 20 of {len(all_num)} numeric columns for heatmap readability."
        cols = all_num[:20]
    if len(cols) < 2:
        return {"status": "insufficient_columns", "png_path": str(out_path), "warnings": ["Need >=2 numeric columns."]}
    num = df[cols].apply(pd.to_numeric, errors="coerce")
    method = cfg.get("method", "spearman")
    corr = num.corr(method=method)
    vals = corr.to_numpy()
    if np.all(np.isnan(vals)):
        return {"status": "empty_data", "png_path": str(out_path), "warnings": ["Correlation matrix is all-NaN (insufficient non-constant data)."]}

    title_txt = cfg.get("title") or f"{method.title()} Correlation Matrix (n={len(num)}, complete={len(num.dropna())})"
    font_warn = configure_fonts_for_texts([title_txt] + cols)

    size = max(5.8, 0.72 * len(cols) + 2.2)
    def_w, def_h = min(size, 13.5), min(size * 0.90, 11.5)
    fig, ax = plt.subplots(figsize=_resolve_figsize(cfg, def_w, def_h), constrained_layout=True)
    im = ax.imshow(vals, cmap="coolwarm", vmin=-1.0, vmax=1.0, aspect="equal")
    cbar = fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04)
    cbar.set_label(f"{method.title()} correlation")

    disp_cols = [c if len(c) <= 22 else c[:19] + "..." for c in cols]
    tick_fs = 8.2 if len(cols) >= 10 else 9.2
    ax.set_xticks(np.arange(len(cols)))
    ax.set_yticks(np.arange(len(cols)))
    ax.set_xticklabels(disp_cols, rotation=35, ha="right", fontsize=tick_fs)
    ax.set_yticklabels(disp_cols, fontsize=tick_fs)
    ax.grid(False)
    for spine in ax.spines.values():
        spine.set_visible(True)

    cell_fs = max(6.0, min(8.8, 78.0 / max(len(cols), 1)))
    for i in range(len(cols)):
        for j in range(len(cols)):
            v = vals[i, j]
            if not np.isnan(v):
                txt_color = "white" if abs(v) > 0.58 else "#111111"
                ax.text(j, i, f"{v:.2f}", ha="center", va="center", color=txt_color, fontsize=cell_fs)

    ax.set_title(title_txt, pad=10)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=300, bbox_inches="tight", pad_inches=0.20)
    extra = [w for w in (font_warn,) if w]
    audit = audit_figure_and_png(fig, out_path, extra_warnings=extra)
    if truncated_note:
        audit["note"] = truncated_note
    plt.close(fig)
    return audit


def make_hist_plot(df: pd.DataFrame, cfg: Dict[str, Any], out_path: Path) -> Dict[str, Any]:
    col = cfg.get("x")
    if not col or col not in df.columns:
        return {"status": "missing_column", "png_path": str(out_path), "warnings": [f"Missing column: {col}"]}
    s = pd.to_numeric(df[col], errors="coerce").dropna()
    s = s[np.isfinite(s.to_numpy(dtype=float))]
    if s.empty:
        return {"status": "empty_data", "png_path": str(out_path), "warnings": ["No valid numeric data."]}

    title_txt = cfg.get("title") or f"Distribution of {col} (n={len(s)})"
    font_warn = configure_fonts_for_texts([title_txt, cfg.get("xlabel") or col])

    fig, ax = plt.subplots(figsize=_resolve_figsize(cfg, 7.0, 4.8), constrained_layout=True)
    bins_arg: Any = 1 if s.nunique() <= 1 else "auto"
    ax.hist(s, bins=bins_arg, color=OKABE_ITO[0], alpha=0.65, edgecolor="white", linewidth=0.6)
    mean_v, med_v = float(s.mean()), float(s.median())
    ax.axvline(mean_v, color=OKABE_ITO[1], linestyle="--", linewidth=1.8, label=f"Mean = {mean_v:.3g}")
    ax.axvline(med_v, color=OKABE_ITO[2], linestyle="-", linewidth=1.8, label=f"Median = {med_v:.3g}")
    ax.set_xlabel(cfg.get("xlabel") or col)
    ax.set_ylabel("Frequency (count)")
    ax.set_title(title_txt, pad=10)
    ax.legend(frameon=True, framealpha=0.9, fontsize=9.0)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=300, bbox_inches="tight", pad_inches=0.20)
    audit = audit_figure_and_png(fig, out_path, extra_warnings=[font_warn] if font_warn else None)
    plt.close(fig)
    return audit


def make_paired_plot(df: pd.DataFrame, cfg: Dict[str, Any], out_path: Path) -> Dict[str, Any]:
    """Paired slope plot supporting wide (col_a/col_b or x/y) AND long (target, group, id_col, level_a, level_b)."""
    target = cfg.get("target")
    group_col = cfg.get("group")
    id_col = cfg.get("id_col")
    if target and group_col and id_col:
        missing = [c for c in (target, group_col, id_col) if c not in df.columns]
        if missing:
            return {"status": "missing_column", "png_path": str(out_path), "warnings": [f"Missing long paired columns: {missing}"]}
        if len({target, group_col, id_col}) < 3:
            return {"status": "invalid_arguments", "png_path": str(out_path), "warnings": ["target, group, and id_col must be distinct."]}
        sub = df[[id_col, group_col, target]].copy()
        sub[target] = pd.to_numeric(sub[target], errors="coerce")
        sub = sub.dropna(subset=[id_col, group_col, target])
        level_a, level_b = cfg.get("level_a"), cfg.get("level_b")
        if level_a is None or level_b is None:
            uniq = sorted(sub[group_col].astype(str).unique().tolist())
            if len(uniq) != 2:
                return {"status": "ambiguous_levels", "png_path": str(out_path), "warnings": [f"Need 2 levels for paired plot, found {uniq}."]}
            level_a, level_b = uniq[0], uniq[1]
        label_a, label_b = str(level_a), str(level_b)
        if label_a == label_b:
            return {"status": "invalid_arguments", "png_path": str(out_path), "warnings": ["level_a and level_b must be distinct."]}
        sub["_grp_str"] = sub[group_col].astype(str)
        if label_a not in set(sub["_grp_str"]) or label_b not in set(sub["_grp_str"]):
            try:
                fa, fb = float(level_a), float(level_b)
                num_g = pd.to_numeric(sub[group_col], errors="coerce")
                sub = sub.loc[(num_g == fa) | (num_g == fb)].copy()
                sub["_grp_str"] = np.where(pd.to_numeric(sub[group_col], errors="coerce") == fa, label_a, label_b)
            except Exception:
                pass
        piv = sub[sub["_grp_str"].isin([label_a, label_b])].pivot_table(
            index=id_col, columns="_grp_str", values=target, aggfunc="mean"
        )
        if label_a not in piv.columns or label_b not in piv.columns:
            return {"status": "empty_data", "png_path": str(out_path), "warnings": [f"Paired levels '{label_a}' / '{label_b}' not found."]}
        piv = piv[[label_a, label_b]].dropna()
        a = piv[label_a].to_numpy(dtype=float)
        b = piv[label_b].to_numpy(dtype=float)
        default_ylabel = str(target)
    else:
        col_a, col_b = cfg.get("col_a") or cfg.get("x"), cfg.get("col_b") or cfg.get("y")
        if not col_a or not col_b or col_a not in df.columns or col_b not in df.columns:
            return {"status": "missing_column", "png_path": str(out_path), "warnings": [f"Missing paired columns: {col_a}, {col_b}"]}
        if col_a == col_b:
            return {"status": "invalid_arguments", "png_path": str(out_path), "warnings": ["col_a and col_b must be distinct."]}
        sub = df[[col_a, col_b]].apply(pd.to_numeric, errors="coerce").dropna()
        a = sub[col_a].to_numpy(dtype=float)
        b = sub[col_b].to_numpy(dtype=float)
        label_a, label_b = str(col_a), str(col_b)
        default_ylabel = "Value"

    fin = np.isfinite(a) & np.isfinite(b)
    a, b = a[fin], b[fin]
    if len(a) == 0:
        return {"status": "empty_data", "png_path": str(out_path), "warnings": ["No valid complete pairs for paired plot."]}

    title_txt = cfg.get("title") or f"Paired Comparison: {label_a} vs {label_b} (n={len(a)} pairs)"
    font_warn = configure_fonts_for_texts([title_txt, label_a, label_b, cfg.get("ylabel") or default_ylabel])

    fig, ax = plt.subplots(figsize=_resolve_figsize(cfg, 6.8, 5.0), constrained_layout=True)
    for va, vb in zip(a, b):
        ax.plot([0, 1], [va, vb], color="#888888", alpha=0.45, linewidth=0.9, zorder=2)
    ax.scatter(np.zeros(len(a)), a, color=OKABE_ITO[0], s=30, alpha=0.8, edgecolors="white", linewidths=0.4, zorder=3, label=label_a)
    ax.scatter(np.ones(len(b)), b, color=OKABE_ITO[1], s=30, alpha=0.8, edgecolors="white", linewidths=0.4, zorder=3, label=label_b)
    ax.plot([0, 1], [float(np.mean(a)), float(np.mean(b))], color="#111111", marker="D", markersize=6.5, linewidth=2.0, zorder=4, label="Mean trajectory")
    ax.set_xlim(-0.35, 1.35)
    ax.set_xticks([0, 1])
    ax.set_xticklabels([f"{label_a}\n(n={len(a)})", f"{label_b}\n(n={len(b)})"])
    ax.set_ylabel(cfg.get("ylabel") or default_ylabel)
    ax.set_title(title_txt, pad=10)
    ax.legend(frameon=True, framealpha=0.9, fontsize=8.8, loc="best")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=300, bbox_inches="tight", pad_inches=0.20)
    audit = audit_figure_and_png(fig, out_path, extra_warnings=[font_warn] if font_warn else None)
    plt.close(fig)
    return audit


def run_single_plot(df: pd.DataFrame, cfg: Dict[str, Any], out_path: Path) -> Dict[str, Any]:
    kind = cfg.get("kind", "group")
    try:
        if kind in ("group", "box"):
            return make_group_plot(df, cfg, out_path)
        if kind == "scatter":
            return make_scatter_plot(df, cfg, out_path)
        if kind == "corr":
            return make_corr_heatmap(df, cfg, out_path)
        if kind == "hist":
            return make_hist_plot(df, cfg, out_path)
        if kind == "paired":
            return make_paired_plot(df, cfg, out_path)
        return {"status": "unsupported_kind", "kind": kind, "png_path": str(out_path)}
    except Exception as exc:
        plt.close("all")
        return {"status": "plot_error", "kind": kind, "png_path": str(out_path), "warnings": [f"Plot failed: {exc}"]}


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate scientific PNG plots and run automated visual checks.")
    parser.add_argument("--data", required=True, help="Cleaned CSV input path")
    parser.add_argument("--spec", default=None, help="JSON spec listing one or more plots")
    parser.add_argument("--kind", default="group", choices=["group", "box", "scatter", "corr", "hist", "paired"])
    parser.add_argument("--x", default=None, help="X column (group or numeric feature)")
    parser.add_argument("--y", default=None, help="Y column (numeric target)")
    parser.add_argument("--hue", default=None, help="Optional grouping column for scatter")
    parser.add_argument("--id-col", default=None, help="Subject/pair ID column for long-format --kind paired")
    parser.add_argument("--level-a", default=None, help="First condition level for long-format --kind paired")
    parser.add_argument("--level-b", default=None, help="Second condition level for long-format --kind paired")
    parser.add_argument("--columns", default=None, help="Comma-separated columns for corr heatmap")
    parser.add_argument("--title", default=None)
    parser.add_argument("--xlabel", default=None)
    parser.add_argument("--ylabel", default=None)
    parser.add_argument("--out-dir", default="/app/output/figures", help="Output directory for PNGs")
    parser.add_argument("--out", default=None, help="Explicit single PNG output path")
    parser.add_argument("--out-audit", default="/app/work/plot_audit.json", help="Visual audit JSON output path")
    args = parser.parse_args()

    out_audit_path = Path(args.out_audit)
    out_audit_path.parent.mkdir(parents=True, exist_ok=True)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        df = load_tabular_file(Path(args.data))
    except Exception as exc:
        summary = {"status": "load_error", "error": str(exc), "n_figures": 0, "figures": []}
        out_audit_path.write_text(json.dumps(sanitize_json(summary), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        print(f"[plot_and_check] ERROR loading {args.data}: {exc}")
        return 0
    audits: List[Dict[str, Any]] = []

    if args.spec:
        try:
            spec = json.loads(Path(args.spec).read_text(encoding="utf-8-sig"))
            if not isinstance(spec, dict):
                raise ValueError(f"Plot spec JSON must be an object, got {type(spec).__name__}.")
            plots = spec.get("plots") or []
            if not isinstance(plots, list):
                raise ValueError("Plot spec 'plots' field must be a list.")
        except Exception as exc:
            summary = {"status": "spec_error", "spec_path": str(args.spec), "error": str(exc), "n_figures": 0, "figures": []}
            out_audit_path.write_text(json.dumps(sanitize_json(summary), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
            print(f"[plot_and_check] SPEC ERROR: {exc}")
            return 0
        for idx, pcfg in enumerate(plots):
            if not isinstance(pcfg, dict):
                audits.append({"status": "plot_error", "warnings": [f"Plot entry {idx} is not a JSON object."]})
                continue
            fname = pcfg.get("filename") or f"fig_{idx+1}_{pcfg.get('kind', 'plot')}.png"
            out_png = out_dir / fname
            audits.append(run_single_plot(df, pcfg, out_png))
    else:
        cfg: Dict[str, Any] = {
            "kind": args.kind,
            "x": args.x,
            "y": args.y,
            "hue": args.hue,
            "target": args.y if args.id_col else None,
            "group": args.x if args.id_col else None,
            "id_col": args.id_col,
            "level_a": args.level_a,
            "level_b": args.level_b,
            "columns": [c.strip() for c in args.columns.split(",") if c.strip()] if args.columns else None,
            "title": args.title,
            "xlabel": args.xlabel,
            "ylabel": args.ylabel,
        }
        out_png = Path(args.out) if args.out else (out_dir / f"fig_{args.kind}.png")
        audits.append(run_single_plot(df, cfg, out_png))

    summary = {
        "status": "ok" if all(a.get("status") == "ok" for a in audits) else "review_recommended",
        "n_figures": len(audits),
        "figures": audits,
    }
    out_audit_path.write_text(json.dumps(sanitize_json(summary), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")

    n_warn = sum(len(a.get("warnings") or []) for a in audits)
    print(f"[plot_and_check] generated={len(audits)} visual_warnings={n_warn} -> {out_audit_path}")
    for a in audits:
        if a.get("warnings"):
            print(f"  ! {Path(a['png_path']).name}: {'; '.join(a['warnings'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
