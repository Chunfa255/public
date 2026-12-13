#!/usr/bin/env python3
"""Step 4: Generate publication-grade 300 DPI statistical figures with lightweight non-blocking layout audit."""

from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import font_manager  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from scipy import stats  # noqa: E402


PALETTE = ["#0072B2", "#E69F00", "#009E73", "#D55E00", "#CC79A7", "#56B4E9", "#F0E442", "#4D4D4D"]


def configure_fonts() -> str:
    preferred = [
        "DejaVu Sans",
        "Noto Sans CJK SC",
        "WenQuanYi Zen Hei",
        "SimHei",
        "Microsoft YaHei",
        "Arial Unicode MS",
    ]
    available = {f.name for f in font_manager.fontManager.ttflist}
    chosen = [f for f in preferred if f in available]
    if chosen:
        plt.rcParams["font.sans-serif"] = chosen + ["DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["figure.dpi"] = 150
    plt.rcParams["savefig.dpi"] = 300
    return chosen[0] if chosen else "DejaVu Sans"


def sanitize_filename(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_")[:80] or "figure"


def fmt_p(p: float | None) -> str:
    if p is None or math.isnan(p):
        return "p=NA"
    if p <= 0 or p < 1e-16:
        return "p<1e-16"
    if p < 1e-4:
        return f"p={p:.2e}"
    return f"p={p:.4f}"


def check_figure_layout(fig: plt.Figure, png_path: Path) -> dict[str, Any]:
    """Non-blocking layout and readability audit on rendered matplotlib figure."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    fig_bb = fig.bbox
    bboxes = []
    # Collect active (in-range) tick labels plus all other visible Text objects
    skipped_ticks = set()
    for ax in fig.axes:
        x0, x1 = sorted(ax.get_xlim())
        y0, y1 = sorted(ax.get_ylim())
        for tick in ax.xaxis.get_major_ticks() + ax.xaxis.get_minor_ticks():
            loc = tick.get_loc()
            if loc < x0 - 1e-9 or loc > x1 + 1e-9:
                skipped_ticks.add(tick.label1)
                skipped_ticks.add(tick.label2)
        for tick in ax.yaxis.get_major_ticks() + ax.yaxis.get_minor_ticks():
            loc = tick.get_loc()
            if loc < y0 - 1e-9 or loc > y1 + 1e-9:
                skipped_ticks.add(tick.label1)
                skipped_ticks.add(tick.label2)

    for txt in fig.findobj(match=plt.Text):
        if txt in skipped_ticks:
            continue
        s = txt.get_text().strip()
        if not s or not txt.get_visible():
            continue
        try:
            bb = txt.get_window_extent(renderer=renderer)
            if bb.width > 1 and bb.height > 1 and bb.overlaps(fig_bb):
                bboxes.append((s[:30], bb))
        except Exception:
            continue

    overlaps = []
    for i in range(len(bboxes)):
        for j in range(i + 1, len(bboxes)):
            inter = bboxes[i][1].intersection(bboxes[i][1], bboxes[j][1])
            if inter is not None:
                min_area = min(bboxes[i][1].width * bboxes[i][1].height, bboxes[j][1].width * bboxes[j][1].height)
                if min_area > 0 and (inter.width * inter.height) / min_area > 0.15:
                    overlaps.append(f"'{bboxes[i][0]}' <-> '{bboxes[j][0]}'")

    size_bytes = png_path.stat().st_size if png_path.exists() else 0
    img = plt.imread(str(png_path)) if png_path.exists() else None
    height, width = (int(img.shape[0]), int(img.shape[1])) if img is not None else (0, 0)
    non_white_ratio = 0.0
    if img is not None:
        rgb = img[..., :3]
        non_white_ratio = float(np.mean(np.any(rgb < 0.98, axis=-1)))

    warnings = []
    if size_bytes < 5000:
        warnings.append("File size unusually small (<5KB)")
    if non_white_ratio < 0.01:
        warnings.append("Image appears mostly blank (<1% non-white pixels)")
    if overlaps:
        warnings.append(f"Detected {len(overlaps)} potential text overlap(s): {overlaps[:3]}")

    return {
        "file": str(png_path),
        "size_bytes": size_bytes,
        "width_px": width,
        "height_px": height,
        "non_white_ratio": round(non_white_ratio, 4),
        "text_overlaps": overlaps[:5],
        "warnings": warnings,
        "passed": len(warnings) == 0,
    }


def plot_group_comparison(df: pd.DataFrame, analysis: dict[str, Any], out_dir: Path, seed: int) -> dict[str, Any] | None:
    target, group = analysis.get("target"), analysis.get("group")
    if not target or not group or target not in df.columns or group not in df.columns:
        return None
    sub = df[[target, group]].copy()
    sub[target] = pd.to_numeric(sub[target], errors="coerce")
    sub = sub.dropna()
    if sub.empty:
        return None

    groups = sorted(sub[group].astype(str).unique().tolist())
    data_list = [sub.loc[sub[group].astype(str) == g, target].to_numpy(dtype=float) for g in groups]
    unit = analysis.get("unit")
    unit_lbl = f" ({unit})" if (unit and unit != "unspecified") else ""

    fig_w = max(6.8, 1.45 * len(groups) + 2.5)
    fig, ax = plt.subplots(figsize=(fig_w, 5.0))
    rng = np.random.default_rng(seed)

    bp = ax.boxplot(
        data_list,
        positions=np.arange(len(groups)),
        widths=0.45,
        patch_artist=True,
        showfliers=False,
        medianprops={"color": "#111111", "linewidth": 2.0},
        whiskerprops={"color": "#444444", "linewidth": 1.2},
        capprops={"color": "#444444", "linewidth": 1.2},
    )
    for i, patch in enumerate(bp["boxes"]):
        patch.set_facecolor(PALETTE[i % len(PALETTE)])
        patch.set_alpha(0.35)
        patch.set_edgecolor(PALETTE[i % len(PALETTE)])
        patch.set_linewidth(1.4)

    # Jittered raw observations + Mean ± 95% CI marker
    for i, arr in enumerate(data_list):
        jitter = rng.uniform(-0.14, 0.14, size=len(arr))
        ax.scatter(
            np.full(len(arr), i) + jitter,
            arr,
            color=PALETTE[i % len(PALETTE)],
            alpha=0.55,
            s=22,
            edgecolors="white",
            linewidths=0.35,
            zorder=3,
        )
        mean = float(np.mean(arr))
        if len(arr) > 1:
            se = float(np.std(arr, ddof=1)) / math.sqrt(len(arr))
            ci_half = float(stats.t.ppf(0.975, df=len(arr) - 1)) * se if se > 0 else 0.0
        else:
            ci_half = 0.0
        ax.errorbar(
            i + 0.27,
            mean,
            yerr=ci_half,
            fmt="D",
            color="#111111",
            ecolor="#111111",
            markersize=5.5,
            capsize=3.5,
            linewidth=1.5,
            zorder=5,
            label="Mean ± 95% CI" if i == 0 else None,
        )

    tick_labels = [f"{g}\n(n={len(arr)})" for g, arr in zip(groups, data_list)]
    ax.set_xticks(np.arange(len(groups)))
    ax.set_xticklabels(tick_labels, fontsize=9.5)
    ax.set_ylabel(f"{target}{unit_lbl}", fontsize=10.5, fontweight="bold")
    ax.set_xlabel(group, fontsize=10.5, fontweight="bold")
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)

    # Subtitle with exact primary test & effect size
    pm = analysis.get("recommended_primary_method", "")
    pr = analysis.get("primary_result") or {}
    p_txt = fmt_p(pr.get("p_value"))
    es = analysis.get("effect_sizes") or {}
    es_txt = ""
    if "hedges_g_pooled" in es:
        g_val = es["hedges_g_pooled"].get("value")
        cd_val = (es.get("cliffs_delta_and_rank_biserial_r") or {}).get("value")
        es_txt = f" | Hedges' g={g_val:.3f}, Cliff's δ={cd_val:.3f}" if (g_val is not None and cd_val is not None) else ""
    elif "omega_squared" in es:
        om = (es.get("omega_squared") or {}).get("value")
        ep = (es.get("epsilon_squared_kw") or {}).get("value")
        es_txt = f" | ω²={om:.3f}, ε²={ep:.3f}" if (om is not None and ep is not None) else ""

    ax.set_title(f"{target} by {group}\nPrimary: {pm}, {p_txt}{es_txt}", fontsize=10.5, pad=12)
    ax.legend(loc="best", frameon=True, framealpha=0.85, fontsize=8.5)
    fig.tight_layout()

    fname = f"group_comparison_{sanitize_filename(target)}_by_{sanitize_filename(group)}.png"
    out_path = out_dir / fname
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    audit = check_figure_layout(fig, out_path)
    plt.close(fig)
    audit["chart_type"] = "group_comparison_box_jitter_ci"
    audit["analysis"] = analysis.get("name")
    return audit


def plot_distribution_qq(df: pd.DataFrame, col: str, unit: str | None, out_dir: Path) -> dict[str, Any] | None:
    vals = pd.to_numeric(df[col], errors="coerce").dropna().to_numpy(dtype=float)
    if len(vals) < 5 or float(np.std(vals, ddof=1)) == 0.0:
        return None
    unit_lbl = f" ({unit})" if (unit and unit != "unspecified") else ""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(9.4, 4.2))

    ax1.hist(vals, bins="auto", density=True, color="#0072B2", alpha=0.45, edgecolor="white")
    xs = np.linspace(float(np.min(vals)), float(np.max(vals)), 200)
    try:
        kde = stats.gaussian_kde(vals)
        ax1.plot(xs, kde(xs), color="#0072B2", linewidth=2.0, label="KDE")
    except Exception:
        pass
    ax1.axvline(float(np.mean(vals)), color="#D55E00", linestyle="--", linewidth=1.5, label=f"Mean={np.mean(vals):.3g}")
    ax1.axvline(float(np.median(vals)), color="#009E73", linestyle="-.", linewidth=1.5, label=f"Median={np.median(vals):.3g}")
    ax1.set_xlabel(f"{col}{unit_lbl}", fontsize=10)
    ax1.set_ylabel("Density", fontsize=10)
    ax1.set_title(f"Distribution of {col} (n={len(vals)})", fontsize=10.5)
    ax1.legend(fontsize=8.5, frameon=True)
    ax1.grid(axis="y", linestyle="--", alpha=0.3)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)

    (osm, osr), (slope, intercept, r_qq) = stats.probplot(vals, dist="norm")
    ax2.scatter(osm, osr, s=18, alpha=0.65, color="#0072B2", edgecolors="none")
    ax2.plot(osm, slope * osm + intercept, color="#D55E00", linewidth=1.6, label=f"Normal line (r={r_qq:.3f})")
    ax2.set_xlabel("Theoretical Quantiles", fontsize=10)
    ax2.set_ylabel(f"Sample Quantiles{unit_lbl}", fontsize=10)
    ax2.set_title(f"Normal Q-Q Diagnostic: {col}", fontsize=10.5)
    ax2.legend(fontsize=8.5, frameon=True)
    ax2.grid(linestyle="--", alpha=0.3)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)

    fig.tight_layout()
    out_path = out_dir / f"dist_qq_{sanitize_filename(col)}.png"
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    audit = check_figure_layout(fig, out_path)
    plt.close(fig)
    audit["chart_type"] = "distribution_and_qq"
    audit["column"] = col
    return audit


def plot_scatter_correlation(df: pd.DataFrame, pair_res: dict[str, Any], units: dict[str, str], out_dir: Path) -> dict[str, Any] | None:
    if pair_res.get("status") != "ok":
        return None
    x_name, y_name = [p.strip() for p in pair_res["pair"].split(" vs ", 1)]
    if x_name not in df.columns or y_name not in df.columns:
        return None
    sub = pd.DataFrame({"x": pd.to_numeric(df[x_name], errors="coerce"), "y": pd.to_numeric(df[y_name], errors="coerce")}).dropna()
    if len(sub) < 3:
        return None
    x = sub["x"].to_numpy(dtype=float)
    y = sub["y"].to_numpy(dtype=float)

    fig, ax = plt.subplots(figsize=(6.8, 4.8))
    ax.scatter(x, y, s=22, alpha=0.55, color="#0072B2", edgecolors="white", linewidths=0.3)

    # OLS fit + 95% confidence band of mean response
    slope, intercept = np.polyfit(x, y, 1)
    xs = np.linspace(float(np.min(x)), float(np.max(x)), 150)
    ys = slope * xs + intercept
    y_hat = slope * x + intercept
    s_err = math.sqrt(float(np.sum((y - y_hat) ** 2)) / max(1, len(x) - 2))
    x_mean = float(np.mean(x))
    sxx = float(np.sum((x - x_mean) ** 2))
    if sxx > 0 and len(x) > 2:
        t_val = float(stats.t.ppf(0.975, df=len(x) - 2))
        ci_band = t_val * s_err * np.sqrt(1.0 / len(x) + ((xs - x_mean) ** 2) / sxx)
        ax.fill_between(xs, ys - ci_band, ys + ci_band, color="#D55E00", alpha=0.18, label="95% CI of OLS mean fit")
    ax.plot(xs, ys, color="#D55E00", linewidth=2.0, label="OLS linear fit")

    ux = f" ({units[x_name]})" if units.get(x_name) else ""
    uy = f" ({units[y_name]})" if units.get(y_name) else ""
    pr = pair_res["pearson"]
    sr = pair_res["spearman"]
    ax.set_xlabel(f"{x_name}{ux}", fontsize=10.5, fontweight="bold")
    ax.set_ylabel(f"{y_name}{uy}", fontsize=10.5, fontweight="bold")
    ax.set_title(
        f"{y_name} vs {x_name} (n={len(x)})\n"
        f"Pearson r={pr['r']:.3f} ({fmt_p(pr['p_value'])}) | Spearman ρ={sr['rho']:.3f} ({fmt_p(sr['p_value'])})",
        fontsize=10.2,
        pad=10,
    )
    ax.legend(loc="best", fontsize=8.5, frameon=True)
    ax.grid(linestyle="--", alpha=0.3)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    fig.tight_layout()

    out_path = out_dir / f"scatter_{sanitize_filename(x_name)}_vs_{sanitize_filename(y_name)}.png"
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    audit = check_figure_layout(fig, out_path)
    plt.close(fig)
    audit["chart_type"] = "scatter_regression_ci"
    audit["pair"] = pair_res["pair"]
    return audit


def plot_effect_forest(stats_payload: dict[str, Any], out_dir: Path) -> dict[str, Any] | None:
    items: list[tuple[str, float, float, float]] = []
    for a in stats_payload.get("analyses", []):
        es = a.get("effect_sizes") or {}
        if "hedges_g_pooled" in es:
            val = es["hedges_g_pooled"].get("value")
            ci = es["hedges_g_pooled"].get("ci95_analytic") or es["hedges_g_pooled"].get("ci95_bootstrap")
            if val is not None and ci and len(ci) == 2:
                items.append((f"{a.get('name')} (Hedges' g)", float(val), float(ci[0]), float(ci[1])))
        if "omega_squared" in es:
            val = es["omega_squared"].get("value")
            ci = es["omega_squared"].get("ci95_bootstrap")
            if val is not None and ci and len(ci) == 2:
                items.append((f"{a.get('name')} (ω²)", float(val), float(ci[0]), float(ci[1])))
        if a.get("type") == "correlate":
            for pr in a.get("pairs", [])[:6]:
                if pr.get("status") == "ok":
                    m = pr.get("recommended_primary_method")
                    if m == "pearson_r" and pr["pearson"].get("ci95_fisher_z"):
                        ci = pr["pearson"]["ci95_fisher_z"]
                        items.append((f"{pr['pair']} (r)", float(pr["pearson"]["r"]), float(ci[0]), float(ci[1])))
                    elif pr["spearman"].get("ci95_bootstrap"):
                        ci = pr["spearman"]["ci95_bootstrap"]
                        items.append((f"{pr['pair']} (ρ)", float(pr["spearman"]["rho"]), float(ci[0]), float(ci[1])))
    if not items:
        return None

    items = items[:12]
    fig, ax = plt.subplots(figsize=(8.0, max(3.6, 0.55 * len(items) + 1.4)))
    y_pos = np.arange(len(items))
    for i, (lbl, est, lo, hi) in enumerate(items):
        ax.errorbar(
            est,
            i,
            xerr=[[max(0.0, est - lo)], [max(0.0, hi - est)]],
            fmt="o",
            color="#0072B2",
            ecolor="#0072B2",
            capsize=4,
            linewidth=1.8,
            markersize=6.5,
        )
        ax.annotate(
            f"{est:.3f} [{lo:.3f}, {hi:.3f}]",
            xy=(hi, i),
            xytext=(6, 0),
            textcoords="offset points",
            va="center",
            fontsize=8.5,
        )

    ax.axvline(0.0, color="#666666", linestyle="--", linewidth=1.1)
    ax.set_yticks(y_pos)
    ax.set_yticklabels([it[0] for it in items], fontsize=9)
    ax.invert_yaxis()
    x_min = min(it[2] for it in items)
    x_max = max(it[3] for it in items)
    span = max(0.2, x_max - x_min)
    ax.set_xlim(x_min - 0.12 * span, x_max + 0.45 * span)
    ax.set_xlabel("Effect Size Estimate with 95% CI", fontsize=10, fontweight="bold")
    ax.set_title("Summary of Effect Sizes and 95% Confidence Intervals", fontsize=11, pad=10)
    ax.grid(axis="x", linestyle="--", alpha=0.3)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    fig.tight_layout()

    out_path = out_dir / "effect_size_forest.png"
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    audit = check_figure_layout(fig, out_path)
    plt.close(fig)
    audit["chart_type"] = "effect_size_forest"
    return audit


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate statistical PNG figures with non-blocking layout audit.")
    parser.add_argument("--data", required=True, help="Cleaned CSV dataset")
    parser.add_argument("--stats", required=True, help="Path to stats_results.json from run_stats.py")
    parser.add_argument("--out-dir", default="/app/output/figures", help="Output directory for PNGs")
    parser.add_argument("--audit-out", default="/app/work/figure_audit.json", help="Output path for layout audit JSON")
    parser.add_argument("--max-figures", type=int, default=6, help="Maximum figures to generate")
    parser.add_argument("--seed", type=int, default=42, help="Seed for jitter reproducibility")
    args = parser.parse_args()

    font_used = configure_fonts()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    df = pd.read_csv(args.data)
    stats_payload = json.loads(Path(args.stats).read_text(encoding="utf-8"))
    units = stats_payload.get("units", {})

    audits: list[dict[str, Any]] = []
    plotted_qq: set[str] = set()
    # Reserve 1 slot for effect_size_forest if max_figures >= 2
    detail_cap = max(1, args.max_figures - 1) if args.max_figures >= 2 else args.max_figures

    for analysis in stats_payload.get("analyses", []):
        if len(audits) >= detail_cap:
            break
        atype = analysis.get("type")
        if atype == "compare_groups" and analysis.get("status") == "ok":
            res = plot_group_comparison(df, analysis, out_dir, args.seed)
            if res:
                audits.append(res)
            tgt = analysis.get("target")
            if tgt and tgt not in plotted_qq and len(audits) < detail_cap:
                qres = plot_distribution_qq(df, tgt, units.get(tgt), out_dir)
                if qres:
                    audits.append(qres)
                    plotted_qq.add(tgt)
        elif atype == "correlate":
            for pr in analysis.get("pairs", [])[:2]:
                if len(audits) >= detail_cap:
                    break
                sres = plot_scatter_correlation(df, pr, units, out_dir)
                if sres:
                    audits.append(sres)
        elif atype == "regress" and analysis.get("status") == "ok":
            tgt = analysis.get("target")
            if tgt and tgt not in plotted_qq and len(audits) < detail_cap:
                qres = plot_distribution_qq(df, tgt, units.get(tgt), out_dir)
                if qres:
                    audits.append(qres)
                    plotted_qq.add(tgt)

    if len(audits) < args.max_figures:
        fres = plot_effect_forest(stats_payload, out_dir)
        if fres:
            audits.append(fres)

    manifest = {
        "font_used": font_used,
        "figure_count": len(audits),
        "all_passed": all(a.get("passed", False) for a in audits),
        "figures": audits,
    }
    audit_path = Path(args.audit_out)
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    audit_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[make_figures] generated {len(audits)} figure(s) in {out_dir} | all_passed={manifest['all_passed']}")
    for a in audits:
        if a.get("warnings"):
            print(f"  - WARN {Path(a['file']).name}: {a['warnings']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
