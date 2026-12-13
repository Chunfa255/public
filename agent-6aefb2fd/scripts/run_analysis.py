#!/usr/bin/env python3
"""Assumption-checked statistical analysis & read-only SQLite execution engine.

Supports descriptive stats, 2-group and k-group comparisons with automatic parametric /
non-parametric routing, multiple-comparison corrections (Holm + BH-FDR), matched effect
sizes & 95% CIs, correlations, OLS regression diagnostics, and read-only SQLite queries.

Every primary statistic is indexed into a machine-readable `facts` dictionary for
downstream report back-fill reconciliation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
from scipy import stats


def _clean_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except Exception:
        return None


def _round_opt(val: Any, digits: int = 6) -> Optional[float]:
    f = _clean_float(val)
    return None if f is None else round(f, digits)


def holm_bonferroni(pvals: List[float]) -> List[float]:
    m = len(pvals)
    if m == 0:
        return []
    indexed = sorted(enumerate(pvals), key=lambda x: x[1])
    adj = [0.0] * m
    running_max = 0.0
    for rank, (orig_idx, p) in enumerate(indexed):
        val = min(1.0, p * (m - rank))
        running_max = max(running_max, val)
        adj[orig_idx] = running_max
    return adj


def bh_fdr(pvals: List[float]) -> List[float]:
    m = len(pvals)
    if m == 0:
        return []
    indexed = sorted(enumerate(pvals), key=lambda x: x[1], reverse=True)
    adj = [0.0] * m
    running_min = 1.0
    for rev_i, (orig_idx, p) in enumerate(indexed):
        rank = m - rev_i
        val = min(1.0, p * m / rank)
        running_min = min(running_min, val)
        adj[orig_idx] = running_min
    return adj


def bootstrap_ci(
    arr: np.ndarray,
    stat_fn,
    n_boot: int = 1000,
    alpha: float = 0.05,
    seed: int = 42,
) -> Tuple[Optional[float], Optional[float]]:
    if len(arr) < 2:
        return None, None
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(arr), size=(n_boot, len(arr)))
    samples = stat_fn(arr[idx], axis=1)
    lo = float(np.percentile(samples, 100 * alpha / 2))
    hi = float(np.percentile(samples, 100 * (1 - alpha / 2)))
    return _round_opt(lo), _round_opt(hi)


def bootstrap_diff_ci(
    a: np.ndarray,
    b: np.ndarray,
    stat_fn,
    n_boot: int = 1000,
    alpha: float = 0.05,
    seed: int = 42,
) -> Tuple[Optional[float], Optional[float]]:
    if len(a) < 2 or len(b) < 2:
        return None, None
    rng = np.random.default_rng(seed)
    ia = rng.integers(0, len(a), size=(n_boot, len(a)))
    ib = rng.integers(0, len(b), size=(n_boot, len(b)))
    diffs = stat_fn(a[ia], axis=1) - stat_fn(b[ib], axis=1)
    lo = float(np.percentile(diffs, 100 * alpha / 2))
    hi = float(np.percentile(diffs, 100 * (1 - alpha / 2)))
    return _round_opt(lo), _round_opt(hi)


def normality_test(arr: np.ndarray) -> Dict[str, Any]:
    n = len(arr)
    if n < 3:
        return {"test": "none", "n": n, "normal": None, "reason": "n < 3 insufficient for normality test"}
    if float(np.std(arr, ddof=1)) == 0.0:
        return {"test": "none", "n": n, "normal": False, "reason": "zero variance"}
    if n <= 5000:
        stat, p = stats.shapiro(arr)
        return {"test": "shapiro_wilk", "n": n, "statistic": _round_opt(stat), "p_value": _round_opt(p), "normal": bool(p >= 0.05)}
    stat, p = stats.normaltest(arr)
    return {"test": "dagostino_pearson", "n": n, "statistic": _round_opt(stat), "p_value": _round_opt(p), "normal": bool(p >= 0.05)}


def hedges_g(a: np.ndarray, b: np.ndarray) -> Dict[str, Any]:
    n1, n2 = len(a), len(b)
    if n1 < 2 or n2 < 2:
        return {"hedges_g": None, "ci95": [None, None], "reason": "n < 2"}
    s1, s2 = float(np.std(a, ddof=1)), float(np.std(b, ddof=1))
    sp_sq = ((n1 - 1) * s1 * s1 + (n2 - 1) * s2 * s2) / (n1 + n2 - 2)
    if sp_sq <= 0:
        return {"hedges_g": None, "ci95": [None, None], "reason": "pooled variance is zero"}
    d = (float(np.mean(a)) - float(np.mean(b))) / math.sqrt(sp_sq)
    df = n1 + n2 - 2
    j = 1.0 - 3.0 / (4.0 * df - 1.0) if df > 1 else 1.0
    g = d * j
    se_g = math.sqrt((n1 + n2) / (n1 * n2) + (g * g) / (2.0 * (n1 + n2)))
    ci_lo = g - 1.959964 * se_g
    ci_hi = g + 1.959964 * se_g
    return {"hedges_g": _round_opt(g), "cohens_d": _round_opt(d), "ci95": [_round_opt(ci_lo), _round_opt(ci_hi)]}


def cliffs_delta(a: np.ndarray, b: np.ndarray) -> Optional[float]:
    if len(a) == 0 or len(b) == 0:
        return None
    # Vectorized exact Cliff's delta for moderate sizes, U-statistic equivalence for large sizes
    if len(a) * len(b) <= 500000:
        diff = a[:, None] - b[None, :]
        delta = (np.sum(diff > 0) - np.sum(diff < 0)) / (len(a) * len(b))
        return _round_opt(delta)
    u_stat, _ = stats.mannwhitneyu(a, b, alternative="two-sided")
    return _round_opt((2.0 * float(u_stat)) / (len(a) * len(b)) - 1.0)


def describe_columns(
    df: pd.DataFrame, columns: List[str], units: Dict[str, str], facts: Dict[str, Any]
) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for col in columns:
        if col not in df.columns:
            out[col] = {"status": "missing_column"}
            continue
        s = pd.to_numeric(df[col], errors="coerce")
        valid = s.dropna().to_numpy(dtype=float)
        n_total = int(len(df))
        n_valid = int(len(valid))
        n_missing = n_total - n_valid
        unit = units.get(col, "")
        if n_valid == 0:
            out[col] = {"status": "no_valid_numeric_values", "n_total": n_total, "n_valid": 0, "n_missing": n_missing, "unit": unit}
            continue

        mean_v = float(np.mean(valid))
        sd_v = float(np.std(valid, ddof=1)) if n_valid > 1 else 0.0
        se_v = sd_v / math.sqrt(n_valid) if n_valid > 1 else None
        q25, med, q75 = [float(x) for x in np.percentile(valid, [25, 50, 75])]
        iqr_v = q75 - q25
        if n_valid > 1 and sd_v > 0:
            t_crit = float(stats.t.ppf(0.975, df=n_valid - 1))
            ci_mean = [_round_opt(mean_v - t_crit * se_v), _round_opt(mean_v + t_crit * se_v)]
        else:
            ci_mean = [_round_opt(mean_v), _round_opt(mean_v)] if n_valid >= 1 else [None, None]
        ci_med = list(bootstrap_ci(valid, np.median))

        rec = {
            "status": "ok",
            "unit": unit,
            "n_total": n_total,
            "n_valid": n_valid,
            "n_missing": n_missing,
            "mean": _round_opt(mean_v),
            "sd": _round_opt(sd_v),
            "se": _round_opt(se_v),
            "ci95_mean": ci_mean,
            "median": _round_opt(med),
            "q25": _round_opt(q25),
            "q75": _round_opt(q75),
            "iqr": _round_opt(iqr_v),
            "ci95_median": ci_med,
            "min": _round_opt(float(np.min(valid))),
            "max": _round_opt(float(np.max(valid))),
            "skewness": _round_opt(stats.skew(valid, bias=False)) if n_valid >= 3 and sd_v > 0 else None,
            "kurtosis": _round_opt(stats.kurtosis(valid, bias=False)) if n_valid >= 4 and sd_v > 0 else None,
            "normality": normality_test(valid),
        }
        out[col] = rec
        facts[f"desc.{col}.n_valid"] = {"value": n_valid, "unit": "count"}
        facts[f"desc.{col}.mean"] = {"value": rec["mean"], "unit": unit}
        facts[f"desc.{col}.sd"] = {"value": rec["sd"], "unit": unit}
        facts[f"desc.{col}.median"] = {"value": rec["median"], "unit": unit}
        facts[f"desc.{col}.iqr"] = {"value": rec["iqr"], "unit": unit}
    return out


def analyze_group_comparison(
    df: pd.DataFrame, target: str, group_col: str, units: Dict[str, str], facts: Dict[str, Any]
) -> Dict[str, Any]:
    key_prefix = f"group.{target}_by_{group_col}"
    if target not in df.columns or group_col not in df.columns:
        return {"status": "missing_column", "target": target, "group_col": group_col}

    sub = df[[group_col, target]].copy()
    sub[target] = pd.to_numeric(sub[target], errors="coerce")
    sub = sub.dropna(subset=[group_col, target])
    if sub.empty:
        return {"status": "no_valid_observations", "target": target, "group_col": group_col}

    unit = units.get(target, "")
    grouped: Dict[str, np.ndarray] = {}
    group_summaries: Dict[str, Any] = {}
    normality_checks: Dict[str, Any] = {}

    for gval, gdf in sub.groupby(group_col, sort=True):
        gname = str(gval)
        arr = gdf[target].to_numpy(dtype=float)
        grouped[gname] = arr
        sd_v = float(np.std(arr, ddof=1)) if len(arr) > 1 else 0.0
        q25, med, q75 = [float(x) for x in np.percentile(arr, [25, 50, 75])]
        group_summaries[gname] = {
            "n": int(len(arr)),
            "mean": _round_opt(np.mean(arr)),
            "sd": _round_opt(sd_v),
            "median": _round_opt(med),
            "iqr": _round_opt(q75 - q25),
        }
        normality_checks[gname] = normality_test(arr)

    gnames = list(grouped.keys())
    k = len(gnames)
    if k < 2:
        return {
            "status": "insufficient_groups",
            "n_groups": k,
            "groups": group_summaries,
            "limitations": ["Need at least 2 non-empty groups for inferential comparison."],
        }

    arrays = [grouped[g] for g in gnames]
    min_n = min(len(a) for a in arrays)
    any_zero_var = any((len(a) < 2 or float(np.std(a, ddof=1)) == 0.0) for a in arrays)
    all_normal = all(normality_checks[g].get("normal") is True for g in gnames)

    # Levene (Brown-Forsythe median-centered) homogeneity test
    if min_n >= 2 and not all(float(np.std(a, ddof=1)) == 0.0 for a in arrays):
        lev_stat, lev_p = stats.levene(*arrays, center="median")
        levene_res = {
            "test": "levene_brown_forsythe",
            "statistic": _round_opt(lev_stat),
            "p_value": _round_opt(lev_p),
            "equal_variance": bool(lev_p >= 0.05),
        }
    else:
        levene_res = {"test": "levene_brown_forsythe", "equal_variance": None, "reason": "insufficient_n_or_zero_variance"}

    limitations: List[str] = []
    if min_n < 3:
        limitations.append(f"Small group sample size detected (min n={min_n}); inferential power is severely limited.")
    if any_zero_var:
        limitations.append("At least one group has zero variance or n < 2; parametric variance estimates may be degenerate.")

    result: Dict[str, Any] = {
        "status": "ok",
        "target": target,
        "group_col": group_col,
        "unit": unit,
        "n_groups": k,
        "groups": group_summaries,
        "assumptions": {
            "normality_by_group": normality_checks,
            "all_groups_normal": all_normal,
            "variance_homogeneity": levene_res,
            "min_group_n": min_n,
            "any_zero_variance": any_zero_var,
        },
        "limitations": limitations,
    }

    if k == 2:
        g1, g2 = gnames[0], gnames[1]
        a, b = grouped[g1], grouped[g2]
        equal_var = levene_res.get("equal_variance") is True

        # Always compute Welch t (when feasible) and Mann-Whitney U for transparent sensitivity comparison
        welch_res: Dict[str, Any] = {}
        if len(a) >= 2 and len(b) >= 2 and not (np.std(a, ddof=1) == 0 and np.std(b, ddof=1) == 0):
            t_stat, p_val = stats.ttest_ind(a, b, equal_var=False)
            # Welch-Satterthwaite df
            v1, v2 = np.var(a, ddof=1) / len(a), np.var(b, ddof=1) / len(b)
            df_w = ((v1 + v2) ** 2) / ((v1 ** 2) / (len(a) - 1) + (v2 ** 2) / (len(b) - 1)) if (v1 + v2) > 0 else len(a) + len(b) - 2
            se_diff = math.sqrt(v1 + v2)
            diff_m = float(np.mean(a) - np.mean(b))
            t_crit = float(stats.t.ppf(0.975, df=max(df_w, 1.0)))
            welch_res = {
                "method": "welch_t_test",
                "statistic": _round_opt(t_stat),
                "df": _round_opt(df_w, 3),
                "p_value": _round_opt(p_val),
                "mean_diff": _round_opt(diff_m),
                "ci95_mean_diff": [_round_opt(diff_m - t_crit * se_diff), _round_opt(diff_m + t_crit * se_diff)],
            }

        mwu_res: Dict[str, Any] = {}
        try:
            u_stat, u_p = stats.mannwhitneyu(a, b, alternative="two-sided")
            med_diff = float(np.median(a) - np.median(b))
            med_ci = list(bootstrap_diff_ci(a, b, np.median))
            mwu_res = {
                "method": "mann_whitney_u",
                "statistic": _round_opt(u_stat),
                "p_value": _round_opt(u_p),
                "median_diff": _round_opt(med_diff),
                "ci95_median_diff_boot": med_ci,
            }
        except Exception as exc:
            mwu_res = {"method": "mann_whitney_u", "error": str(exc)}

        if all_normal and not any_zero_var and welch_res:
            primary = welch_res
            routing_reason = (
                "Both groups pass normality check (p>=0.05); Welch's t-test selected as primary "
                f"(Levene equal_variance={equal_var}; robust against mild variance differences)."
            )
        else:
            primary = mwu_res if "p_value" in mwu_res else welch_res
            routing_reason = (
                "Normality rejected or small/zero-variance sample detected; "
                "non-parametric Mann-Whitney U selected as primary with Welch's t reported as sensitivity."
            )

        hg = hedges_g(a, b)
        cd = cliffs_delta(a, b)
        result["comparison_direction"] = f"{g1} - {g2}"
        result["routing_reason"] = routing_reason
        result["primary_test"] = primary
        result["sensitivity_tests"] = {"welch_t_test": welch_res, "mann_whitney_u": mwu_res}
        result["effect_sizes"] = {**hg, "cliffs_delta": cd}

        facts[f"{key_prefix}.primary_method"] = {"value": primary.get("method"), "unit": ""}
        facts[f"{key_prefix}.p_value"] = {"value": primary.get("p_value"), "unit": "p"}
        facts[f"{key_prefix}.hedges_g"] = {"value": hg.get("hedges_g"), "unit": "SD"}
        facts[f"{key_prefix}.cliffs_delta"] = {"value": cd, "unit": "delta"}
        return result

    # k >= 3 groups
    n_total = sum(len(a) for a in arrays)
    grand_mean = float(np.mean(np.concatenate(arrays)))
    ss_between = sum(len(a) * (float(np.mean(a)) - grand_mean) ** 2 for a in arrays)
    ss_within = sum(float(np.sum((a - np.mean(a)) ** 2)) for a in arrays)
    ss_total = ss_between + ss_within
    eta_sq = ss_between / ss_total if ss_total > 0 else None
    ms_within = ss_within / (n_total - k) if n_total > k else None
    omega_sq = (
        max(0.0, (ss_between - (k - 1) * ms_within) / (ss_total + ms_within))
        if (ss_total > 0 and ms_within is not None and (ss_total + ms_within) > 0)
        else None
    )

    anova_res: Dict[str, Any] = {}
    if not any_zero_var and n_total > k:
        f_stat, f_p = stats.f_oneway(*arrays)
        anova_res = {
            "method": "one_way_anova",
            "statistic": _round_opt(f_stat),
            "df_between": k - 1,
            "df_within": n_total - k,
            "p_value": _round_opt(f_p),
        }

    welch_anova_res: Dict[str, Any] = {}
    if not any_zero_var and min_n >= 2:
        try:
            ag = stats.alexandergovern(*arrays)
            welch_anova_res = {"method": "alexander_govern_heteroscedastic_anova", "statistic": _round_opt(ag.statistic), "p_value": _round_opt(ag.pvalue)}
        except Exception:
            pass

    kw_res: Dict[str, Any] = {}
    try:
        h_stat, kw_p = stats.kruskal(*arrays)
        eps_sq = (float(h_stat) - k + 1.0) / (n_total - k) if n_total > k else None
        kw_res = {
            "method": "kruskal_wallis",
            "statistic": _round_opt(h_stat),
            "df": k - 1,
            "p_value": _round_opt(kw_p),
            "epsilon_squared": _round_opt(max(0.0, eps_sq)) if eps_sq is not None else None,
        }
    except Exception as exc:
        kw_res = {"method": "kruskal_wallis", "error": str(exc)}

    equal_var = levene_res.get("equal_variance") is True
    if all_normal and equal_var and anova_res:
        primary = anova_res
        use_param_posthoc = True
        routing_reason = "All groups pass normality and Levene equal-variance checks; one-way ANOVA selected as primary."
    elif all_normal and not equal_var and welch_anova_res:
        primary = welch_anova_res
        use_param_posthoc = True
        routing_reason = "Normality met but variances unequal (Levene p<0.05); heteroscedastic Alexander-Govern ANOVA selected as primary."
    else:
        primary = kw_res if "p_value" in kw_res else anova_res
        use_param_posthoc = False
        routing_reason = "Normality rejected or degenerate group variance; non-parametric Kruskal-Wallis H test selected as primary."

    # Pairwise post-hoc with Holm-Bonferroni & BH-FDR corrections
    pairwise: List[Dict[str, Any]] = []
    raw_pvals: List[float] = []
    for i in range(k):
        for j in range(i + 1, k):
            g1, g2 = gnames[i], gnames[j]
            a, b = grouped[g1], grouped[g2]
            if use_param_posthoc and len(a) >= 2 and len(b) >= 2:
                st, pv = stats.ttest_ind(a, b, equal_var=False)
                pmethod = "welch_t"
            else:
                st, pv = stats.mannwhitneyu(a, b, alternative="two-sided")
                pmethod = "mann_whitney_u"
            pv_clean = float(pv) if not math.isnan(float(pv)) else 1.0
            raw_pvals.append(pv_clean)
            pairwise.append(
                {
                    "pair": f"{g1} vs {g2}",
                    "method": pmethod,
                    "statistic": _round_opt(st),
                    "p_raw": _round_opt(pv_clean),
                    "mean_diff": _round_opt(float(np.mean(a) - np.mean(b))),
                    "median_diff": _round_opt(float(np.median(a) - np.median(b))),
                    "hedges_g": hedges_g(a, b).get("hedges_g"),
                    "cliffs_delta": cliffs_delta(a, b),
                }
            )
    holm_p = holm_bonferroni(raw_pvals)
    fdr_p = bh_fdr(raw_pvals)
    for rec, hp, fp in zip(pairwise, holm_p, fdr_p):
        rec["p_holm"] = _round_opt(hp)
        rec["p_bh_fdr"] = _round_opt(fp)

    result["routing_reason"] = routing_reason
    result["primary_test"] = primary
    result["sensitivity_tests"] = {"one_way_anova": anova_res, "heteroscedastic_anova": welch_anova_res, "kruskal_wallis": kw_res}
    result["effect_sizes"] = {
        "eta_squared": _round_opt(eta_sq),
        "omega_squared": _round_opt(omega_sq),
        "epsilon_squared": kw_res.get("epsilon_squared"),
    }
    result["pairwise_posthoc"] = pairwise

    facts[f"{key_prefix}.primary_method"] = {"value": primary.get("method"), "unit": ""}
    facts[f"{key_prefix}.p_value"] = {"value": primary.get("p_value"), "unit": "p"}
    facts[f"{key_prefix}.eta_squared"] = {"value": _round_opt(eta_sq), "unit": "proportion"}
    facts[f"{key_prefix}.omega_squared"] = {"value": _round_opt(omega_sq), "unit": "proportion"}
    return result


def analyze_correlations(
    df: pd.DataFrame, columns: List[str], facts: Dict[str, Any]
) -> Dict[str, Any]:
    valid_cols = [c for c in columns if c in df.columns]
    if len(valid_cols) < 2:
        return {"status": "insufficient_columns", "columns": valid_cols}
    num_df = df[valid_cols].apply(pd.to_numeric, errors="coerce")

    pairs: List[Dict[str, Any]] = []
    p_pearson: List[float] = []
    p_spearman: List[float] = []
    for i in range(len(valid_cols)):
        for j in range(i + 1, len(valid_cols)):
            c1, c2 = valid_cols[i], valid_cols[j]
            sub = num_df[[c1, c2]].dropna()
            n = len(sub)
            if n < 3 or sub[c1].std(ddof=1) == 0 or sub[c2].std(ddof=1) == 0:
                pairs.append({"x": c1, "y": c2, "n": n, "status": "insufficient_n_or_zero_variance"})
                p_pearson.append(1.0)
                p_spearman.append(1.0)
                continue
            r, rp = stats.pearsonr(sub[c1], sub[c2])
            rho, sp = stats.spearmanr(sub[c1], sub[c2])
            # Fisher-z 95% CI for Pearson r
            if n > 3 and abs(r) < 0.999999:
                z = np.arctanh(r)
                se_z = 1.0 / math.sqrt(n - 3)
                r_ci = [_round_opt(np.tanh(z - 1.959964 * se_z)), _round_opt(np.tanh(z + 1.959964 * se_z))]
            else:
                r_ci = [_round_opt(r), _round_opt(r)]
            pairs.append(
                {
                    "x": c1,
                    "y": c2,
                    "n": n,
                    "pearson_r": _round_opt(r),
                    "pearson_ci95": r_ci,
                    "pearson_p": _round_opt(rp),
                    "spearman_rho": _round_opt(rho),
                    "spearman_p": _round_opt(sp),
                }
            )
            p_pearson.append(float(rp))
            p_spearman.append(float(sp))
            facts[f"corr.{c1}_vs_{c2}.pearson_r"] = {"value": _round_opt(r), "unit": "r"}
            facts[f"corr.{c1}_vs_{c2}.spearman_rho"] = {"value": _round_opt(rho), "unit": "rho"}

    hp_p = holm_bonferroni(p_pearson)
    fp_p = bh_fdr(p_pearson)
    hp_s = holm_bonferroni(p_spearman)
    fp_s = bh_fdr(p_spearman)
    for rec, a, b, c, d in zip(pairs, hp_p, fp_p, hp_s, fp_s):
        if "pearson_p" in rec:
            rec["pearson_p_holm"] = _round_opt(a)
            rec["pearson_p_bh_fdr"] = _round_opt(b)
            rec["spearman_p_holm"] = _round_opt(c)
            rec["spearman_p_bh_fdr"] = _round_opt(d)

    return {"status": "ok", "n_pairs": len(pairs), "pairs": pairs}


def analyze_ols_regression(
    df: pd.DataFrame, target: str, features: List[str], facts: Dict[str, Any]
) -> Dict[str, Any]:
    missing = [c for c in [target] + features if c not in df.columns]
    if missing:
        return {"status": "missing_columns", "missing": missing}
    sub = df[[target] + features].apply(pd.to_numeric, errors="coerce").dropna()
    n = len(sub)
    p = len(features)
    if n <= p + 2:
        return {"status": "insufficient_rows", "n": n, "p": p, "limitations": ["Need n > p + 2 for OLS diagnostics."]}

    y = sub[target].to_numpy(dtype=float)
    X_raw = sub[features].to_numpy(dtype=float)
    X = np.column_stack([np.ones(n), X_raw])
    names = ["intercept"] + features

    beta, _, rank, _ = np.linalg.lstsq(X, y, rcond=None)
    yhat = X @ beta
    resid = y - yhat
    rss = float(np.sum(resid ** 2))
    tss = float(np.sum((y - np.mean(y)) ** 2))
    r2 = 1.0 - rss / tss if tss > 0 else None
    df_resid = n - p - 1
    adj_r2 = 1.0 - (1.0 - r2) * (n - 1) / df_resid if (r2 is not None and df_resid > 0) else None
    rmse = math.sqrt(rss / n)
    mae = float(np.mean(np.abs(resid)))

    # Parameter SEs, t, p, 95% CI
    s2 = rss / df_resid if df_resid > 0 else 0.0
    xtx_inv = np.linalg.pinv(X.T @ X)
    se = np.sqrt(np.maximum(0.0, np.diag(xtx_inv) * s2))
    t_crit = float(stats.t.ppf(0.975, df=max(df_resid, 1)))

    coefs = []
    for nm, b, se_i in zip(names, beta, se):
        t_val = float(b / se_i) if se_i > 0 else None
        p_val = float(2.0 * stats.t.sf(abs(t_val), df=df_resid)) if (t_val is not None and df_resid > 0) else None
        coefs.append(
            {
                "term": nm,
                "estimate": _round_opt(b),
                "se": _round_opt(se_i),
                "t_value": _round_opt(t_val),
                "p_value": _round_opt(p_val),
                "ci95": [_round_opt(b - t_crit * se_i), _round_opt(b + t_crit * se_i)],
            }
        )

    # Overall F-test
    msr = (tss - rss) / p if p > 0 else 0.0
    f_stat = msr / s2 if s2 > 0 else None
    f_p = float(stats.f.sf(f_stat, p, df_resid)) if (f_stat is not None and df_resid > 0) else None

    # Breusch-Pagan heteroscedasticity check (regress resid^2 on X)
    bp_res: Dict[str, Any] = {}
    if rss > 0:
        r2_sq_y = resid ** 2
        b_bp, _, _, _ = np.linalg.lstsq(X, r2_sq_y, rcond=None)
        yhat_bp = X @ b_bp
        tss_bp = float(np.sum((r2_sq_y - np.mean(r2_sq_y)) ** 2))
        rss_bp = float(np.sum((r2_sq_y - yhat_bp) ** 2))
        r2_bp = max(0.0, 1.0 - rss_bp / tss_bp) if tss_bp > 0 else 0.0
        lm_stat = n * r2_bp
        bp_p = float(stats.chi2.sf(lm_stat, df=p))
        bp_res = {"lm_statistic": _round_opt(lm_stat), "p_value": _round_opt(bp_p), "homoscedastic": bool(bp_p >= 0.05)}

    # VIF multicollinearity check
    vifs: Dict[str, Optional[float]] = {}
    if p >= 2:
        for i, feat in enumerate(features):
            yi = X_raw[:, i]
            Xi = np.column_stack([np.ones(n), np.delete(X_raw, i, axis=1)])
            bi, _, _, _ = np.linalg.lstsq(Xi, yi, rcond=None)
            tss_i = float(np.sum((yi - np.mean(yi)) ** 2))
            rss_i = float(np.sum((yi - Xi @ bi) ** 2))
            r2_i = 1.0 - rss_i / tss_i if tss_i > 0 else 1.0
            vifs[feat] = _round_opt(1.0 / (1.0 - r2_i)) if r2_i < 0.999999 else None

    limitations: List[str] = []
    if rank < X.shape[1]:
        limitations.append("Design matrix is rank-deficient (collinear features detected); pseudoinverse used.")
    if bp_res and bp_res.get("homoscedastic") is False:
        limitations.append("Breusch-Pagan test indicates heteroscedasticity (p<0.05); OLS standard errors may be biased.")

    facts[f"regress.{target}.r2"] = {"value": _round_opt(r2), "unit": "proportion"}
    facts[f"regress.{target}.adj_r2"] = {"value": _round_opt(adj_r2), "unit": "proportion"}
    facts[f"regress.{target}.rmse"] = {"value": _round_opt(rmse), "unit": ""}
    facts[f"regress.{target}.n"] = {"value": n, "unit": "count"}

    return {
        "status": "ok",
        "target": target,
        "features": features,
        "n": n,
        "df_model": p,
        "df_resid": df_resid,
        "r2": _round_opt(r2),
        "adj_r2": _round_opt(adj_r2),
        "rmse": _round_opt(rmse),
        "mae": _round_opt(mae),
        "f_statistic": _round_opt(f_stat),
        "f_p_value": _round_opt(f_p),
        "coefficients": coefs,
        "diagnostics": {
            "residual_normality": normality_test(resid),
            "breusch_pagan": bp_res,
            "vif": vifs,
        },
        "limitations": limitations,
    }


def run_sqlite_query(db_path: Path, sql: str, export_csv: Optional[Path] = None) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    stripped = sql.strip().lstrip("(").upper()
    if not (stripped.startswith("SELECT") or stripped.startswith("WITH")):
        raise ValueError("Rejected non-read-only SQL query; only SELECT/WITH statements are permitted.")
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    t0 = time.time()
    conn = sqlite3.connect(uri, uri=True)
    try:
        df = pd.read_sql_query(sql, conn)
    finally:
        conn.close()
    elapsed = round(time.time() - t0, 4)
    csv_bytes = df.to_csv(index=False).encode("utf-8")
    res_sha = hashlib.sha256(csv_bytes).hexdigest()
    meta: Dict[str, Any] = {
        "db_path": str(db_path),
        "sql": sql,
        "elapsed_sec": elapsed,
        "row_count": int(len(df)),
        "col_count": int(len(df.columns)),
        "columns": [str(c) for c in df.columns],
        "result_sha256": res_sha,
    }
    if export_csv:
        export_csv.parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(export_csv, index=False, encoding="utf-8")
        meta["exported_csv"] = str(export_csv)
    return df, meta


def main() -> int:
    parser = argparse.ArgumentParser(description="Assumption-checked scientific statistical analysis.")
    parser.add_argument("--data", required=True, help="Cleaned CSV/TSV or SQLite DB path")
    parser.add_argument("--table", default=None, help="SQLite table name (if --data is SQLite)")
    parser.add_argument("--sql", default=None, help="Read-only SQLite SELECT query")
    parser.add_argument("--export-query-csv", default=None, help="Optional path to save SQLite query output CSV")
    parser.add_argument("--spec", default=None, help="Optional JSON analysis spec for multi-task execution")
    parser.add_argument("--mode", default="describe", choices=["describe", "group", "correlate", "regress", "sql_only"])
    parser.add_argument("--target", default=None, help="Numeric target column")
    parser.add_argument("--group", default=None, help="Grouping column for --mode group")
    parser.add_argument("--features", default=None, help="Comma-separated columns for describe/correlate/regress")
    parser.add_argument("--out", default="/app/work/analysis_results.json", help="Output JSON path")
    args = parser.parse_args()

    data_path = Path(args.data)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    spec: Dict[str, Any] = {}
    if args.spec:
        spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))

    units: Dict[str, str] = spec.get("units") or {}
    facts: Dict[str, Any] = {}
    sql_provenance: Optional[Dict[str, Any]] = None

    try:
        if data_path.suffix.lower() in (".sqlite", ".sqlite3", ".db"):
            query = args.sql or spec.get("sql")
            if not query:
                tbl = args.table or spec.get("table")
                if not tbl:
                    raise ValueError("For SQLite input, provide --sql or --table.")
                qname = '"' + tbl.replace('"', '""') + '"'
                query = f"SELECT * FROM {qname}"
            exp_csv = Path(args.export_query_csv) if args.export_query_csv else None
            df, sql_provenance = run_sqlite_query(data_path, query, export_csv=exp_csv)
        else:
            df = pd.read_csv(data_path)
    except Exception as exc:
        out_obj = {"status": "load_or_sql_error", "error": str(exc), "facts": {}}
        out_path.write_text(json.dumps(out_obj, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[run_analysis] ERROR: {exc}")
        return 0

    results: Dict[str, Any] = {
        "status": "ok",
        "data_source": str(data_path),
        "n_rows": int(len(df)),
        "n_cols": int(len(df.columns)),
        "random_seed": 42,
        "sql_provenance": sql_provenance,
        "analyses": {},
        "facts": facts,
    }

    if spec and "tasks" in spec:
        for idx, task in enumerate(spec["tasks"]):
            tname = task.get("name") or f"task_{idx+1}"
            tmode = task.get("mode", "describe")
            if tmode == "describe":
                cols = task.get("columns") or list(df.select_dtypes(include=[np.number]).columns)
                results["analyses"][tname] = describe_columns(df, cols, units, facts)
            elif tmode == "group":
                results["analyses"][tname] = analyze_group_comparison(df, task["target"], task["group"], units, facts)
            elif tmode == "correlate":
                cols = task.get("columns") or list(df.select_dtypes(include=[np.number]).columns)
                results["analyses"][tname] = analyze_correlations(df, cols, facts)
            elif tmode == "regress":
                results["analyses"][tname] = analyze_ols_regression(df, task["target"], task["features"], facts)
    else:
        feat_list = [c.strip() for c in args.features.split(",") if c.strip()] if args.features else []
        if args.mode == "describe":
            cols = feat_list or ([args.target] if args.target else list(df.select_dtypes(include=[np.number]).columns))
            results["analyses"]["descriptive"] = describe_columns(df, cols, units, facts)
        elif args.mode == "group":
            if not args.target or not args.group:
                results["status"] = "invalid_arguments"
                results["error"] = "--mode group requires both --target and --group"
            else:
                results["analyses"]["group_comparison"] = analyze_group_comparison(df, args.target, args.group, units, facts)
        elif args.mode == "correlate":
            cols = feat_list or list(df.select_dtypes(include=[np.number]).columns)
            results["analyses"]["correlation"] = analyze_correlations(df, cols, facts)
        elif args.mode == "regress":
            if not args.target or not feat_list:
                results["status"] = "invalid_arguments"
                results["error"] = "--mode regress requires --target and --features"
            else:
                results["analyses"]["regression"] = analyze_ols_regression(df, args.target, feat_list, facts)
        elif args.mode == "sql_only":
            results["analyses"]["sql_preview"] = df.head(10).to_dict(orient="records")

    out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"[run_analysis] status={results['status']} rows={len(df)} analyses={list(results['analyses'].keys())} "
        f"facts={len(facts)} -> {out_path}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
