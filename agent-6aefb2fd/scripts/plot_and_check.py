#!/usr/bin/env python3
"""Data-bound scientific figure generator with automated visual layout self-check.

Generates 300-DPI publication-style PNG figures directly from cleaned CSV data and
statistical analysis outputs, then inspects text bounding boxes (overlap/clipping)
and saved pixel buffers (blank canvas / border clipping) to emit concise advisory alerts.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import matplotlib

matplotlib.use("Agg")  # Headless sandbox safe
import matplotlib.image as mpimg
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy import stats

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

plt.rcParams.update(
    {
        "font.sans-serif": ["DejaVu Sans", "Noto Sans CJK SC", "SimHei", "Arial", "Liberation Sans"],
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


def audit_figure_and_png(fig: plt.Figure, png_path: Path) -> Dict[str, Any]:
    """Check text bbox overlap/clipping on canvas and pixel integrity of rendered PNG."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    fig_bbox = fig.get_window_extent(renderer=renderer)

    # Collect active (in-range) tick label artists to ignore Matplotlib's off-axis spare ticks
    ignored_ticks = set()
    for ax in fig.axes:
        xlo, xhi = sorted(ax.get_xlim())
        ylo, yhi = sorted(ax.get_ylim())
        for tick in ax.xaxis.get_major_ticks() + ax.xaxis.get_minor_ticks():
            loc = tick.get_loc()
            if loc < xlo - 1e-9 or loc > xhi + 1e-9:
                ignored_ticks.add(tick.label1)
                ignored_ticks.add(tick.label2)
        for tick in ax.yaxis.get_major_ticks() + ax.yaxis.get_minor_ticks():
            loc = tick.get_loc()
            if loc < ylo - 1e-9 or loc > yhi + 1e-9:
                ignored_ticks.add(tick.label1)
                ignored_ticks.add(tick.label2)

    text_boxes: List[Tuple[str, Any]] = []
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
        text_boxes.append((content[:40], bb))
        if (
            bb.x0 < fig_bbox.x0 - 2
            or bb.y0 < fig_bbox.y0 - 2
            or bb.x1 > fig_bbox.x1 + 2
            or bb.y1 > fig_bbox.y1 + 2
        ):
            out_of_bounds.append(content[:40])

    overlaps: List[str] = []
    for i in range(len(text_boxes)):
        for j in range(i + 1, len(text_boxes)):
            if _boxes_overlap(text_boxes[i][1], text_boxes[j][1]):
                overlaps.append(f"'{text_boxes[i][0]}' <-> '{text_boxes[j][0]}'")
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

    warnings: List[str] = []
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
    xcol, ycol = cfg["x"], cfg["y"]
    sub = df[[xcol, ycol]].copy()
    sub[ycol] = pd.to_numeric(sub[ycol], errors="coerce")
    sub = sub.dropna(subset=[xcol, ycol])
    if sub.empty:
        return {"status": "empty_data", "png_path": str(out_path), "warnings": ["No valid rows for group plot."]}

    groups = sorted(sub[xcol].astype(str).unique().tolist())
    data_list = [sub.loc[sub[xcol].astype(str) == g, ycol].to_numpy(dtype=float) for g in groups]

    fig_w = max(6.8, 1.5 * len(groups) + 2.2)
    fig, ax = plt.subplots(figsize=(min(fig_w, 12.0), 5.2), constrained_layout=True)

    positions = np.arange(1, len(groups) + 1)
    bp = ax.boxplot(
        data_list,
        positions=positions,
        widths=0.42,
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
        jitter = rng.uniform(-0.14, 0.14, size=len(arr))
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
            ci = float(stats.t.ppf(0.975, df=len(arr) - 1) * se)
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

    xlabels = [f"{g}\n(n={len(arr)})" for g, arr in zip(groups, data_list)]
    ax.set_xticks(positions)
    ax.set_xticklabels(xlabels, rotation=15 if len(groups) > 5 else 0)
    ax.set_xlabel(cfg.get("xlabel") or xcol)
    ax.set_ylabel(cfg.get("ylabel") or ycol)
    subtitle = cfg.get("subtitle") or "Box: median & IQR | Points: observations | Diamond: mean ± 95% CI"
    ax.set_title(f"{cfg.get('title') or f'{ycol} by {xcol}'}\n{subtitle}", pad=10)
    ax.legend(loc="best", frameon=True, framealpha=0.9, fontsize=8.8)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=300, bbox_inches="tight", pad_inches=0.18)
    audit = audit_figure_and_png(fig, out_path)
    plt.close(fig)
    return audit


