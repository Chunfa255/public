#!/usr/bin/env python3
"""Reusable publication-grade scientific visualization toolkit for Matplotlib."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.font_manager as fm
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

try:
    from scipy import stats as sp_stats
except Exception:
    sp_stats = None

SCRIPT_DIR = Path(__file__).resolve().parent
RULES_PATH = SCRIPT_DIR.parent / "resources" / "viz_rules.json"


def load_rules() -> Dict[str, Any]:
    if RULES_PATH.exists():
        return json.loads(RULES_PATH.read_text(encoding="utf-8"))
    return {
        "journal_presets": {
            "nature_double": {
                "width_mm": 175.0,
                "width_in": 6.89,
                "default_height_in": 4.3,
                "min_font_pt": 8.0,
                "title_font_pt": 10.5,
                "label_font_pt": 9.0,
                "tick_font_pt": 8.0,
                "legend_font_pt": 8.0,
                "line_width": 1.35,
                "dpi": 300,
            }
        },
        "palettes": {
            "okabe_ito": ["#0072B2", "#E69F00", "#009E73", "#D55E00", "#CC79A7", "#56B4E9", "#332288", "#000000"],
            "markers": ["o", "s", "^", "D", "v", "P", "X", "*"],
            "linestyles": ["-", "--", "-.", ":"],
        },
        "missing_sentinels": {
            "text_tokens": ["", "na", "n/a", "nan", "null", "none", "missing"],
            "lod_tokens": ["nd", "n.d.", "<lod", "<loq", "bdl"],
            "numeric_sentinels": [-999, -9999, -999.0, -9999.0, 9999],
        },
        "cjk_font_candidates": ["Noto Sans CJK SC", "WenQuanYi Micro Hei", "Microsoft YaHei", "SimHei"],
    }


def get_palette(kind: str = "okabe_ito", n: Optional[int] = None) -> List[str]:
    rules = load_rules()
    pal = list(rules.get("palettes", {}).get(kind, rules["palettes"]["okabe_ito"]))
    if n is None:
        return pal
    if n <= len(pal):
        return pal[:n]
    return [pal[i % len(pal)] for i in range(n)]


def get_markers(n: int) -> List[str]:
    markers = load_rules().get("palettes", {}).get("markers", ["o", "s", "^", "D", "v", "P", "X", "*"])
    return [markers[i % len(markers)] for i in range(max(1, n))]


def get_linestyles(n: int) -> List[Any]:
    styles = ["-", "--", "-.", ":", (0, (3, 1, 1, 1)), (0, (5, 2)), (0, (1, 1)), "-"]
    return [styles[i % len(styles)] for i in range(max(1, n))]


def configure_publication_style(
    preset: str = "nature_double",
    cjk: str | bool = "auto",
    font_scale: float = 1.0,
) -> Dict[str, Any]:
    """Configure Matplotlib rcParams for journal-ready typography, vector embedding, and CJK fallback."""
    rules = load_rules()
    presets = rules.get("journal_presets", {})
    spec = presets.get(preset, presets.get("nature_double"))

    available_fonts = {f.name for f in fm.fontManager.ttflist}
    cjk_fonts = [f for f in rules.get("cjk_font_candidates", []) if f in available_fonts]
    base_sans = [f for f in ["DejaVu Sans", "Arial", "Liberation Sans", "Helvetica"] if f in available_fonts]
    if not base_sans:
        base_sans = ["DejaVu Sans"]

    use_cjk = bool(cjk is True and cjk_fonts)
    if use_cjk:
        font_chain = [cjk_fonts[0]] + [f for f in base_sans if f != cjk_fonts[0]]
    else:
        font_chain = base_sans

    s = float(font_scale)
    plt.rcParams.update({
        "font.family": "sans-serif",
        "font.sans-serif": font_chain,
        "mathtext.fontset": "dejavusans",
        "axes.unicode_minus": False,
        "pdf.fonttype": 42,
        "ps.fonttype": 42,
        "svg.fonttype": "none",
        "figure.dpi": 150,
        "savefig.dpi": spec["dpi"],
        "figure.facecolor": "white",
        "axes.facecolor": "white",
        "axes.edgecolor": "#222222",
        "axes.linewidth": 0.9,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.titlesize": round(spec["title_font_pt"] * s, 2),
        "axes.titleweight": "bold",
        "axes.titlepad": 7.0,
        "axes.labelsize": round(spec["label_font_pt"] * s, 2),
        "axes.labelpad": 5.0,
        "xtick.labelsize": round(spec["tick_font_pt"] * s, 2),
        "ytick.labelsize": round(spec["tick_font_pt"] * s, 2),
        "xtick.major.width": 0.8,
        "ytick.major.width": 0.8,
        "xtick.direction": "out",
        "ytick.direction": "out",
        "legend.fontsize": round(spec["legend_font_pt"] * s, 2),
        "legend.frameon": True,
        "legend.framealpha": 0.92,
        "legend.edgecolor": "#CCCCCC",
        "lines.linewidth": spec["line_width"],
        "grid.color": "#E2E6EA",
        "grid.linewidth": 0.65,
        "grid.alpha": 0.85,
        "axes.grid": True,
        "axes.axisbelow": True,
    })

    warning = None
    if cjk is True and not cjk_fonts:
        warning = "CJK requested but no CJK TTF/OTF font found; falling back to Latin sans-serif."

    return {
        "preset": preset,
        "width_in": spec["width_in"],
        "default_height_in": spec["default_height_in"],
        "dpi": spec["dpi"],
        "font_chain": font_chain,
        "cjk_available": bool(cjk_fonts),
        "warning": warning,
    }


def load_dataset(
    path: str | Path,
    sqlite_table: Optional[str] = None,
    sql_query: Optional[str] = None,
) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    """Load CSV/TSV/JSON/Excel/Parquet or SQLite table/query cleanly with provenance metadata."""
    p = Path(path)
    ext = p.suffix.lower()
    meta: Dict[str, Any] = {"source_path": str(p), "storage": ext.lstrip(".")}

    if ext in {".db", ".sqlite", ".sqlite3"}:
        conn = sqlite3.connect(str(p))
        try:
            if sql_query:
                query = sql_query
            else:
                if not sqlite_table:
                    cur = conn.cursor()
                    cur.execute(
                        "SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
                    )
                    rows = cur.fetchall()
                    if not rows:
                        raise ValueError(f"No user tables found in SQLite database: {p}")
                    sqlite_table = rows[0][0]
                query = f'SELECT * FROM "{sqlite_table}"'
            df = pd.read_sql_query(query, conn)
            meta["sqlite_table"] = sqlite_table
            meta["sql_query"] = query
            return df, meta
        finally:
            conn.close()

    if ext in {".csv", ".tsv"}:
        used_enc = "utf-8"
        raw_sample = ""
        for enc in ("utf-8-sig", "utf-8", "gb18030", "latin1"):
            try:
                with p.open("r", encoding=enc) as fh:
                    raw_sample = fh.read(8192)
                used_enc = enc
                break
            except UnicodeDecodeError:
                continue
        delim = "\t" if ext == ".tsv" else ","
        if ext == ".csv" and raw_sample:
            try:
                delim = csv.Sniffer().sniff(raw_sample, delimiters=",;\t|").delimiter
            except Exception:
                delim = ","
        df = pd.read_csv(p, sep=delim, encoding=used_enc, keep_default_na=False)
        meta["encoding"] = used_enc
        meta["delimiter"] = delim
        return df, meta

    if ext == ".json":
        obj = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(obj, list):
            return pd.DataFrame(obj), meta
        for key in ("data", "rows", "records", "items"):
            if isinstance(obj.get(key), list):
                meta["json_root_key"] = key
                return pd.DataFrame(obj[key]), meta
        raise ValueError(f"JSON file {p} does not contain a tabular list.")

    if ext == ".jsonl":
        recs = [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
        return pd.DataFrame(recs), meta

    if ext in {".xlsx", ".xls"}:
        return pd.read_excel(p), meta

    if ext == ".parquet":
        return pd.read_parquet(p), meta

    raise ValueError(f"Unsupported dataset format: {p}")


def clean_dataframe(
    df: pd.DataFrame,
    numeric_cols: Optional[Sequence[str]] = None,
    categorical_cols: Optional[Sequence[str]] = None,
    drop_exact_duplicates: bool = False,
) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    """Non-destructively normalize missing sentinels and optional duplicates with an audit trail.

    Never imputes missing or <LOD entries as 0.
    """
    rules = load_rules()
    sent = rules.get("missing_sentinels", {})
    text_tokens = {str(t).strip().lower() for t in sent.get("text_tokens", [])}
    lod_tokens = {str(t).strip().lower() for t in sent.get("lod_tokens", [])}
    num_sentinels = {float(v) for v in sent.get("numeric_sentinels", [])}

    out = df.copy()
    report: Dict[str, Any] = {
        "rows_raw": int(len(df)),
        "exact_duplicates_found": int(df.duplicated().sum()),
        "duplicates_dropped": 0,
        "columns": {},
    }

    if drop_exact_duplicates and report["exact_duplicates_found"] > 0:
        out = out.drop_duplicates().reset_index(drop=True)
        report["duplicates_dropped"] = report["rows_raw"] - int(len(out))

    target_num = list(numeric_cols) if numeric_cols is not None else []
    target_cat = list(categorical_cols) if categorical_cols is not None else []

    for col in out.columns:
        s = out[col]
        col_log: Dict[str, Any] = {}
        if col in target_num or (not target_num and col not in target_cat):
            s_str = s.astype(str).str.strip()
            s_low = s_str.str.lower()
            is_native_na = s.isna()
            is_text_na = (~is_native_na) & s_low.isin(text_tokens)
            is_lod = (~is_native_na) & s_low.isin(lod_tokens)
            parsed = pd.to_numeric(s_str.where(~(is_native_na | is_text_na | is_lod)), errors="coerce")
            valid_non_na = int((~(is_native_na | is_text_na | is_lod)).sum())
            if col in target_num or (valid_non_na > 0 and parsed.notna().sum() / valid_non_na >= 0.90):
                is_num_sent = parsed.isin(num_sentinels)
                cleaned = parsed.mask(is_num_sent, np.nan)
                out[col] = cleaned
                q25, q75 = cleaned.quantile(0.25), cleaned.quantile(0.75)
                iqr = float(q75 - q25) if pd.notna(q25) and pd.notna(q75) else 0.0
                iqr_out = int(((cleaned < q25 - 1.5 * iqr) | (cleaned > q75 + 1.5 * iqr)).sum()) if iqr > 0 else 0
                col_log = {
                    "type": "numeric",
                    "native_na": int(is_native_na.sum()),
                    "text_missing_to_nan": int(is_text_na.sum()),
                    "lod_tokens_to_nan": int(is_lod.sum()),
                    "numeric_sentinels_to_nan": int(is_num_sent.sum()),
                    "coerced_invalid_to_nan": int(valid_non_na - parsed.notna().sum()),
                    "iqr_outliers_flagged_not_dropped": iqr_out,
                    "n_valid": int(cleaned.notna().sum()),
                }
        if not col_log:
            s_str = s.astype(str).str.strip()
            s_low = s_str.str.lower()
            is_na = s.isna() | s_low.isin(text_tokens)
            out[col] = s_str.mask(is_na, np.nan)
            col_log = {
                "type": "categorical_or_text",
                "missing_to_nan": int(is_na.sum()),
                "n_unique": int(out[col].nunique(dropna=True)),
            }
        report["columns"][str(col)] = col_log

    report["rows_after_cleaning"] = int(len(out))
    return out, report


def _hedges_g(a: np.ndarray, b: np.ndarray) -> Optional[float]:
    n1, n2 = len(a), len(b)
    if n1 < 2 or n2 < 2:
        return None
    s1, s2 = np.var(a, ddof=1), np.var(b, ddof=1)
    sp = math.sqrt(((n1 - 1) * s1 + (n2 - 1) * s2) / (n1 + n2 - 2))
    if sp == 0:
        return 0.0
    d = (np.mean(a) - np.mean(b)) / sp
    j = 1.0 - 3.0 / (4.0 * (n1 + n2) - 9.0)
    return float(d * j)


def _cliffs_delta(a: np.ndarray, b: np.ndarray) -> Optional[float]:
    if len(a) == 0 or len(b) == 0:
        return None
    diff = a[:, None] - b[None, :]
    return float((np.sum(diff > 0) - np.sum(diff < 0)) / (len(a) * len(b)))


def compute_group_summary(
    df: pd.DataFrame,
    group_col: str,
    value_col: str,
    order: Optional[Sequence[Any]] = None,
) -> Dict[str, Any]:
    """Compute exact per-group descriptive statistics and parametric/nonparametric tests."""
    sub = df[[group_col, value_col]].dropna().copy()
    sub[value_col] = pd.to_numeric(sub[value_col], errors="coerce")
    sub = sub.dropna()
    groups = list(order) if order is not None else sorted(sub[group_col].unique().tolist(), key=lambda x: str(x))

    by_group: Dict[str, Dict[str, Any]] = {}
    arrays: List[np.ndarray] = []
    non_normal_any = False

    for g in groups:
        vals = sub.loc[sub[group_col] == g, value_col].to_numpy(dtype=float)
        n = int(len(vals))
        arrays.append(vals)
        if n == 0:
            continue
        mean_v = float(np.mean(vals))
        sd_v = float(np.std(vals, ddof=1)) if n > 1 else 0.0
        sem_v = sd_v / math.sqrt(n) if n > 1 else 0.0
        t_crit = float(sp_stats.t.ppf(0.975, df=n - 1)) if (sp_stats is not None and n > 1) else 1.96
        ci_half = t_crit * sem_v
        q25, med, q75 = [float(x) for x in np.percentile(vals, [25, 50, 75])]
        shapiro_p = None
        if sp_stats is not None and 3 <= n <= 5000:
            try:
                shapiro_p = float(sp_stats.shapiro(vals).pvalue)
                if shapiro_p < 0.05:
                    non_normal_any = True
            except Exception:
                pass
        by_group[str(g)] = {
            "n": n,
            "mean": round(mean_v, 6),
            "sd": round(sd_v, 6),
            "sem": round(sem_v, 6),
            "ci95_low": round(mean_v - ci_half, 6),
            "ci95_high": round(mean_v + ci_half, 6),
            "median": round(med, 6),
            "q25": round(q25, 6),
            "q75": round(q75, 6),
            "iqr": round(q75 - q25, 6),
            "min": round(float(np.min(vals)), 6),
            "max": round(float(np.max(vals)), 6),
            "shapiro_p": round(shapiro_p, 6) if shapiro_p is not None else None,
        }

    valid_arrays = [a for a in arrays if len(a) >= 2]
    test_summary: Dict[str, Any] = {"non_normal_detected": non_normal_any}
    if sp_stats is not None and len(valid_arrays) == 2:
        a, b = valid_arrays
        if non_normal_any or min(len(a), len(b)) < 15:
            stat, pval = sp_stats.mannwhitneyu(a, b, alternative="two-sided")
            eff = _cliffs_delta(a, b)
            test_summary.update({
                "test": "Mann-Whitney U",
                "statistic": round(float(stat), 6),
                "p_value": float(pval),
                "effect_size_name": "Cliff's delta",
                "effect_size": round(eff, 4) if eff is not None else None,
            })
        else:
            stat, pval = sp_stats.ttest_ind(a, b, equal_var=False)
            eff = _hedges_g(a, b)
            test_summary.update({
                "test": "Welch's t-test",
                "statistic": round(float(stat), 6),
                "p_value": float(pval),
                "effect_size_name": "Hedges' g",
                "effect_size": round(eff, 4) if eff is not None else None,
            })
    elif sp_stats is not None and len(valid_arrays) >= 3:
        n_total = sum(len(a) for a in valid_arrays)
        k = len(valid_arrays)
        if non_normal_any or min(len(a) for a in valid_arrays) < 15:
            stat, pval = sp_stats.kruskal(*valid_arrays)
            eps2 = max(0.0, (float(stat) - k + 1.0) / max(1.0, (n_total - k)))
            test_summary.update({
                "test": "Kruskal-Wallis H",
                "statistic": round(float(stat), 6),
                "df": k - 1,
                "p_value": float(pval),
                "effect_size_name": "epsilon^2",
                "effect_size": round(eps2, 4),
            })
        else:
            stat, pval = sp_stats.f_oneway(*valid_arrays)
            grand_mean = float(np.mean(np.concatenate(valid_arrays)))
            ss_between = sum(len(a) * (float(np.mean(a)) - grand_mean) ** 2 for a in valid_arrays)
            ss_total = float(np.sum((np.concatenate(valid_arrays) - grand_mean) ** 2))
            eta2 = ss_between / ss_total if ss_total > 0 else 0.0
            test_summary.update({
                "test": "One-way ANOVA",
                "statistic": round(float(stat), 6),
                "df_between": k - 1,
                "df_within": n_total - k,
                "p_value": float(pval),
                "effect_size_name": "eta^2",
                "effect_size": round(eta2, 4),
            })

    return {
        "group_col": group_col,
        "value_col": value_col,
        "total_plotted": int(len(sub)),
        "by_group": by_group,
        "omnibus_test": test_summary,
    }


def format_p_value(p: Optional[float]) -> str:
    if p is None or math.isnan(p):
        return "p = N/A"
    if p < 1e-4:
        return f"p = {p:.2e}"
    return f"p = {p:.4f}"


def plot_grouped_distribution(
    ax: plt.Axes,
    df: pd.DataFrame,
    group_col: str,
    value_col: str,
    ylabel: Optional[str] = None,
    xlabel: Optional[str] = None,
    title: Optional[str] = None,
    order: Optional[Sequence[Any]] = None,
    show_mean_ci: bool = True,
    seed: int = 42,
) -> Dict[str, Any]:
    """Plot publication-grade boxplot + jittered raw points + mean/95% CI diamond + n labels."""
    summary = compute_group_summary(df, group_col, value_col, order=order)
    groups = list(summary["by_group"].keys())
    colors = get_palette("okabe_ito", len(groups))
    markers = get_markers(len(groups))
    rng = np.random.default_rng(seed)

    sub = df[[group_col, value_col]].dropna().copy()
    sub[value_col] = pd.to_numeric(sub[value_col], errors="coerce")
    sub = sub.dropna()
    sub["_gstr"] = sub[group_col].astype(str)

    positions = np.arange(len(groups))
    data_list = [sub.loc[sub["_gstr"] == g, value_col].to_numpy(dtype=float) for g in groups]

    bp = ax.boxplot(
        data_list,
        positions=positions,
        widths=0.46,
        patch_artist=True,
        showfliers=False,
        medianprops={"color": "#111111", "linewidth": 1.6},
        whiskerprops={"color": "#444444", "linewidth": 1.0},
        capprops={"color": "#444444", "linewidth": 1.0},
        boxprops={"linewidth": 1.0},
        zorder=2,
    )
    for patch, col in zip(bp["boxes"], colors):
        patch.set_facecolor(col)
        patch.set_alpha(0.24)
        patch.set_edgecolor(col)

    for idx, (vals, col, mk) in enumerate(zip(data_list, colors, markers)):
        jitter = rng.uniform(-0.15, 0.15, size=len(vals))
        alpha_pt = 0.65 if len(vals) <= 120 else 0.35
        size_pt = 20 if len(vals) <= 120 else 11
        ax.scatter(
            np.full(len(vals), idx) + jitter,
            vals,
            color=col,
            marker=mk,
            s=size_pt,
            alpha=alpha_pt,
            edgecolors="white",
            linewidths=0.35,
            zorder=3,
        )
        if show_mean_ci:
            ginfo = summary["by_group"][groups[idx]]
            mean_v = ginfo["mean"]
            ci_err = ginfo["ci95_high"] - mean_v
            ax.errorbar(
                idx,
                mean_v,
                yerr=ci_err,
                fmt="D",
                color="#111111",
                markerfacecolor="white",
                markeredgecolor="#111111",
                markersize=4.8,
                elinewidth=1.4,
                capsize=3.2,
                zorder=5,
                label="Mean ± 95% CI" if idx == 0 else None,
            )

    tick_labels = [f"{g}\n(n={summary['by_group'][g]['n']})" for g in groups]
    ax.set_xticks(positions)
    ax.set_xticklabels(tick_labels)
    if xlabel:
        ax.set_xlabel(xlabel)
    ax.set_ylabel(ylabel or value_col)
    if title:
        ax.set_title(title)

    test_info = summary.get("omnibus_test", {})
    ymin, ymax = ax.get_ylim()
    span = max(ymax - ymin, 1e-6)
    ax.set_ylim(ymin, ymax + 0.16 * span)
    if "test" in test_info:
        eff_name = str(test_info.get("effect_size_name", "")).replace("epsilon^2", "ε²").replace("eta^2", "η²")
        eff_txt = (
            f", {eff_name}={test_info['effect_size']:.3f}"
            if test_info.get("effect_size") is not None
            else ""
        )
        badge = f"{test_info['test']}: {format_p_value(test_info.get('p_value'))}{eff_txt}"
        ax.text(
            0.02,
            0.97,
            badge,
            transform=ax.transAxes,
            ha="left",
            va="top",
            fontsize=max(6.8, plt.rcParams["legend.fontsize"]),
            bbox={"boxstyle": "round,pad=0.28", "facecolor": "white", "edgecolor": "#CCCCCC", "alpha": 0.92},
        )
    if show_mean_ci:
        ax.legend(loc="upper left", bbox_to_anchor=(0.01, 0.87), frameon=True)
    return summary


def plot_scatter_regression(
    ax: plt.Axes,
    df: pd.DataFrame,
    x_col: str,
    y_col: str,
    group_col: Optional[str] = None,
    xlabel: Optional[str] = None,
    ylabel: Optional[str] = None,
    title: Optional[str] = None,
) -> Dict[str, Any]:
    """Plot scatter with redundant color+marker grouping, OLS fit + 95% CI band, and r/rho/R^2 stats."""
    cols = [x_col, y_col] + ([group_col] if group_col else [])
    sub = df[cols].copy()
    sub[x_col] = pd.to_numeric(sub[x_col], errors="coerce")
    sub[y_col] = pd.to_numeric(sub[y_col], errors="coerce")
    sub = sub.dropna(subset=[x_col, y_col])

    x = sub[x_col].to_numpy(dtype=float)
    y = sub[y_col].to_numpy(dtype=float)
    n = int(len(x))

    if group_col and group_col in sub.columns:
        groups = sorted(sub[group_col].dropna().astype(str).unique().tolist())
        colors = get_palette("okabe_ito", len(groups))
        markers = get_markers(len(groups))
        for g, col, mk in zip(groups, colors, markers):
            mask = sub[group_col].astype(str) == g
            ax.scatter(
                sub.loc[mask, x_col],
                sub.loc[mask, y_col],
                color=col,
                marker=mk,
                s=22 if n <= 250 else 13,
                alpha=0.72 if n <= 250 else 0.45,
                edgecolors="white",
                linewidths=0.35,
                label=f"{g} (n={int(mask.sum())})",
                zorder=3,
            )
    else:
        ax.scatter(
            x,
            y,
            color="#0072B2",
            marker="o",
            s=22 if n <= 300 else 12,
            alpha=0.65 if n <= 300 else 0.40,
            edgecolors="white",
            linewidths=0.3,
            label=f"Observations (n={n})",
            zorder=3,
        )

    reg_stats: Dict[str, Any] = {"n": n}
    if n >= 3 and np.std(x) > 0 and np.std(y) > 0:
        slope, intercept = np.polyfit(x, y, 1)
        x_grid = np.linspace(float(np.min(x)), float(np.max(x)), 120)
        y_hat = slope * x_grid + intercept
        y_pred = slope * x + intercept
        resid = y - y_pred
        s_err = math.sqrt(float(np.sum(resid ** 2)) / max(1, n - 2))
        x_mean = float(np.mean(x))
        sxx = float(np.sum((x - x_mean) ** 2))
        t_crit = float(sp_stats.t.ppf(0.975, df=n - 2)) if sp_stats is not None else 1.96
        ci = t_crit * s_err * np.sqrt(1.0 / n + ((x_grid - x_mean) ** 2) / max(sxx, 1e-12))

        ax.plot(x_grid, y_hat, color="#D55E00", linewidth=1.6, linestyle="-", label="OLS fit (±95% CI)", zorder=4)
        ax.fill_between(x_grid, y_hat - ci, y_hat + ci, color="#D55E00", alpha=0.16, zorder=2)

        if sp_stats is not None:
            r_val, p_pear = sp_stats.pearsonr(x, y)
            rho_val, p_spear = sp_stats.spearmanr(x, y)
        else:
            r_val = float(np.corrcoef(x, y)[0, 1])
            p_pear, rho_val, p_spear = None, None, None
        reg_stats.update({
            "slope": round(float(slope), 6),
            "intercept": round(float(intercept), 6),
            "pearson_r": round(float(r_val), 4),
            "r_squared": round(float(r_val ** 2), 4),
            "pearson_p": float(p_pear) if p_pear is not None else None,
            "spearman_rho": round(float(rho_val), 4) if rho_val is not None else None,
            "spearman_p": float(p_spear) if p_spear is not None else None,
        })
        stat_lines = [
            f"n = {n}, R² = {reg_stats['r_squared']:.3f}",
            f"Pearson r = {reg_stats['pearson_r']:.3f} ({format_p_value(p_pear)})",
        ]
        if rho_val is not None:
            stat_lines.append(f"Spearman ρ = {reg_stats['spearman_rho']:.3f}")
        ax.text(
            0.03,
            0.97,
            "\n".join(stat_lines),
            transform=ax.transAxes,
            ha="left",
            va="top",
            fontsize=max(6.8, plt.rcParams["legend.fontsize"]),
            bbox={"boxstyle": "round,pad=0.3", "facecolor": "white", "edgecolor": "#CCCCCC", "alpha": 0.92},
        )

    ax.set_xlabel(xlabel or x_col)
    ax.set_ylabel(ylabel or y_col)
    if title:
        ax.set_title(title)
    ax.legend(loc="lower right", frameon=True)
    return reg_stats


def plot_correlation_heatmap(
    ax: plt.Axes,
    df: pd.DataFrame,
    cols: Sequence[str],
    method: str = "spearman",
    cmap: str = "PuOr",
    title: Optional[str] = None,
    short_labels: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Plot an annotated, colorblind-safe diverging correlation heatmap centered at 0."""
    sub = df[list(cols)].apply(pd.to_numeric, errors="coerce")
    corr = sub.corr(method=method)
    mat = corr.to_numpy(dtype=float)

    im = ax.imshow(mat, cmap=cmap, vmin=-1.0, vmax=1.0, aspect="auto")
    labels = list(short_labels) if short_labels is not None else [str(c) for c in cols]
    ax.set_xticks(np.arange(len(labels)))
    ax.set_yticks(np.arange(len(labels)))
    ax.set_xticklabels(labels, rotation=35, ha="right")
    ax.set_yticklabels(labels)
    ax.grid(False)
    for spine in ax.spines.values():
        spine.set_visible(True)
        spine.set_color("#888888")

    for i in range(len(labels)):
        for j in range(len(labels)):
            val = mat[i, j]
            if math.isnan(val):
                continue
            txt_color = "white" if abs(val) >= 0.58 else "#111111"
            ax.text(
                j,
                i,
                f"{val:.2f}",
                ha="center",
                va="center",
                color=txt_color,
                fontsize=max(6.5, plt.rcParams["xtick.labelsize"] - 0.5),
            )

    cbar = ax.figure.colorbar(im, ax=ax, fraction=0.046, pad=0.04)
    cbar.set_label(f"{method.capitalize()} correlation")
    if title:
        ax.set_title(title)
    return {
        "method": method,
        "columns": list(cols),
        "matrix": {str(r): {str(c): round(float(corr.loc[r, c]), 4) for c in corr.columns} for r in corr.index},
    }


