#!/usr/bin/env python3
"""Step 3: Deterministic statistical analysis engine (descriptives, assumptions, auto-selected inference, effect sizes, CIs, multiplicity, sensitivity)."""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
from itertools import combinations
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats


CI_MEANING = "95% confidence interval for the population parameter estimate (not the range of individual observations)"


def json_safe(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [json_safe(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        v = float(obj)
        if math.isnan(v) or math.isinf(v):
            return None
        if v != 0.0 and abs(v) < 1e-4:
            return float(f"{v:.6g}")
        return round(v, 8)
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    return obj


def load_table(path: Path, table: str | None = None, sql: str | None = None) -> pd.DataFrame:
    ext = path.suffix.lower()
    if ext in {".db", ".sqlite", ".sqlite3"}:
        conn = sqlite3.connect(str(path))
        try:
            if sql:
                return pd.read_sql_query(sql, conn)
            if not table:
                tables = [
                    r[0]
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
                    ).fetchall()
                ]
                table = tables[0]
            quoted = '"' + table.replace('"', '""') + '"'
            return pd.read_sql_query(f"SELECT * FROM {quoted}", conn)
        finally:
            conn.close()
    if ext == ".tsv":
        return pd.read_csv(path, sep="\t")
    if ext == ".json":
        return pd.read_json(path)
    if ext == ".parquet":
        return pd.read_parquet(path)
    return pd.read_csv(path)


def holm_adjust(pvals: list[float]) -> list[float]:
    m = len(pvals)
    if m == 0:
        return []
    order = np.argsort(pvals)
    adj = np.empty(m, dtype=float)
    running_max = 0.0
    for rank, idx in enumerate(order):
        val = min(1.0, (m - rank) * float(pvals[idx]))
        running_max = max(running_max, val)
        adj[idx] = running_max
    return [float(x) for x in adj]


def bh_adjust(pvals: list[float]) -> list[float]:
    m = len(pvals)
    if m == 0:
        return []
    order = np.argsort(pvals)
    adj = np.empty(m, dtype=float)
    running_min = 1.0
    for rev_rank in range(m - 1, -1, -1):
        idx = order[rev_rank]
        val = min(1.0, (m / (rev_rank + 1)) * float(pvals[idx]))
        running_min = min(running_min, val)
        adj[idx] = running_min
    return [float(x) for x in adj]


def bootstrap_ci(
    stat_fn, arrays: tuple[np.ndarray, ...], n_boot: int = 1500, seed: int = 42, alpha: float = 0.05
) -> list[float] | None:
    rng = np.random.default_rng(seed)
    vals = []
    for _ in range(n_boot):
        sample = tuple(a[rng.integers(0, len(a), size=len(a))] for a in arrays)
        try:
            v = float(stat_fn(*sample))
            if not (math.isnan(v) or math.isinf(v)):
                vals.append(v)
        except Exception:
            continue
    if len(vals) < 50:
        return None
    lo, hi = np.percentile(vals, [100 * alpha / 2, 100 * (1 - alpha / 2)])
    return [float(lo), float(hi)]


def bootstrap_paired_ci(
    stat_fn, a: np.ndarray, b: np.ndarray, n_boot: int = 1500, seed: int = 42, alpha: float = 0.05
) -> list[float] | None:
    rng = np.random.default_rng(seed)
    n = len(a)
    vals = []
    for _ in range(n_boot):
        idx = rng.integers(0, n, size=n)
        try:
            v = float(stat_fn(a[idx], b[idx]))
            if not (math.isnan(v) or math.isinf(v)):
                vals.append(v)
        except Exception:
            continue
    if len(vals) < 50:
        return None
    lo, hi = np.percentile(vals, [100 * alpha / 2, 100 * (1 - alpha / 2)])
    return [float(lo), float(hi)]


def describe_array(arr_raw: pd.Series, unit: str | None = None, seed: int = 42) -> dict[str, Any]:
    n_total = int(len(arr_raw))
    num = pd.to_numeric(arr_raw, errors="coerce")
    valid = num.dropna().to_numpy(dtype=float)
    n_valid = int(len(valid))
    n_missing = n_total - n_valid
    if n_valid == 0:
        return {
            "n_total": n_total,
            "n_valid": 0,
            "n_missing": n_missing,
            "unit": unit or "unspecified",
            "status": "no_valid_numeric_values",
        }
    mean = float(np.mean(valid))
    sd = float(np.std(valid, ddof=1)) if n_valid > 1 else 0.0
    se = sd / math.sqrt(n_valid) if n_valid > 1 else 0.0
    if n_valid > 1 and se > 0:
        t_crit = float(stats.t.ppf(0.975, df=n_valid - 1))
        mean_ci = [mean - t_crit * se, mean + t_crit * se]
    else:
        mean_ci = [mean, mean]
    q1, med, q3 = [float(x) for x in np.percentile(valid, [25, 50, 75])]
    iqr = q3 - q1
    med_ci = bootstrap_ci(lambda x: float(np.median(x)), (valid,), n_boot=1000, seed=seed) if n_valid >= 3 else None
    skew = float(stats.skew(valid, bias=False)) if (n_valid >= 3 and sd > 0) else None
    kurt = float(stats.kurtosis(valid, bias=False)) if (n_valid >= 4 and sd > 0) else None
    return {
        "n_total": n_total,
        "n_valid": n_valid,
        "n_missing": n_missing,
        "unit": unit or "unspecified",
        "mean": mean,
        "sd": sd,
        "se": se,
        "mean_ci95": mean_ci,
        "median": med,
        "q1": q1,
        "q3": q3,
        "iqr": iqr,
        "median_ci95": med_ci,
        "min": float(np.min(valid)),
        "max": float(np.max(valid)),
        "skewness": skew,
        "excess_kurtosis": kurt,
        "zero_variance": bool(n_valid > 1 and sd == 0.0),
        "ci_meaning": CI_MEANING,
    }


def assess_normality(arr: np.ndarray, seed: int = 42) -> dict[str, Any]:
    n = int(len(arr))
    if n < 3:
        return {"n": n, "status": "insufficient_n", "normal_plausible": None}
    sd = float(np.std(arr, ddof=1))
    if sd == 0.0:
        return {"n": n, "status": "zero_variance", "normal_plausible": False}
    skew = float(stats.skew(arr, bias=False))
    kurt = float(stats.kurtosis(arr, bias=False)) if n >= 4 else 0.0
    if n <= 5000:
        sh_stat, sh_p = stats.shapiro(arr)
        method = "shapiro_wilk"
    else:
        rng = np.random.default_rng(seed)
        sub = rng.choice(arr, size=5000, replace=False)
        sh_stat, sh_p = stats.shapiro(sub)
        method = "shapiro_wilk_sub5000"
    note = None
    if n > 300:
        plausible = bool((sh_p >= 0.05) or (abs(skew) < 1.0 and abs(kurt) < 2.0))
        if sh_p < 0.05 and plausible:
            note = "Large-n Shapiro oversensitivity noted (|skew|<1, |kurtosis|<2); parametric & nonparametric cross-checked."
    else:
        plausible = bool(sh_p >= 0.05)
    return {
        "n": n,
        "method": method,
        "statistic": float(sh_stat),
        "p_value": float(sh_p),
        "skewness": skew,
        "excess_kurtosis": kurt,
        "normal_plausible": plausible,
        "note": note,
    }


def assess_homogeneity(groups: list[np.ndarray]) -> dict[str, Any]:
    if len(groups) < 2 or any(len(g) < 2 for g in groups):
        return {"status": "insufficient_n", "equal_var_plausible": None}
    zero_var = [i for i, g in enumerate(groups) if float(np.std(g, ddof=1)) == 0.0]
    if len(zero_var) == len(groups):
        return {"status": "all_groups_zero_variance", "equal_var_plausible": None}
    bf_stat, bf_p = stats.levene(*groups, center="median")
    lev_stat, lev_p = stats.levene(*groups, center="mean")
    return {
        "status": "ok",
        "primary_method": "brown_forsythe_levene_median",
        "brown_forsythe_stat": float(bf_stat),
        "brown_forsythe_p": float(bf_p),
        "levene_mean_stat": float(lev_stat),
        "levene_mean_p": float(lev_p),
        "equal_var_plausible": bool(bf_p >= 0.05) if not math.isnan(bf_p) else None,
        "zero_variance_group_indices": zero_var,
    }


def hedges_g_ind(x1: np.ndarray, x2: np.ndarray, pooled: bool = True) -> float:
    n1, n2 = len(x1), len(x2)
    v1 = float(np.var(x1, ddof=1))
    v2 = float(np.var(x2, ddof=1))
    if pooled:
        sp = math.sqrt(((n1 - 1) * v1 + (n2 - 1) * v2) / (n1 + n2 - 2))
        df = n1 + n2 - 2
    else:
        sp = math.sqrt((v1 + v2) / 2.0)
        df = n1 + n2 - 2
    if sp == 0.0:
        return 0.0
    d = (float(np.mean(x1)) - float(np.mean(x2))) / sp
    j = 1.0 - 3.0 / (4.0 * df - 1.0) if df > 1 else 1.0
    return d * j


def hodges_lehmann_ind(x1: np.ndarray, x2: np.ndarray, seed: int = 42) -> float:
    if len(x1) * len(x2) <= 250000:
        diffs = x1[:, None] - x2[None, :]
        return float(np.median(diffs))
    rng = np.random.default_rng(seed)
    a = rng.choice(x1, size=500, replace=True)
    b = rng.choice(x2, size=500, replace=True)
    return float(np.median(a[:, None] - b[None, :]))


def cliffs_delta_from_u(u1: float, n1: int, n2: int) -> float:
    return float(2.0 * u1 / (n1 * n2) - 1.0)


def magnitude_label_d(val: float) -> str:
    a = abs(val)
    if a < 0.2:
        return "negligible"
    if a < 0.5:
        return "small"
    if a < 0.8:
        return "medium"
    return "large"


def magnitude_label_r(val: float) -> str:
    a = abs(val)
    if a < 0.1:
        return "negligible"
    if a < 0.3:
        return "small"
    if a < 0.5:
        return "medium"
    return "large"


def welch_anova_exact(groups: list[np.ndarray]) -> dict[str, Any]:
    k = len(groups)
    ns = np.array([len(g) for g in groups], dtype=float)
    means = np.array([np.mean(g) for g in groups], dtype=float)
    vars_ = np.array([np.var(g, ddof=1) for g in groups], dtype=float)
    if np.any(vars_ <= 0) or np.any(ns < 2):
        return {"status": "unavailable_zero_variance_or_small_n"}
    w = ns / vars_
    w_sum = float(np.sum(w))
    x_bar_w = float(np.sum(w * means) / w_sum)
    num = float(np.sum(w * (means - x_bar_w) ** 2) / (k - 1))
    term = float(np.sum(((1.0 - w / w_sum) ** 2) / (ns - 1.0)))
    denom = 1.0 + (2.0 * (k - 2.0) / (k * k - 1.0)) * term
    f_stat = num / denom
    df1 = float(k - 1)
    df2 = float((k * k - 1.0) / (3.0 * term)) if term > 0 else float("inf")
    p_val = float(stats.f.sf(f_stat, df1, df2))
    return {"status": "ok", "method": "welch_anova", "statistic_F": f_stat, "df1": df1, "df2": df2, "p_value": p_val}


def compare_two_groups(
    g1_name: str, x1: np.ndarray, g2_name: str, x2: np.ndarray, unit: str | None, seed: int
) -> dict[str, Any]:
    n1, n2 = len(x1), len(x2)
    if n1 < 2 or n2 < 2:
        return {
            "status": "insufficient_sample_size",
            "groups": [g1_name, g2_name],
            "n_per_group": {g1_name: n1, g2_name: n2},
            "reason": "At least n >= 2 per group is required for two-group inference.",
        }
    norm1 = assess_normality(x1, seed)
    norm2 = assess_normality(x2, seed)
    hom = assess_homogeneity([x1, x2])
    both_zero_var = float(np.std(x1, ddof=1)) == 0.0 and float(np.std(x2, ddof=1)) == 0.0
    any_zero_var = float(np.std(x1, ddof=1)) == 0.0 or float(np.std(x2, ddof=1)) == 0.0

    # Parametric: Student & Welch
    diff = float(np.mean(x1) - np.mean(x2))
    v1, v2 = float(np.var(x1, ddof=1)), float(np.var(x2, ddof=1))
    se_welch = math.sqrt(v1 / n1 + v2 / n2)
    if se_welch > 0:
        w_t, w_p = stats.ttest_ind(x1, x2, equal_var=False)
        num_df = (v1 / n1 + v2 / n2) ** 2
        den_df = ((v1 / n1) ** 2) / (n1 - 1) + ((v2 / n2) ** 2) / (n2 - 1)
        df_welch = num_df / den_df if den_df > 0 else float(n1 + n2 - 2)
        t_crit = float(stats.t.ppf(0.975, df=df_welch))
        diff_ci_welch = [diff - t_crit * se_welch, diff + t_crit * se_welch]
        s_t, s_p = stats.ttest_ind(x1, x2, equal_var=True)
        welch_res = {
            "method": "welch_t_test",
            "statistic_t": float(w_t),
            "df": float(df_welch),
            "p_value": float(w_p),
            "mean_diff": diff,
            "mean_diff_ci95": diff_ci_welch,
        }
        student_res = {
            "method": "student_t_test",
            "statistic_t": float(s_t),
            "df": float(n1 + n2 - 2),
            "p_value": float(s_p),
            "mean_diff": diff,
        }
    else:
        welch_res = {"method": "welch_t_test", "status": "unavailable_zero_variance", "mean_diff": diff}
        student_res = {"method": "student_t_test", "status": "unavailable_zero_variance", "mean_diff": diff}

    # Nonparametric: Mann-Whitney U
    u_stat, u_p = stats.mannwhitneyu(x1, x2, alternative="two-sided")
    cdelta = cliffs_delta_from_u(float(u_stat), n1, n2)
    hl_shift = hodges_lehmann_ind(x1, x2, seed=seed)
    mw_res = {
        "method": "mann_whitney_u",
        "statistic_U": float(u_stat),
        "p_value": float(u_p),
        "hodges_lehmann_shift": hl_shift,
    }

    # Effect sizes + 95% CIs
    g_pooled = hedges_g_ind(x1, x2, pooled=True)
    g_unpooled = hedges_g_ind(x1, x2, pooled=False)
    se_g = math.sqrt((n1 + n2) / (n1 * n2) + (g_pooled ** 2) / (2.0 * (n1 + n2)))
    g_ci_analytic = [g_pooled - 1.959964 * se_g, g_pooled + 1.959964 * se_g]
    g_ci_boot = bootstrap_ci(lambda a, b: hedges_g_ind(a, b, pooled=True), (x1, x2), n_boot=1200, seed=seed)
    cdelta_ci = bootstrap_ci(
        lambda a, b: cliffs_delta_from_u(float(stats.mannwhitneyu(a, b, alternative="two-sided")[0]), len(a), len(b)),
        (x1, x2),
        n_boot=1000,
        seed=seed,
    )
    hl_ci = bootstrap_ci(lambda a, b: hodges_lehmann_ind(a, b, seed=seed), (x1, x2), n_boot=600, seed=seed)

    # Automatic principled selection
    normal_ok = bool(norm1.get("normal_plausible") and norm2.get("normal_plausible"))
    eq_var = bool(hom.get("equal_var_plausible"))
    if both_zero_var:
        primary_choice = "mann_whitney_u"
        primary_test = mw_res
        rationale = "Both groups have zero variance; parametric t-test undefined, using Mann-Whitney U and flagging zero variance."
    elif normal_ok and eq_var and not any_zero_var:
        primary_choice = "student_t_test"
        primary_test = student_res
        rationale = "Normality (Shapiro/shape) and Brown-Forsythe equal variance satisfied; Student's t selected with Welch & Mann-Whitney cross-checks."
    elif normal_ok and not any_zero_var:
        primary_choice = "welch_t_test"
        primary_test = welch_res
        rationale = "Normality plausible but variances unequal (Brown-Forsythe p < 0.05); Welch's t selected (robust df) with Mann-Whitney cross-check."
    else:
        primary_choice = "mann_whitney_u"
        primary_test = mw_res
        rationale = "Normality assumption violated or zero-variance group detected; nonparametric Mann-Whitney U selected with Welch's t cross-check."

    # Agreement check
    p_param = welch_res.get("p_value")
    p_nonp = mw_res.get("p_value")
    agreement = None if (p_param is None or p_nonp is None) else bool((p_param < 0.05) == (p_nonp < 0.05))

    return {
        "status": "ok",
        "design": "two_independent_groups",
        "direction": f"{g1_name} - {g2_name}",
        "unit": unit or "unspecified",
        "assumptions": {"normality": {g1_name: norm1, g2_name: norm2}, "homogeneity_of_variance": hom},
        "recommended_primary_method": primary_choice,
        "selection_rationale": rationale,
        "primary_result": primary_test,
        "all_tests": {"student_t": student_res, "welch_t": welch_res, "mann_whitney_u": mw_res},
        "parametric_nonparametric_agree_at_0_05": agreement,
        "effect_sizes": {
            "mean_difference": {
                "value": diff,
                "ci95": welch_res.get("mean_diff_ci95"),
                "unit": unit or "unspecified",
                "direction": f"{g1_name} - {g2_name}",
            },
            "hedges_g_pooled": {
                "value": g_pooled,
                "ci95_analytic": g_ci_analytic,
                "ci95_bootstrap": g_ci_boot,
                "magnitude_benchmark": magnitude_label_d(g_pooled),
            },
            "hedges_g_unpooled": {"value": g_unpooled},
            "cliffs_delta_and_rank_biserial_r": {
                "value": cdelta,
                "ci95_bootstrap": cdelta_ci,
                "magnitude_benchmark": magnitude_label_r(cdelta),
            },
            "hodges_lehmann_shift": {
                "value": hl_shift,
                "ci95_bootstrap": hl_ci,
                "unit": unit or "unspecified",
            },
            "ci_meaning": CI_MEANING,
        },
    }


def compare_k_groups(
    group_map: dict[str, np.ndarray], unit: str | None, seed: int
) -> dict[str, Any]:
    names = list(group_map.keys())
    arrays = [group_map[k] for k in names]
    k = len(names)
    if any(len(a) < 2 for a in arrays):
        return {
            "status": "insufficient_sample_size",
            "n_per_group": {n: len(group_map[n]) for n in names},
            "reason": "At least one group has n < 2.",
        }
    norms = {n: assess_normality(group_map[n], seed) for n in names}
    hom = assess_homogeneity(arrays)
    all_normal = all(bool(norms[n].get("normal_plausible")) for n in names)
    eq_var = bool(hom.get("equal_var_plausible"))
    any_zero_var = any(float(np.std(a, ddof=1)) == 0.0 for a in arrays)

    # Omnibus tests
    n_total = sum(len(a) for a in arrays)
    grand_mean = float(np.mean(np.concatenate(arrays)))
    ss_between = sum(len(a) * ((float(np.mean(a)) - grand_mean) ** 2) for a in arrays)
    ss_within = sum(float(np.sum((a - float(np.mean(a))) ** 2)) for a in arrays)
    ss_total = ss_between + ss_within
    df_between = k - 1
    df_within = n_total - k
    ms_within = ss_within / df_within if df_within > 0 else 0.0

    if not any_zero_var and ss_within > 0:
        f_stat, f_p = stats.f_oneway(*arrays)
        anova_res = {
            "method": "one_way_anova",
            "statistic_F": float(f_stat),
            "df1": float(df_between),
            "df2": float(df_within),
            "p_value": float(f_p),
        }
    else:
        anova_res = {"method": "one_way_anova", "status": "unavailable_zero_within_variance"}

    welch_res = welch_anova_exact(arrays)
    kw_stat, kw_p = stats.kruskal(*arrays)
    kw_res = {"method": "kruskal_wallis_h", "statistic_H": float(kw_stat), "df": float(k - 1), "p_value": float(kw_p)}

    # Omnibus effect sizes
    eta_sq = ss_between / ss_total if ss_total > 0 else 0.0
    omega_sq = max(0.0, (ss_between - df_between * ms_within) / (ss_total + ms_within)) if (ss_total + ms_within) > 0 else 0.0
    eps_sq = max(0.0, (float(kw_stat) - k + 1.0) / (n_total - k)) if n_total > k else 0.0

    def _omega_fn(*gs):
        nt = sum(len(g) for g in gs)
        gm = float(np.mean(np.concatenate(gs)))
        ssb = sum(len(g) * ((float(np.mean(g)) - gm) ** 2) for g in gs)
        ssw = sum(float(np.sum((g - float(np.mean(g))) ** 2)) for g in gs)
        sst = ssb + ssw
        msw = ssw / (nt - len(gs))
        return max(0.0, (ssb - (len(gs) - 1) * msw) / (sst + msw)) if (sst + msw) > 0 else 0.0

    def _eps_fn(*gs):
        h_s, _ = stats.kruskal(*gs)
        nt = sum(len(g) for g in gs)
        return max(0.0, (float(h_s) - len(gs) + 1.0) / (nt - len(gs))) if nt > len(gs) else 0.0

    omega_ci = bootstrap_ci(_omega_fn, tuple(arrays), n_boot=800, seed=seed)
    eps_ci = bootstrap_ci(_eps_fn, tuple(arrays), n_boot=800, seed=seed)

    # Selection
    if all_normal and eq_var and not any_zero_var:
        primary_choice = "one_way_anova"
        primary_test = anova_res
        posthoc_choice = "tukey_hsd_and_holm"
        rationale = "All groups pass normality & Brown-Forsythe equal variance; One-way ANOVA + Tukey HSD selected with Kruskal-Wallis cross-check."
    elif all_normal and welch_res.get("status") == "ok":
        primary_choice = "welch_anova"
        primary_test = welch_res
        posthoc_choice = "games_howell"
        rationale = "Normality plausible but variances unequal (Brown-Forsythe p < 0.05); Welch's ANOVA + Games-Howell selected with Kruskal-Wallis cross-check."
    else:
        primary_choice = "kruskal_wallis_h"
        primary_test = kw_res
        posthoc_choice = "pairwise_mann_whitney_holm_and_fdr"
        rationale = "Normality violated or zero-variance group detected; Kruskal-Wallis H + Holm/BH-FDR adjusted pairwise comparisons selected."

    # Pairwise post-hoc comparisons (Games-Howell + Welch + Mann-Whitney + Holm & BH-FDR)
    pairs = list(combinations(range(k), 2))
    tukey_p_matrix = None
    if hasattr(stats, "tukey_hsd") and not any_zero_var:
        try:
            tukey_p_matrix = stats.tukey_hsd(*arrays).pvalue
        except Exception:
            tukey_p_matrix = None

    pairwise_rows = []
    raw_mw_ps = []
    raw_welch_ps = []
    for i, j in pairs:
        ni, nj = len(arrays[i]), len(arrays[j])
        xi, xj = arrays[i], arrays[j]
        vi, vj = float(np.var(xi, ddof=1)), float(np.var(xj, ddof=1))
        mdiff = float(np.mean(xi) - np.mean(xj))
        se_ij = math.sqrt(vi / ni + vj / nj)
        # Games-Howell p-value via Studentized range
        gh_p = None
        if se_ij > 0 and hasattr(stats, "studentized_range"):
            q_stat = math.sqrt(2.0) * abs(mdiff) / se_ij
            df_gh = ((vi / ni + vj / nj) ** 2) / (((vi / ni) ** 2) / (ni - 1) + ((vj / nj) ** 2) / (nj - 1))
            gh_p = float(stats.studentized_range.sf(q_stat, k, df_gh))
        w_p = float(stats.ttest_ind(xi, xj, equal_var=False)[1]) if se_ij > 0 else 1.0
        u_s, mw_p = stats.mannwhitneyu(xi, xj, alternative="two-sided")
        raw_mw_ps.append(float(mw_p))
        raw_welch_ps.append(w_p)
        pairwise_rows.append(
            {
                "pair": f"{names[i]} vs {names[j]}",
                "mean_diff": mdiff,
                "hedges_g": hedges_g_ind(xi, xj, pooled=True),
                "cliffs_delta": cliffs_delta_from_u(float(u_s), ni, nj),
                "p_tukey_hsd": float(tukey_p_matrix[i, j]) if tukey_p_matrix is not None else None,
                "p_games_howell": gh_p,
                "p_welch_raw": w_p,
                "p_mw_raw": float(mw_p),
            }
        )

    mw_holm = holm_adjust(raw_mw_ps)
    mw_fdr = bh_adjust(raw_mw_ps)
    w_holm = holm_adjust(raw_welch_ps)
    w_fdr = bh_adjust(raw_welch_ps)
    for idx, row in enumerate(pairwise_rows):
        row["p_mw_holm"] = mw_holm[idx]
        row["p_mw_bh_fdr"] = mw_fdr[idx]
        row["p_welch_holm"] = w_holm[idx]
        row["p_welch_bh_fdr"] = w_fdr[idx]

    return {
        "status": "ok",
        "design": f"k_independent_groups (k={k})",
        "unit": unit or "unspecified",
        "assumptions": {"normality": norms, "homogeneity_of_variance": hom},
        "recommended_primary_method": primary_choice,
        "recommended_posthoc_method": posthoc_choice,
        "selection_rationale": rationale,
        "primary_result": primary_test,
        "all_omnibus_tests": {"one_way_anova": anova_res, "welch_anova": welch_res, "kruskal_wallis": kw_res},
        "effect_sizes": {
            "eta_squared": eta_sq,
            "omega_squared": {"value": omega_sq, "ci95_bootstrap": omega_ci},
            "epsilon_squared_kw": {"value": eps_sq, "ci95_bootstrap": eps_ci},
            "ci_meaning": CI_MEANING,
        },
        "posthoc_family_size": len(pairwise_rows),
        "posthoc_pairwise": pairwise_rows,
    }


def compare_paired(a_name: str, a_raw: pd.Series, b_name: str, b_raw: pd.Series, unit: str | None, seed: int) -> dict[str, Any]:
    dfp = pd.DataFrame({"a": pd.to_numeric(a_raw, errors="coerce"), "b": pd.to_numeric(b_raw, errors="coerce")})
    n_total = len(dfp)
    valid = dfp.dropna()
    n_pairs = len(valid)
    if n_pairs < 3:
        return {"status": "insufficient_sample_size", "n_complete_pairs": n_pairs, "n_dropped": n_total - n_pairs}
    a = valid["a"].to_numpy(dtype=float)
    b = valid["b"].to_numpy(dtype=float)
    diffs = a - b
    norm_d = assess_normality(diffs, seed)
    md = float(np.mean(diffs))
    sd = float(np.std(diffs, ddof=1))
    se = sd / math.sqrt(n_pairs)
    if sd > 0:
        t_stat, t_p = stats.ttest_rel(a, b)
        t_crit = float(stats.t.ppf(0.975, df=n_pairs - 1))
        ci_md = [md - t_crit * se, md + t_crit * se]
        j = 1.0 - 3.0 / (4.0 * (n_pairs - 1) - 1.0)
        gz = (md / sd) * j
        se_gz = math.sqrt(1.0 / n_pairs + (gz ** 2) / (2.0 * n_pairs))
        gz_ci = [gz - 1.959964 * se_gz, gz + 1.959964 * se_gz]
        paired_t = {"method": "paired_t_test", "statistic_t": float(t_stat), "df": float(n_pairs - 1), "p_value": float(t_p)}
    else:
        ci_md = [md, md]
        gz, gz_ci = 0.0, [0.0, 0.0]
        paired_t = {"method": "paired_t_test", "status": "unavailable_zero_diff_variance"}

    nonzero = diffs[diffs != 0]
    if len(nonzero) >= 1:
        w_stat, w_p = stats.wilcoxon(a, b, zero_method="wilcox", alternative="two-sided")
        ranks = stats.rankdata(np.abs(nonzero))
        w_plus = float(np.sum(ranks[nonzero > 0]))
        w_minus = float(np.sum(ranks[nonzero < 0]))
        r_rb = (w_plus - w_minus) / (w_plus + w_minus) if (w_plus + w_minus) > 0 else 0.0
        wilcox = {
            "method": "wilcoxon_signed_rank",
            "statistic_W": float(w_stat),
            "p_value": float(w_p),
            "n_nonzero_diffs": int(len(nonzero)),
        }
    else:
        r_rb = 0.0
        wilcox = {"method": "wilcoxon_signed_rank", "status": "all_differences_zero", "p_value": 1.0}

    # Hodges-Lehmann pseudomedian of diffs
    if len(diffs) <= 500:
        walsh = (diffs[:, None] + diffs[None, :])[np.triu_indices(len(diffs))] / 2.0
        hl_pseudo = float(np.median(walsh))
    else:
        hl_pseudo = float(np.median(diffs))
    hl_ci = bootstrap_paired_ci(lambda x, y: float(np.median(x - y)), a, b, n_boot=1000, seed=seed)

    if norm_d.get("normal_plausible") and sd > 0:
        primary_choice = "paired_t_test"
        primary_test = paired_t
        rationale = "Paired differences pass normality check; Paired t-test selected with Wilcoxon cross-check."
    else:
        primary_choice = "wilcoxon_signed_rank"
        primary_test = wilcox
        rationale = "Paired differences non-normal or zero-variance; Wilcoxon signed-rank selected."

    return {
        "status": "ok",
        "design": "two_paired_groups",
        "direction": f"{a_name} - {b_name}",
        "unit": unit or "unspecified",
        "n_total": n_total,
        "n_complete_pairs": n_pairs,
        "n_dropped_incomplete": n_total - n_pairs,
        "assumptions": {"normality_of_differences": norm_d},
        "recommended_primary_method": primary_choice,
        "selection_rationale": rationale,
        "primary_result": primary_test,
        "all_tests": {"paired_t": paired_t, "wilcoxon_signed_rank": wilcox},
        "effect_sizes": {
            "mean_difference": {"value": md, "ci95": ci_md, "unit": unit or "unspecified"},
            "hedges_gz": {"value": gz, "ci95_analytic": gz_ci, "magnitude_benchmark": magnitude_label_d(gz)},
            "matched_rank_biserial_r": {"value": r_rb, "magnitude_benchmark": magnitude_label_r(r_rb)},
            "median_diff_and_hl": {"hodges_lehmann_pseudomedian": hl_pseudo, "median_diff_ci95_bootstrap": hl_ci},
            "ci_meaning": CI_MEANING,
        },
    }


def correlate_pair(x_name: str, x_raw: pd.Series, y_name: str, y_raw: pd.Series, seed: int) -> dict[str, Any]:
    dfp = pd.DataFrame({"x": pd.to_numeric(x_raw, errors="coerce"), "y": pd.to_numeric(y_raw, errors="coerce")})
    n_total = len(dfp)
    valid = dfp.dropna()
    n = len(valid)
    if n < 3:
        return {"status": "insufficient_sample_size", "n_complete_pairs": n, "n_dropped": n_total - n}
    x = valid["x"].to_numpy(dtype=float)
    y = valid["y"].to_numpy(dtype=float)
    if float(np.std(x, ddof=1)) == 0.0 or float(np.std(y, ddof=1)) == 0.0:
        return {"status": "zero_variance", "pair": f"{x_name} ~ {y_name}", "n_complete_pairs": n}

    norm_x = assess_normality(x, seed)
    norm_y = assess_normality(y, seed)
    pr, pp = stats.pearsonr(x, y)
    sr, sp = stats.spearmanr(x, y)
    kt, kp = stats.kendalltau(x, y)

    # Fisher-z CI for Pearson r
    if n > 3 and abs(float(pr)) < 0.999999:
        z = math.atanh(float(pr))
        se_z = 1.0 / math.sqrt(n - 3)
        pr_ci = [math.tanh(z - 1.959964 * se_z), math.tanh(z + 1.959964 * se_z)]
    else:
        pr_ci = [float(pr), float(pr)]

    sr_ci = bootstrap_paired_ci(lambda a, b: float(stats.spearmanr(a, b)[0]), x, y, n_boot=1000, seed=seed)

    both_normal = bool(norm_x.get("normal_plausible") and norm_y.get("normal_plausible"))
    if both_normal:
        primary_choice = "pearson_r"
        rationale = "Both variables pass normality/shape diagnostics; Pearson r selected with Spearman/Kendall cross-checks."
    else:
        primary_choice = "spearman_rho"
        rationale = "At least one variable departs from normality; Spearman rho selected with Pearson/Kendall cross-checks."

    return {
        "status": "ok",
        "design": "correlation",
        "pair": f"{x_name} vs {y_name}",
        "n_total": n_total,
        "n_complete_pairs": n,
        "n_dropped_incomplete": n_total - n,
        "assumptions": {"normality": {x_name: norm_x, y_name: norm_y}},
        "recommended_primary_method": primary_choice,
        "selection_rationale": rationale,
        "pearson": {
            "r": float(pr),
            "r_squared": float(pr ** 2),
            "df": float(n - 2),
            "p_value": float(pp),
            "ci95_fisher_z": pr_ci,
            "magnitude_benchmark": magnitude_label_r(float(pr)),
        },
        "spearman": {
            "rho": float(sr),
            "p_value": float(sp),
            "ci95_bootstrap": sr_ci,
            "magnitude_benchmark": magnitude_label_r(float(sr)),
        },
        "kendall_tau_b": {"tau_b": float(kt), "p_value": float(kp)},
        "ci_meaning": CI_MEANING,
    }


def run_ols_regression(df: pd.DataFrame, target: str, predictors: list[str], seed: int) -> dict[str, Any]:
    cols = [target] + predictors
    sub = df[cols].apply(pd.to_numeric, errors="coerce")
    n_total = len(sub)
    valid = sub.dropna()
    n = len(valid)
    p_k = len(predictors)
    if n <= p_k + 2:
        return {"status": "insufficient_sample_size", "n_complete": n, "n_predictors": p_k}
    try:
        import statsmodels.api as sm  # type: ignore
        from statsmodels.stats.diagnostic import het_breuschpagan  # type: ignore
        from statsmodels.stats.outliers_influence import variance_inflation_factor  # type: ignore
    except Exception as exc:
        return {"status": "statsmodels_missing", "error": str(exc)}

    y = valid[target].to_numpy(dtype=float)
    X_raw = valid[predictors]
    X = sm.add_constant(X_raw, has_constant="add")
    model = sm.OLS(y, X).fit()
    resid = np.asarray(model.resid, dtype=float)
    resid_norm = assess_normality(resid, seed)

    bp_lm, bp_p, bp_f, bp_fp = het_breuschpagan(resid, model.model.exog)
    heteroscedastic = bool(bp_p < 0.05)
    active_model = model.get_robustcov_results(cov_type="HC3") if heteroscedastic else model

    # Standardized beta
    y_sd = float(np.std(y, ddof=1))
    std_betas = {}
    for col in predictors:
        x_sd = float(np.std(valid[col].to_numpy(dtype=float), ddof=1))
        std_betas[col] = float(model.params[col] * x_sd / y_sd) if y_sd > 0 else None

    vifs = {}
    if p_k >= 2:
        exog_arr = X.to_numpy(dtype=float)
        for idx, col in enumerate(X.columns):
            if col == "const":
                continue
            try:
                vifs[col] = float(variance_inflation_factor(exog_arr, idx))
            except Exception:
                vifs[col] = None

    cooks_d = model.get_influence().cooks_distance[0]
    infl_thresh = 4.0 / n
    infl_count = int(np.sum(cooks_d > infl_thresh))

    ci_arr = np.asarray(active_model.conf_int(alpha=0.05))
    coef_table = []
    for idx, name in enumerate(X.columns):
        coef_table.append(
            {
                "term": str(name),
                "estimate": float(active_model.params[idx]),
                "se": float(active_model.bse[idx]),
                "t_value": float(active_model.tvalues[idx]),
                "p_value": float(active_model.pvalues[idx]),
                "ci95": [float(ci_arr[idx, 0]), float(ci_arr[idx, 1])],
                "standardized_beta": std_betas.get(str(name)),
                "vif": vifs.get(str(name)),
            }
        )

    return {
        "status": "ok",
        "design": "ols_linear_regression",
        "target": target,
        "predictors": predictors,
        "n_total": n_total,
        "n_complete": n,
        "n_dropped_incomplete": n_total - n,
        "se_type_used": "HC3_heteroscedasticity_robust" if heteroscedastic else "classical_OLS",
        "model_fit": {
            "r_squared": float(model.rsquared),
            "adj_r_squared": float(model.rsquared_adj),
            "f_statistic": float(model.fvalue),
            "df_model": float(model.df_model),
            "df_resid": float(model.df_resid),
            "f_p_value": float(model.f_pvalue),
            "rmse": float(math.sqrt(np.mean(resid ** 2))),
            "aic": float(model.aic),
            "bic": float(model.bic),
        },
        "diagnostics": {
            "residual_normality": resid_norm,
            "breusch_pagan": {"lm_stat": float(bp_lm), "p_value": float(bp_p), "heteroscedastic": heteroscedastic},
            "cooks_distance_gt_4_over_n_count": infl_count,
            "cooks_threshold": infl_thresh,
        },
        "coefficients": coef_table,
        "ci_meaning": CI_MEANING,
    }


def run_contingency(df: pd.DataFrame, col_a: str, col_b: str, seed: int) -> dict[str, Any]:
    sub = df[[col_a, col_b]].dropna()
    n = len(sub)
    if n < 2:
        return {"status": "insufficient_sample_size", "n_complete": n}
    ct = pd.crosstab(sub[col_a], sub[col_b])
    obs = ct.to_numpy(dtype=float)
    r, c = obs.shape
    if r < 2 or c < 2:
        return {"status": "degenerate_table", "shape": [r, c]}

    chi2, chi2_p, dof, expected = stats.chi2_contingency(obs, correction=False)
    min_exp = float(np.min(expected))
    pct_lt5 = float(np.mean(expected < 5.0))
    use_fisher = bool((r == 2 and c == 2) and (min_exp < 5.0))

    fisher_res = None
    or_res = None
    if r == 2 and c == 2:
        f_or, f_p = stats.fisher_exact(obs)
        fisher_res = {"method": "fisher_exact", "odds_ratio": float(f_or), "p_value": float(f_p)}
        a_c, b_c, c_c, d_c = obs[0, 0], obs[0, 1], obs[1, 0], obs[1, 1]
        corr = 0.5 if min(a_c, b_c, c_c, d_c) == 0 else 0.0
        a1, b1, c1, d1 = a_c + corr, b_c + corr, c_c + corr, d_c + corr
        or_val = (a1 * d1) / (b1 * c1)
        se_log_or = math.sqrt(1 / a1 + 1 / b1 + 1 / c1 + 1 / d1)
        or_ci = [math.exp(math.log(or_val) - 1.959964 * se_log_or), math.exp(math.log(or_val) + 1.959964 * se_log_or)]
        p1 = a_c / (a_c + b_c) if (a_c + b_c) > 0 else 0.0
        p2 = c_c / (c_c + d_c) if (c_c + d_c) > 0 else 0.0
        or_res = {
            "odds_ratio": or_val,
            "odds_ratio_ci95_woolf": or_ci,
            "haldane_correction_applied": bool(corr > 0),
            "risk_difference_row0_minus_row1": p1 - p2,
        }

    # Cramér's V and Bergsma bias-corrected V
    phi2 = float(chi2) / n
    cramers_v = math.sqrt(phi2 / min(r - 1, c - 1)) if min(r - 1, c - 1) > 0 else 0.0
    phi2_corr = max(0.0, phi2 - ((c - 1) * (r - 1)) / max(1, n - 1))
    r_corr = r - ((r - 1) ** 2) / max(1, n - 1)
    c_corr = c - ((c - 1) ** 2) / max(1, n - 1)
    denom_corr = min(r_corr - 1, c_corr - 1)
    v_corr = math.sqrt(phi2_corr / denom_corr) if denom_corr > 0 else 0.0

    # Bootstrap CI for Cramér's V
    arr_a = sub[col_a].to_numpy()
    arr_b = sub[col_b].to_numpy()

    def _v_boot(sa, sb):
        t = pd.crosstab(sa, sb).to_numpy(dtype=float)
        if t.shape[0] < 2 or t.shape[1] < 2:
            return float("nan")
        ch, _, _, _ = stats.chi2_contingency(t, correction=False)
        return math.sqrt((float(ch) / len(sa)) / min(t.shape[0] - 1, t.shape[1] - 1))

    v_ci = bootstrap_paired_ci(_v_boot, arr_a, arr_b, n_boot=600, seed=seed)

    if use_fisher:
        primary_choice = "fisher_exact"
        primary_test = fisher_res
        rationale = f"2x2 table has minimum expected count {min_exp:.2f} < 5; Fisher's exact test selected."
    else:
        primary_choice = "pearson_chi_square"
        primary_test = {"method": "pearson_chi_square", "statistic_chi2": float(chi2), "df": float(dof), "p_value": float(chi2_p)}
        rationale = (
            "Expected count assumptions met; Pearson chi-square selected."
            if (min_exp >= 1.0 and pct_lt5 <= 0.2)
            else f"Sparse r x c table warning: min_expected={min_exp:.2f}, {pct_lt5:.1%} cells < 5; interpret chi-square cautiously."
        )

    return {
        "status": "ok",
        "design": f"contingency_{r}x{c}",
        "variables": [col_a, col_b],
        "n_complete": n,
        "observed_table": ct.to_dict(),
        "min_expected_count": min_exp,
        "pct_expected_lt_5": pct_lt5,
        "recommended_primary_method": primary_choice,
        "selection_rationale": rationale,
        "primary_result": primary_test,
        "chi_square": {"statistic_chi2": float(chi2), "df": float(dof), "p_value": float(chi2_p)},
        "fisher_exact": fisher_res,
        "effect_sizes": {
            "cramers_v": {"value": cramers_v, "bias_corrected_v": v_corr, "ci95_bootstrap": v_ci},
            "two_by_two": or_res,
            "ci_meaning": CI_MEANING,
        },
    }


def execute_task(df: pd.DataFrame, task: dict[str, Any], units: dict[str, str], seed: int) -> dict[str, Any]:
    kind = task["type"]
    name = task.get("name", kind)
    if kind == "describe":
        cols = task.get("columns") or [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c])]
        gcol = task.get("group")
        res: dict[str, Any] = {"name": name, "type": kind, "overall": {}}
        for col in cols:
            if col in df.columns:
                res["overall"][col] = describe_array(df[col], unit=units.get(col), seed=seed)
        if gcol and gcol in df.columns:
            res["by_group"] = {}
            for col in cols:
                if col not in df.columns or col == gcol:
                    continue
                res["by_group"][col] = {}
                for gval, gdf in df.groupby(gcol, dropna=True):
                    res["by_group"][col][str(gval)] = describe_array(gdf[col], unit=units.get(col), seed=seed)
        return res

    if kind == "compare_groups":
        target, gcol = task["target"], task["group"]
        sub = df[[target, gcol]].copy()
        sub[target] = pd.to_numeric(sub[target], errors="coerce")
        sub = sub.dropna(subset=[target, gcol])
        group_map = {str(gv): gdf[target].to_numpy(dtype=float) for gv, gdf in sub.groupby(gcol, sort=True)}
        desc = {gv: describe_array(pd.Series(arr), unit=units.get(target), seed=seed) for gv, arr in group_map.items()}
        if len(group_map) < 2:
            return {"name": name, "type": kind, "status": "fewer_than_2_groups", "descriptives": desc}
        if len(group_map) == 2:
            keys = list(group_map.keys())
            out = compare_two_groups(keys[0], group_map[keys[0]], keys[1], group_map[keys[1]], units.get(target), seed)
        else:
            out = compare_k_groups(group_map, units.get(target), seed)
        out["name"] = name
        out["type"] = kind
        out["target"] = target
        out["group"] = gcol
        out["descriptives"] = desc
        return out

    if kind == "paired_compare":
        out = compare_paired(task["col_a"], df[task["col_a"]], task["col_b"], df[task["col_b"]], units.get(task["col_a"]), seed)
        out["name"] = name
        out["type"] = kind
        return out

    if kind == "correlate":
        pairs = task.get("pairs") or [(task["x"], task["y"])]
        results = [correlate_pair(x, df[x], y, df[y], seed) for x, y in pairs]
        # Apply Holm & BH-FDR across multi-pair family
        if len(results) > 1:
            p_p = [r["pearson"]["p_value"] if r.get("status") == "ok" else 1.0 for r in results]
            s_p = [r["spearman"]["p_value"] if r.get("status") == "ok" else 1.0 for r in results]
            p_holm, p_fdr = holm_adjust(p_p), bh_adjust(p_p)
            s_holm, s_fdr = holm_adjust(s_p), bh_adjust(s_p)
            for idx, r in enumerate(results):
                if r.get("status") == "ok":
                    r["pearson"]["p_holm"] = p_holm[idx]
                    r["pearson"]["p_bh_fdr"] = p_fdr[idx]
                    r["spearman"]["p_holm"] = s_holm[idx]
                    r["spearman"]["p_bh_fdr"] = s_fdr[idx]
        return {"name": name, "type": kind, "family_size": len(results), "pairs": results}

    if kind == "regress":
        out = run_ols_regression(df, task["target"], task["predictors"], seed)
        out["name"] = name
        out["type"] = kind
        return out

    if kind == "contingency":
        out = run_contingency(df, task["col_a"], task["col_b"], seed)
        out["name"] = name
        out["type"] = kind
        return out

    if kind == "one_sample":
        col = task["target"]
        mu0 = float(task["mu0"])
        vals = pd.to_numeric(df[col], errors="coerce").dropna().to_numpy(dtype=float)
        if len(vals) < 3:
            return {"name": name, "type": kind, "status": "insufficient_sample_size", "n": len(vals)}
        norm = assess_normality(vals, seed)
        sd = float(np.std(vals, ddof=1))
        t_res = {"method": "one_sample_t", "status": "zero_variance"}
        g_val = 0.0
        if sd > 0:
            ts, tp = stats.ttest_1samp(vals, popmean=mu0)
            t_res = {"method": "one_sample_t", "statistic_t": float(ts), "df": float(len(vals) - 1), "p_value": float(tp)}
            j = 1.0 - 3.0 / (4.0 * (len(vals) - 1) - 1.0)
            g_val = ((float(np.mean(vals)) - mu0) / sd) * j
        ws, wp = stats.wilcoxon(vals - mu0) if np.any(vals != mu0) else (0.0, 1.0)
        w_res = {"method": "wilcoxon_one_sample", "statistic_W": float(ws), "p_value": float(wp)}
        return {
            "name": name,
            "type": kind,
            "target": col,
            "mu0": mu0,
            "descriptives": describe_array(pd.Series(vals), unit=units.get(col), seed=seed),
            "assumptions": {"normality": norm},
            "recommended_primary_method": "one_sample_t" if (norm.get("normal_plausible") and sd > 0) else "wilcoxon_one_sample",
            "all_tests": {"one_sample_t": t_res, "wilcoxon": w_res},
            "effect_sizes": {"hedges_g_vs_mu0": g_val},
        }

    return {"name": name, "type": kind, "status": "unsupported_task_type"}