def make_scatter_plot(df: pd.DataFrame, cfg: Dict[str, Any], out_path: Path) -> Dict[str, Any]:
    xcol, ycol = cfg["x"], cfg["y"]
    hue = cfg.get("hue")
    cols = [xcol, ycol] + ([hue] if hue and hue in df.columns else [])
    sub = df[cols].copy()
    sub[xcol] = pd.to_numeric(sub[xcol], errors="coerce")
    sub[ycol] = pd.to_numeric(sub[ycol], errors="coerce")
    sub = sub.dropna(subset=[xcol, ycol])
    if sub.empty:
        return {"status": "empty_data", "png_path": str(out_path), "warnings": ["No valid rows for scatter plot."]}

    fig, ax = plt.subplots(figsize=(7.2, 5.2), constrained_layout=True)
    if hue and hue in sub.columns:
        for idx, (gval, gdf) in enumerate(sub.groupby(hue, sort=True)):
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
        ax.legend(title=hue, frameon=True, framealpha=0.9, fontsize=8.8, loc="best")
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
        slope, intercept, r_val, p_val, _ = stats.linregress(x_arr, y_arr)
        x_grid = np.linspace(np.min(x_arr), np.max(x_arr), 120)
        y_grid = intercept + slope * x_grid
        resid = y_arr - (intercept + slope * x_arr)
        s_err = np.sqrt(np.sum(resid ** 2) / (len(x_arr) - 2))
        t_crit = stats.t.ppf(0.975, df=len(x_arr) - 2)
        se_line = s_err * np.sqrt(1.0 / len(x_arr) + (x_grid - np.mean(x_arr)) ** 2 / np.sum((x_arr - np.mean(x_arr)) ** 2))
        ax.plot(x_grid, y_grid, color="#222222", linewidth=1.8, label=f"OLS fit (r={r_val:.3f}, p={p_val:.2e})")
        ax.fill_between(x_grid, y_grid - t_crit * se_line, y_grid + t_crit * se_line, color="#222222", alpha=0.12, label="95% CI of mean")
        ax.legend(frameon=True, framealpha=0.9, fontsize=8.5, loc="best")

    ax.set_xlabel(cfg.get("xlabel") or xcol)
    ax.set_ylabel(cfg.get("ylabel") or ycol)
    ax.set_title(cfg.get("title") or f"{ycol} vs {xcol} (n={len(sub)})", pad=10)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=300, bbox_inches="tight", pad_inches=0.18)
    audit = audit_figure_and_png(fig, out_path)
    plt.close(fig)
    return audit


def make_corr_heatmap(df: pd.DataFrame, cfg: Dict[str, Any], out_path: Path) -> Dict[str, Any]:
    cols = cfg.get("columns") or list(df.select_dtypes(include=[np.number]).columns)[:12]
    cols = [c for c in cols if c in df.columns]
    if len(cols) < 2:
        return {"status": "insufficient_columns", "png_path": str(out_path), "warnings": ["Need >=2 numeric columns."]}
    num = df[cols].apply(pd.to_numeric, errors="coerce")
    method = cfg.get("method", "spearman")
    corr = num.corr(method=method)

    size = max(5.6, 0.72 * len(cols) + 1.8)
    fig, ax = plt.subplots(figsize=(min(size, 11.5), min(size * 0.88, 10.0)), constrained_layout=True)
    im = ax.imshow(corr.to_numpy(), cmap="coolwarm", vmin=-1.0, vmax=1.0, aspect="auto")
    cbar = fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04)
    cbar.set_label(f"{method.title()} correlation")

    ax.set_xticks(np.arange(len(cols)))
    ax.set_yticks(np.arange(len(cols)))
    ax.set_xticklabels(cols, rotation=35, ha="right")
    ax.set_yticklabels(cols)
    ax.grid(False)
    for spine in ax.spines.values():
        spine.set_visible(True)

    vals = corr.to_numpy()
    for i in range(len(cols)):
        for j in range(len(cols)):
            v = vals[i, j]
            if not np.isnan(v):
                txt_color = "white" if abs(v) > 0.58 else "#111111"
                ax.text(j, i, f"{v:.2f}", ha="center", va="center", color=txt_color, fontsize=8.5)

    ax.set_title(cfg.get("title") or f"{method.title()} Correlation Matrix (n={len(num)})", pad=10)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=300, bbox_inches="tight", pad_inches=0.18)
    audit = audit_figure_and_png(fig, out_path)
    plt.close(fig)
    return audit