def add_panel_labels(axes: Sequence[plt.Axes], style: str = "lower_paren", x_offset: float = -0.14, y_offset: float = 1.07) -> None:
    """Place consistent bold panel identifiers (a), (b), (c) outside each subplot."""
    for idx, ax in enumerate(axes):
        letter = chr(ord("a") + idx)
        label = f"({letter})" if style == "lower_paren" else letter.upper()
        ax.text(
            x_offset,
            y_offset,
            label,
            transform=ax.transAxes,
            fontsize=plt.rcParams["axes.titlesize"] + 0.5,
            fontweight="bold",
            va="bottom",
            ha="left",
        )


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def save_publication_figure(
    fig: plt.Figure,
    out_prefix: str | Path,
    manifest: Optional[Dict[str, Any]] = None,
    dpi: int = 300,
    formats: Sequence[str] = ("png", "pdf", "svg"),
    pad_inches: float = 0.08,
) -> Dict[str, Any]:
    """Atomically export publication formats (PNG + vector PDF/SVG) and a sidecar figure manifest."""
    prefix = Path(out_prefix)
    prefix.parent.mkdir(parents=True, exist_ok=True)
    exports: Dict[str, Any] = {}

    for fmt in formats:
        ext = fmt.lower().lstrip(".")
        out_path = prefix.with_suffix(f".{ext}")
        save_kwargs: Dict[str, Any] = {
            "bbox_inches": "tight",
            "pad_inches": pad_inches,
            "facecolor": "white",
        }
        if ext in {"png", "tiff", "jpg", "jpeg"}:
            save_kwargs["dpi"] = int(dpi)
        fig.savefig(out_path, **save_kwargs)
        entry: Dict[str, Any] = {
            "path": str(out_path),
            "size_bytes": out_path.stat().st_size,
            "sha256": _sha256_file(out_path),
        }
        if ext == "png":
            try:
                from PIL import Image

                with Image.open(out_path) as im:
                    entry["width_px"], entry["height_px"] = im.size
                    dpi_info = im.info.get("dpi")
                    entry["dpi"] = round(float(dpi_info[0]), 1) if dpi_info else int(dpi)
            except Exception:
                entry["dpi"] = int(dpi)
        exports[ext] = entry

    full_manifest = dict(manifest or {})
    full_manifest.setdefault("figure_id", prefix.name)
    full_manifest["exports"] = exports
    full_manifest["environment"] = {
        "python": sys.version.split()[0],
        "matplotlib": matplotlib.__version__,
        "numpy": np.__version__,
        "pandas": pd.__version__,
        "scipy": getattr(sp_stats, "__name__", None) and __import__("scipy").__version__,
        "font_family": list(plt.rcParams.get("font.sans-serif", []))[:4],
        "pdf_fonttype": plt.rcParams.get("pdf.fonttype"),
        "svg_fonttype": plt.rcParams.get("svg.fonttype"),
    }

    manifest_path = Path(f"{prefix}_manifest.json")
    manifest_path.write_text(json.dumps(full_manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    full_manifest["manifest_path"] = str(manifest_path)
    return full_manifest


def generate_caption_draft(manifest: Dict[str, Any]) -> str:
    """Build a standalone, evidence-grounded figure caption from a saved figure manifest."""
    fig_id = manifest.get("figure_id", "Figure")
    title = manifest.get("title", "Scientific data visualization")
    axes = manifest.get("axes", [])
    err_def = manifest.get("error_bar_definition", "none")
    ss = manifest.get("sample_sizes", {})
    sources = manifest.get("source_files", [])

    parts = [f"{title}."]
    if axes:
        ax_desc = "; ".join(
            f"panel ({a.get('panel', 'a')}): {a.get('y_label', 'Y')} ({a.get('y_unit', 'unitless')}) vs. "
            f"{a.get('x_label', 'X')} ({a.get('x_unit', 'unitless')}, {a.get('y_scale', 'linear')} scale)"
            for a in axes
        )
        parts.append(f"Axes: {ax_desc}.")
    if ss:
        total_p = ss.get("total_plotted")
        total_r = ss.get("total_raw")
        excl = ss.get("excluded", 0)
        parts.append(f"Sample size: n = {total_p} plotted out of {total_r} raw records (excluded/missing: {excl}).")
    if err_def and err_def != "none":
        parts.append(f"Error bars/bands denote {err_def}.")
    if manifest.get("statistical_note"):
        parts.append(str(manifest["statistical_note"]).rstrip(".") + ".")
    if sources:
        src_names = ", ".join(Path(s).name for s in sources[:3])
        parts.append(f"Data source: {src_names}; colorblind-safe palette with redundant marker/style encoding.")
    return " ".join(parts)


def main() -> int:
    parser = argparse.ArgumentParser(description="Publication visualization helper CLI (also importable as viz_kit).")
    parser.add_argument("--show-presets", action="store_true", help="Print available journal presets and palettes.")
    parser.add_argument("--check-style", type=str, default=None, help="Verify style setup for a preset name.")
    args = parser.parse_args()

    rules = load_rules()
    if args.show_presets:
        print(json.dumps({"presets": list(rules["journal_presets"].keys()), "palettes": list(rules["palettes"].keys())}, indent=2))
        return 0
    if args.check_style:
        info = configure_publication_style(preset=args.check_style, cjk="auto")
        print(json.dumps(info, indent=2, ensure_ascii=False))
        return 0
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