def extract_primary_p(result: dict[str, Any]) -> float | None:
    if isinstance(result.get("primary_result"), dict) and "p_value" in result["primary_result"]:
        return result["primary_result"]["p_value"]
    if result.get("type") == "regress" and isinstance(result.get("model_fit"), dict):
        return result["model_fit"].get("f_p_value")
    if result.get("type") == "correlate" and result.get("pairs"):
        first = result["pairs"][0]
        m = first.get("recommended_primary_method", "spearman_rho")
        return first["pearson"]["p_value"] if m == "pearson_r" else first["spearman"]["p_value"]
    return None


def build_auto_tasks(df: pd.DataFrame, group_col: str | None) -> list[dict[str, Any]]:
    num_cols = [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c])]
    cat_cols = [c for c in df.columns if c not in num_cols and 2 <= df[c].nunique(dropna=True) <= 12]
    gcol = group_col if (group_col and group_col in df.columns) else (cat_cols[0] if cat_cols else None)
    tasks: list[dict[str, Any]] = [{"name": "descriptives", "type": "describe", "columns": num_cols[:12], "group": gcol}]
    if gcol:
        for nc in num_cols[:6]:
            tasks.append({"name": f"compare_{nc}_by_{gcol}", "type": "compare_groups", "target": nc, "group": gcol})
    if len(num_cols) >= 2:
        pairs = [(num_cols[i], num_cols[j]) for i in range(min(4, len(num_cols))) for j in range(i + 1, min(4, len(num_cols)))]
        tasks.append({"name": "correlations", "type": "correlate", "pairs": pairs})
    return tasks