def make_hist_plot(df: pd.DataFrame, cfg: Dict[str, Any], out_path: Path) -> Dict[str, Any]:
    col = cfg["x"]
    s = pd.to_numeric(df[col], errors="coerce").dropna()
    if s.empty:
        return {"status": "empty_data", "png_path": str(out_path), "warnings": ["No valid numeric data."]}

    fig, ax = plt.subplots(figsize=(7.0, 4.8), constrained_layout=True)
    ax.hist(s, bins="auto", color=OKABE_ITO[0], alpha=0.65, edgecolor="white", linewidth=0.6)
    mean_v, med_v = float(s.mean()), float(s.median())
    ax.axvline(mean_v, color=OKABE_ITO[1], linestyle="--", linewidth=1.8, label=f"Mean = {mean_v:.3g}")
    ax.axvline(med_v, color=OKABE_ITO[2], linestyle="-", linewidth=1.8, label=f"Median = {med_v:.3g}")
    ax.set_xlabel(cfg.get("xlabel") or col)
    ax.set_ylabel("Frequency (count)")
    ax.set_title(cfg.get("title") or f"Distribution of {col} (n={len(s)})", pad=10)
    ax.legend(frameon=True, framealpha=0.9, fontsize=9.0)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=300, bbox_inches="tight", pad_inches=0.18)
    audit = audit_figure_and_png(fig, out_path)
    plt.close(fig)
    return audit


def run_single_plot(df: pd.DataFrame, cfg: Dict[str, Any], out_path: Path) -> Dict[str, Any]:
    kind = cfg.get("kind", "group")
    if kind in ("group", "box"):
        return make_group_plot(df, cfg, out_path)
    if kind == "scatter":
        return make_scatter_plot(df, cfg, out_path)
    if kind == "corr":
        return make_corr_heatmap(df, cfg, out_path)
    if kind == "hist":
        return make_hist_plot(df, cfg, out_path)
    return {"status": "unsupported_kind", "kind": kind, "png_path": str(out_path)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate scientific PNG plots and run automated visual checks.")
    parser.add_argument("--data", required=True, help="Cleaned CSV input path")
    parser.add_argument("--spec", default=None, help="JSON spec listing one or more plots")
    parser.add_argument("--kind", default="group", choices=["group", "box", "scatter", "corr", "hist"])
    parser.add_argument("--x", default=None, help="X column (group or numeric feature)")
    parser.add_argument("--y", default=None, help="Y column (numeric target)")
    parser.add_argument("--hue", default=None, help="Optional grouping column for scatter")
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

    df = pd.read_csv(args.data)
    audits: List[Dict[str, Any]] = []

    if args.spec:
        spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
        plots = spec.get("plots") or []
        for idx, pcfg in enumerate(plots):
            fname = pcfg.get("filename") or f"fig_{idx+1}_{pcfg.get('kind', 'plot')}.png"
            out_png = out_dir / fname
            audits.append(run_single_plot(df, pcfg, out_png))
    else:
        cfg: Dict[str, Any] = {
            "kind": args.kind,
            "x": args.x,
            "y": args.y,
            "hue": args.hue,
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
    out_audit_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    n_warn = sum(len(a.get("warnings") or []) for a in audits)
    print(f"[plot_and_check] generated={len(audits)} visual_warnings={n_warn} -> {out_audit_path}")
    for a in audits:
        if a.get("warnings"):
            print(f"  ! {Path(a['png_path']).name}: {'; '.join(a['warnings'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