def render_markdown_summary(payload: dict[str, Any]) -> str:
    lines = [
        f"# Statistical Analysis Summary (seed={payload['seed']})",
        f"- Primary data: `{payload['data_path']}` (rows={payload['rows']})",
        "",
    ]
    for r in payload["analyses"]:
        lines.append(f"## {r.get('name')} (`{r.get('type')}`)")
        if r.get("recommended_primary_method"):
            lines.append(f"- Recommended primary test: **{r['recommended_primary_method']}** — {r.get('selection_rationale', '')}")
        pr = r.get("primary_result")
        if isinstance(pr, dict):
            lines.append(f"- Primary result: `{json.dumps(pr, ensure_ascii=False)}`")
        if r.get("effect_sizes"):
            lines.append(f"- Effect sizes: `{json.dumps(r['effect_sizes'], ensure_ascii=False)[:600]}`")
        lines.append("")
    if payload.get("sensitivity_analyses"):
        lines.append("## Sensitivity Comparisons")
        for s in payload["sensitivity_analyses"]:
            lines.append(f"- Variant `{s['variant_name']}` ({s['variant_rows']} rows): `{json.dumps(s['comparisons'], ensure_ascii=False)[:500]}`")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Run deterministic statistical analyses with effect sizes, CIs, and sensitivity checks.")
    parser.add_argument("--data", required=True, help="Primary cleaned CSV/TSV/JSON/Parquet or SQLite DB")
    parser.add_argument("--table", default=None, help="SQLite table name if --data is SQLite")
    parser.add_argument("--spec", default=None, help="JSON spec file defining analyses, units, and sensitivity variants")
    parser.add_argument("--auto", action="store_true", help="Auto-generate descriptive, group-comparison, and correlation tasks")
    parser.add_argument("--group", default=None, help="Quick CLI grouping column")
    parser.add_argument("--target", default=None, help="Quick CLI numeric target column")
    parser.add_argument("--x", default=None, help="Quick CLI x column for correlation")
    parser.add_argument("--y", default=None, help="Quick CLI y column for correlation")
    parser.add_argument("--sensitivity-data", action="append", default=[], help="Optional sensitivity variant CSV(s), e.g. name=path or path")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic random seed")
    parser.add_argument("--out-json", default="/app/work/stats_results.json", help="Output JSON path")
    parser.add_argument("--out-md", default="/app/work/stats_summary.md", help="Output Markdown summary path")
    args = parser.parse_args()

    data_path = Path(args.data)
    df = load_table(data_path, table=args.table)

    units: dict[str, str] = {}
    tasks: list[dict[str, Any]] = []
    sens_specs: list[tuple[str, Path]] = []

    if args.spec:
        spec_obj = json.loads(Path(args.spec).read_text(encoding="utf-8"))
        units = spec_obj.get("units", {})
        tasks = spec_obj.get("analyses", [])
        for sv in spec_obj.get("sensitivity_variants", []):
            sens_specs.append((sv["name"], Path(sv["path"])))
    elif args.auto:
        tasks = build_auto_tasks(df, args.group)
    else:
        if args.target and args.group:
            tasks.append({"name": f"compare_{args.target}_by_{args.group}", "type": "compare_groups", "target": args.target, "group": args.group})
        if args.x and args.y:
            tasks.append({"name": f"correlate_{args.x}_{args.y}", "type": "correlate", "x": args.x, "y": args.y})
        if not tasks:
            tasks = build_auto_tasks(df, args.group)

    for s_arg in args.sensitivity_data:
        if "=" in s_arg:
            sname, spath = s_arg.split("=", 1)
            sens_specs.append((sname.strip(), Path(spath.strip())))
        else:
            p = Path(s_arg)
            sens_specs.append((p.stem, p))

    results = [execute_task(df, t, units, args.seed) for t in tasks]

    # Sensitivity comparisons across variants
    sensitivity_outputs = []
    for vname, vpath in sens_specs:
        if not vpath.exists():
            sensitivity_outputs.append({"variant_name": vname, "status": "missing_file", "path": str(vpath)})
            continue
        vdf = load_table(vpath)
        v_results = [execute_task(vdf, t, units, args.seed) for t in tasks if t.get("type") != "describe"]
        base_inf = [r for r in results if r.get("type") != "describe"]
        comps = []
        for br, vr in zip(base_inf, v_results):
            bp = extract_primary_p(br)
            vp = extract_primary_p(vr)
            sig_same = None if (bp is None or vp is None) else bool((bp < 0.05) == (vp < 0.05))
            comps.append(
                {
                    "analysis": br.get("name"),
                    "primary_p": bp,
                    "variant_p": vp,
                    "significance_consistent_at_0_05": sig_same,
                    "primary_method": br.get("recommended_primary_method"),
                    "variant_method": vr.get("recommended_primary_method"),
                }
            )
        sensitivity_outputs.append(
            {
                "variant_name": vname,
                "variant_path": str(vpath),
                "variant_rows": int(len(vdf)),
                "comparisons": comps,
                "detailed_results": v_results,
            }
        )

    payload = {
        "schema_version": "stat-engine-output/v1",
        "seed": args.seed,
        "data_path": str(data_path),
        "rows": int(len(df)),
        "columns": [str(c) for c in df.columns],
        "units": units,
        "analyses": results,
        "sensitivity_analyses": sensitivity_outputs,
    }

    out_json = Path(args.out_json)
    out_md = Path(args.out_md)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    safe_payload = json_safe(payload)
    out_json.write_text(json.dumps(safe_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    out_md.write_text(render_markdown_summary(safe_payload), encoding="utf-8")

    print(f"[run_stats] completed {len(results)} analysis block(s) + {len(sensitivity_outputs)} sensitivity variant(s)")
    print(f"[run_stats] wrote {out_json} and {out_md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
