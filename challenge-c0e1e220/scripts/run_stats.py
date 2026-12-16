#!/usr/bin/env python3
"""Step 3: Deterministic statistical analysis engine (descriptives, assumptions, auto-selected inference, effect sizes, CIs, multiplicity, sensitivity)."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sqlite3
import sys
import warnings
from itertools import combinations
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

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
        try:
            conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        except Exception:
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
                if not tables:
                    raise RuntimeError("SQLite database contains no user tables.")
                table = tables[0]
            quoted = '"' + table.replace('"', '""') + '"'
            return pd.read_sql_query(f"SELECT * FROM {quoted}", conn)
        finally:
            conn.close()
    if ext == ".tsv":
        for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
            try:
                return pd.read_csv(path, sep="\t", encoding=enc, keep_default_na=False, na_values=[""])
            except UnicodeDecodeError:
                continue
        return pd.read_csv(path, sep="\t", encoding="utf-8", encoding_errors="replace", keep_default_na=False, na_values=[""])
    if ext == ".json":
        return pd.read_json(path)
    if ext == ".parquet":
        return pd.read_parquet(path)
    enc_used = "utf-8-sig"
    delim = ","
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            sample = path.read_text(encoding=enc)[:8192]
            enc_used = enc
            try:
                cand = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
                lines = [ln for ln in sample.splitlines() if ln.strip()][:2]
                if len(lines) >= 2 and lines[0].count(cand) >= 1 and lines[0].count(cand) == lines[1].count(cand):
                    delim = cand
            except Exception:
                delim = ","
            break
        except UnicodeDecodeError:
            continue
    return pd.read_csv(path, sep=delim, encoding=enc_used, keep_default_na=False, na_values=[""])


def holm_adjust(pvals: list[float | None]) -> list[float | None]:
    valid_idx = [i for i, p in enumerate(pvals) if p is not None and not (math.isnan(float(p)) or math.isinf(float(p)))]
    m = len(valid_idx)
    out: list[float | None] = [None] * len(pvals)
    if m == 0:
        return out
    valid_p = [float(pvals[i]) for i in valid_idx]
    order = np.argsort(valid_p)
    adj = np.empty(m, dtype=float)
    running_max = 0.0
    for rank, pos in enumerate(order):
        val = min(1.0, (m - rank) * valid_p[pos])
        running_max = max(running_max, val)
        adj[pos] = running_max
    for pos, orig_i in enumerate(valid_idx):
        out[orig_i] = float(adj[pos])
    return out


def bh_adjust(pvals: list[float | None]) -> list[float | None]:
    valid_idx = [i for i, p in enumerate(pvals) if p is not None and not (math.isnan(float(p)) or math.isinf(float(p)))]
    m = len(valid_idx)
    out: list[float | None] = [None] * len(pvals)
    if m == 0:
        return out
    valid_p = [float(pvals[i]) for i in valid_idx]
    order = np.argsort(valid_p)
    adj = np.empty(m, dtype=float)
    running_min = 1.0
    for rev_rank in range(m - 1, -1, -1):
        pos = order[rev_rank]
        val = min(1.0, (m / (rev_rank + 1)) * valid_p[pos])
        running_min = min(running_min, val)
        adj[pos] = running_min
    for pos, orig_i in enumerate(valid_idx):
        out[orig_i] = float(adj[pos])
    return out


def tie_diagnostics(arr: np.ndarray) -> dict[str, Any]:
    n = int(len(arr))
    if n == 0:
        return {"has_ties": False, "n_unique": 0, "tie_fraction": 0.0}
    n_unique = int(len(np.unique(arr)))
    tie_frac = max(0.0, 1.0 - n_unique / n)
    return {"has_ties": bool(n_unique < n), "n_unique": n_unique, "tie_fraction": round(tie_frac, 4)}


def bootstrap_ci(
    stat_fn, arrays: tuple[np.ndarray, ...], n_boot: int = 1500, seed: int = 42, alpha: float = 0.05
) -> list[float] | None:
    rng = np.random.default_rng(seed)
    vals = []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for _ in range(n_boot):
            sample = tuple(a[rng.integers(0, len(a), size=len(a))] for a in arrays)
            try:
                v = stat_fn(*sample)
                if v is None:
                    continue
                vf = float(v)
                if not (math.isnan(vf) or math.isinf(vf)):
                    vals.append(vf)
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
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for _ in range(n_boot):
            idx = rng.integers(0, n, size=n)
            try:
                v = stat_fn(a[idx], b[idx])
                if v is None:
                    continue
                vf = float(v)
                if not (math.isnan(vf) or math.isinf(vf)):
                    vals.append(vf)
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
    if n_valid > 1:
        sd: float | None = float(np.std(valid, ddof=1))
        se: float | None = sd / math.sqrt(n_valid)
        if se > 0:
            t_crit = float(stats.t.ppf(0.975, df=n_valid - 1))
            mean_ci: list[float] | None = [mean - t_crit * se, mean + t_crit * se]
        else:
            mean_ci = [mean, mean]
        zero_var: bool | None = bool(sd == 0.0)
    else:
        sd = None
        se = None
        mean_ci = None
        zero_var = None
    q1, med, q3 = [float(x) for x in np.percentile(valid, [25, 50, 75])]
    iqr = q3 - q1
    med_ci = bootstrap_ci(lambda x: float(np.median(x)), (valid,), n_boot=1000, seed=seed) if n_valid >= 3 else None
    skew = float(stats.skew(valid, bias=False)) if (n_valid >= 3 and sd is not None and sd > 0) else None
    kurt = float(stats.kurtosis(valid, bias=False)) if (n_valid >= 4 and sd is not None and sd > 0) else None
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
        "zero_variance": zero_var,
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
    dag_stat: float | None = None
    dag_p: float | None = None
    if n <= 5000:
        sh_stat, sh_p = stats.shapiro(arr)
        method = "shapiro_wilk"
    else:
        rng = np.random.default_rng(seed)
        sub = rng.choice(arr, size=5000, replace=False)
        sh_stat, sh_p = stats.shapiro(sub)
        method = "dagostino_pearson_and_shapiro_sub5000"
        try:
            ds, dp = stats.normaltest(arr)
            dag_stat, dag_p = float(ds), float(dp)
        except Exception:
            dag_stat, dag_p = None, None
    note = None
    if n > 300:
        plausible = bool((sh_p >= 0.05) or (abs(skew) < 1.0 and abs(kurt) < 2.0))
        if sh_p < 0.05 and plausible:
            note = "Large-n Shapiro oversensitivity noted (|skew|<1, |kurtosis|<2); parametric & nonparametric cross-checked."
    else:
        plausible = bool(sh_p >= 0.05)
    res: dict[str, Any] = {
        "n": n,
        "method": method,
        "statistic": float(sh_stat),
        "p_value": float(sh_p),
        "skewness": skew,
        "excess_kurtosis": kurt,
        "normal_plausible": plausible,
        "note": note,
    }
    if dag_stat is not None:
        res["dagostino_pearson_stat"] = dag_stat
        res["dagostino_pearson_p"] = dag_p
    return res


def assess_homogeneity(groups: list[np.ndarray]) -> dict[str, Any]:
    if len(groups) < 2 or any(len(g) < 2 for g in groups):
        return {"status": "insufficient_n", "equal_var_plausible": None}
    zero_var = [i for i, g in enumerate(groups) if float(np.std(g, ddof=1)) == 0.0]
    if len(zero_var) == len(groups):
        return {"status": "all_groups_zero_variance", "equal_var_plausible": None}
    bf_stat, bf_p = stats.levene(*groups, center="median")
    lev_stat, lev_p = stats.levene(*groups, center="mean")
    bart_stat: float | None = None
    bart_p: float | None = None
    if not zero_var:
        try:
            bs, bp = stats.bartlett(*groups)
            if math.isfinite(float(bp)):
                bart_stat, bart_p = float(bs), float(bp)
        except Exception:
            pass
    return {
        "status": "ok",
        "primary_method": "brown_forsythe_levene_median",
        "brown_forsythe_stat": float(bf_stat),
        "brown_forsythe_p": float(bf_p),
        "levene_mean_stat": float(lev_stat),
        "levene_mean_p": float(lev_p),
        "bartlett_stat": bart_stat,
        "bartlett_p": bart_p,
        "equal_var_plausible": bool(bf_p >= 0.05) if not math.isnan(bf_p) else None,
        "zero_variance_group_indices": zero_var,
    }


def hedges_g_ind(x1: np.ndarray, x2: np.ndarray, pooled: bool = True) -> float | None:
    n1, n2 = len(x1), len(x2)
    if n1 < 2 or n2 < 2:
        return None
    v1 = float(np.var(x1, ddof=1))
    v2 = float(np.var(x2, ddof=1))
    if pooled:
        sp = math.sqrt(((n1 - 1) * v1 + (n2 - 1) * v2) / (n1 + n2 - 2))
        df = n1 + n2 - 2
    else:
        sp = math.sqrt((v1 + v2) / 2.0)
        df = n1 + n2 - 2
    if sp == 0.0:
        return None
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


def magnitude_label_d(val: float | None) -> str:
    if val is None or math.isnan(val):
        return "undefined"
    a = abs(val)
    if a < 0.2:
        return "negligible"
    if a < 0.5:
        return "small"
    if a < 0.8:
        return "medium"
    return "large"


def magnitude_label_r(val: float | None) -> str:
    if val is None or math.isnan(val):
        return "undefined"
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
    ties_combined = tie_diagnostics(np.concatenate([x1, x2]))
    warn_list: list[str] = []
    if n1 < 3 or n2 < 3:
        warn_list.append(
            f"Small group sample size (n1={n1}, n2={n2} < 3): normality cannot be assessed and statistical power is severely limited."
        )
    if both_zero_var:
        warn_list.append("Both groups have zero within-group variance; standardized parametric effect size (Hedges' g) and t-tests are undefined.")
    elif any_zero_var:
        warn_list.append("One group has zero variance; parametric homogeneity and pooled-variance inference are unreliable.")
    if ties_combined["tie_fraction"] >= 0.3:
        warn_list.append(f"Heavy ties detected (tie_fraction={ties_combined['tie_fraction']:.2f}); Mann-Whitney uses tie-corrected asymptotic approximation.")

    # Parametric: Student & Welch
    diff = float(np.mean(x1) - np.mean(x2))
    v1, v2 = float(np.var(x1, ddof=1)), float(np.var(x2, ddof=1))
    se_welch = math.sqrt(v1 / n1 + v2 / n2)
    sp2 = ((n1 - 1) * v1 + (n2 - 1) * v2) / (n1 + n2 - 2)
    se_student = math.sqrt(sp2 * (1.0 / n1 + 1.0 / n2)) if sp2 > 0 else 0.0
    if se_welch > 0:
        w_t, w_p = stats.ttest_ind(x1, x2, equal_var=False)
        num_df = (v1 / n1 + v2 / n2) ** 2
        den_df = ((v1 / n1) ** 2) / (n1 - 1) + ((v2 / n2) ** 2) / (n2 - 1)
        df_welch = num_df / den_df if den_df > 0 else float(n1 + n2 - 2)
        t_crit_w = float(stats.t.ppf(0.975, df=df_welch))
        diff_ci_welch = [diff - t_crit_w * se_welch, diff + t_crit_w * se_welch]
        s_t, s_p = stats.ttest_ind(x1, x2, equal_var=True)
        df_student = float(n1 + n2 - 2)
        t_crit_s = float(stats.t.ppf(0.975, df=df_student))
        diff_ci_student = [diff - t_crit_s * se_student, diff + t_crit_s * se_student] if se_student > 0 else [diff, diff]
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
            "df": df_student,
            "p_value": float(s_p),
            "mean_diff": diff,
            "mean_diff_ci95": diff_ci_student,
        }
    else:
        welch_res = {"method": "welch_t_test", "status": "unavailable_zero_variance", "mean_diff": diff}
        student_res = {"method": "student_t_test", "status": "unavailable_zero_variance", "mean_diff": diff}

    # Nonparametric: Mann-Whitney U (tie-safe)
    mw_method = "exact" if (not ties_combined["has_ties"] and n1 <= 8 and n2 <= 8) else "asymptotic"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        u_stat, u_p = stats.mannwhitneyu(x1, x2, alternative="two-sided", method=mw_method)
    if math.isnan(float(u_p)):
        u_p = 1.0
    cdelta = cliffs_delta_from_u(float(u_stat), n1, n2)
    hl_shift = hodges_lehmann_ind(x1, x2, seed=seed)
    mw_res = {
        "method": "mann_whitney_u",
        "mw_variant": mw_method,
        "has_ties": ties_combined["has_ties"],
        "tie_fraction": ties_combined["tie_fraction"],
        "statistic_U": float(u_stat),
        "p_value": float(u_p),
        "hodges_lehmann_shift": hl_shift,
    }

    # Effect sizes + 95% CIs
    g_pooled = hedges_g_ind(x1, x2, pooled=True)
    g_unpooled = hedges_g_ind(x1, x2, pooled=False)
    if g_pooled is not None:
        se_g = math.sqrt((n1 + n2) / (n1 * n2) + (g_pooled ** 2) / (2.0 * (n1 + n2)))
        g_ci_analytic = [g_pooled - 1.959964 * se_g, g_pooled + 1.959964 * se_g]
        g_ci_boot = bootstrap_ci(lambda a, b: hedges_g_ind(a, b, pooled=True), (x1, x2), n_boot=1200, seed=seed)
    else:
        g_ci_analytic = None
        g_ci_boot = None

    cdelta_ci = bootstrap_ci(
        lambda a, b: cliffs_delta_from_u(
            float(stats.mannwhitneyu(a, b, alternative="two-sided", method="asymptotic")[0]), len(a), len(b)
        ),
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
        rationale = "Normality assumption violated, small n (<3), or zero-variance group detected; nonparametric Mann-Whitney U selected with Welch's t cross-check."

    # Agreement check
    p_param = welch_res.get("p_value")
    p_nonp = mw_res.get("p_value")
    agreement = None if (p_param is None or p_nonp is None) else bool((p_param < 0.05) == (p_nonp < 0.05))
    if agreement is False:
        warn_list.append(
            f"Parametric (Welch p={p_param:.4g}) and nonparametric (Mann-Whitney p={p_nonp:.4g}) tests disagree at alpha=0.05; inspect skewness/outliers carefully."
        )

    primary_md_ci = student_res.get("mean_diff_ci95") if primary_choice == "student_t_test" else welch_res.get("mean_diff_ci95")

    return {
        "status": "ok",
        "design": "two_independent_groups",
        "direction": f"{g1_name} - {g2_name}",
        "unit": unit or "unspecified",
        "assumptions": {
            "normality": {g1_name: norm1, g2_name: norm2},
            "homogeneity_of_variance": hom,
            "ties": ties_combined,
        },
        "recommended_primary_method": primary_choice,
        "selection_rationale": rationale,
        "primary_result": primary_test,
        "all_tests": {"student_t": student_res, "welch_t": welch_res, "mann_whitney_u": mw_res},
        "parametric_nonparametric_agree_at_0_05": agreement,
        "warnings": warn_list,
        "effect_sizes": {
            "mean_difference": {
                "value": diff,
                "ci95": primary_md_ci,
                "ci95_welch": welch_res.get("mean_diff_ci95"),
                "ci95_student": student_res.get("mean_diff_ci95"),
                "unit": unit or "unspecified",
                "direction": f"{g1_name} - {g2_name}",
            },
            "hedges_g_pooled": {
                "value": g_pooled,
                "ci95_analytic": g_ci_analytic,
                "ci95_bootstrap": g_ci_boot,
                "magnitude_benchmark": magnitude_label_d(g_pooled),
            },
            "hedges_g_unpooled": {
                "value": g_unpooled,
                "ci95_bootstrap": (
                    bootstrap_ci(lambda a, b: hedges_g_ind(a, b, pooled=False), (x1, x2), n_boot=800, seed=seed)
                    if g_unpooled is not None
                    else None
                ),
                "magnitude_benchmark": magnitude_label_d(g_unpooled),
            },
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


def dunn_posthoc_z_p(arrays: list[np.ndarray], pairs: list[tuple[int, int]]) -> list[tuple[float, float]]:
    """Exact tie-corrected Dunn's test z-statistics and two-sided raw p-values using pooled ranks."""
    all_vals = np.concatenate(arrays)
    n_total = len(all_vals)
    ranks = stats.rankdata(all_vals, method="average")
    _, counts = np.unique(all_vals, return_counts=True)
    tie_corr = float(np.sum(counts * (counts * counts - 1))) / (12.0 * max(1, n_total - 1))
    var_base = n_total * (n_total + 1.0) / 12.0 - tie_corr

    mean_ranks = []
    offset = 0
    for arr in arrays:
        mean_ranks.append(float(np.mean(ranks[offset : offset + len(arr)])))
        offset += len(arr)

    out: list[tuple[float, float]] = []
    for i, j in pairs:
        ni, nj = len(arrays[i]), len(arrays[j])
        se = math.sqrt(max(0.0, var_base) * (1.0 / ni + 1.0 / nj))
        if se > 0:
            z = (mean_ranks[i] - mean_ranks[j]) / se
            p = float(2.0 * stats.norm.sf(abs(z)))
        else:
            z, p = 0.0, 1.0
        out.append((float(z), p))
    return out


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
    all_vals = np.concatenate(arrays)
    all_identical = bool(float(np.ptp(all_vals)) == 0.0)
    ties_combined = tie_diagnostics(all_vals)

    warn_list: list[str] = []
    small_groups = [n for n in names if len(group_map[n]) < 3]
    if small_groups:
        warn_list.append(f"Group(s) with n < 3 ({small_groups}): normality cannot be assessed; nonparametric fallback used.")
    if all_identical:
        warn_list.append("All observations across all groups are identical (zero total variance).")
    elif any_zero_var:
        zv_names = [n for n in names if float(np.std(group_map[n], ddof=1)) == 0.0]
        warn_list.append(f"Zero within-group variance in group(s) {zv_names}; parametric ANOVA/Welch unavailable.")
    ns_list = [len(a) for a in arrays]
    if max(ns_list) / max(1, min(ns_list)) >= 3.0:
        warn_list.append(f"Unbalanced group sizes (min n={min(ns_list)}, max n={max(ns_list)}); Welch ANOVA / Kruskal-Wallis preferred when variances differ.")
    if ties_combined["tie_fraction"] >= 0.3:
        warn_list.append(f"Heavy ties detected (tie_fraction={ties_combined['tie_fraction']:.2f}); tie-corrected Kruskal-Wallis & Dunn's post-hoc applied.")

    # Omnibus tests
    n_total = sum(ns_list)
    grand_mean = float(np.mean(all_vals))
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
    if all_identical:
        kw_stat, kw_p = 0.0, 1.0
        kw_res = {
            "method": "kruskal_wallis_h",
            "status": "all_values_identical",
            "statistic_H": 0.0,
            "df": float(k - 1),
            "p_value": 1.0,
        }
    else:
        kw_stat, kw_p = stats.kruskal(*arrays)
        kw_res = {"method": "kruskal_wallis_h", "statistic_H": float(kw_stat), "df": float(k - 1), "p_value": float(kw_p)}

    # Omnibus effect sizes
    eta_sq = ss_between / ss_total if ss_total > 0 else 0.0
    omega_sq = max(0.0, (ss_between - df_between * ms_within) / (ss_total + ms_within)) if (ss_total + ms_within) > 0 else 0.0
    eps_sq = max(0.0, (float(kw_stat) - k + 1.0) / (n_total - k)) if n_total > k else 0.0
    eps_sq_h_n1 = float(kw_stat) / (n_total - 1.0) if n_total > 1 else 0.0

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

    omega_ci = bootstrap_ci(_omega_fn, tuple(arrays), n_boot=800, seed=seed) if not all_identical else [0.0, 0.0]
    eps_ci = bootstrap_ci(_eps_fn, tuple(arrays), n_boot=800, seed=seed) if not all_identical else [0.0, 0.0]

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
        posthoc_choice = "dunn_and_pairwise_mann_whitney_holm_fdr"
        rationale = "Normality violated, small group n (<3), or zero-variance group detected; Kruskal-Wallis H + tie-corrected Dunn's & pairwise Mann-Whitney (Holm/BH-FDR) selected."

    # Pairwise post-hoc comparisons (Tukey + Games-Howell + Welch + Dunn + Mann-Whitney with Holm & BH-FDR)
    pairs = list(combinations(range(k), 2))
    dunn_zp = dunn_posthoc_z_p(arrays, pairs)
    tukey_p_matrix = None
    if hasattr(stats, "tukey_hsd") and not any_zero_var and ss_within > 0:
        try:
            tukey_p_matrix = stats.tukey_hsd(*arrays).pvalue
        except Exception:
            tukey_p_matrix = None

    pairwise_rows = []
    raw_mw_ps: list[float | None] = []
    raw_welch_ps: list[float | None] = []
    raw_dunn_ps: list[float | None] = []
    for pair_idx, (i, j) in enumerate(pairs):
        ni, nj = len(arrays[i]), len(arrays[j])
        xi, xj = arrays[i], arrays[j]
        vi, vj = float(np.var(xi, ddof=1)), float(np.var(xj, ddof=1))
        mdiff = float(np.mean(xi) - np.mean(xj))
        se_ij = math.sqrt(vi / ni + vj / nj)
        gh_p = None
        md_ci_w = None
        if se_ij > 0:
            den_ij = ((vi / ni) ** 2) / (ni - 1) + ((vj / nj) ** 2) / (nj - 1)
            df_gh = ((vi / ni + vj / nj) ** 2) / den_ij if den_ij > 0 else float(ni + nj - 2)
            t_c = float(stats.t.ppf(0.975, df=df_gh))
            md_ci_w = [mdiff - t_c * se_ij, mdiff + t_c * se_ij]
            if hasattr(stats, "studentized_range"):
                try:
                    q_stat = math.sqrt(2.0) * abs(mdiff) / se_ij
                    gh_val = float(stats.studentized_range.sf(q_stat, k, df_gh))
                    if math.isfinite(gh_val):
                        gh_p = gh_val
                except Exception:
                    gh_p = None
            w_p: float | None = float(stats.ttest_ind(xi, xj, equal_var=False)[1])
            if not math.isfinite(w_p):
                w_p = None
        else:
            w_p = None

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            u_s, mw_p = stats.mannwhitneyu(xi, xj, alternative="two-sided", method="asymptotic")
        mw_pf = 1.0 if math.isnan(float(mw_p)) else float(mw_p)
        dunn_z, dunn_p = dunn_zp[pair_idx]
        raw_mw_ps.append(mw_pf)
        raw_welch_ps.append(w_p)
        raw_dunn_ps.append(dunn_p)
        pairwise_rows.append(
            {
                "pair": f"{names[i]} vs {names[j]}",
                "mean_diff": mdiff,
                "mean_diff_ci95_welch": md_ci_w,
                "hedges_g": hedges_g_ind(xi, xj, pooled=True),
                "cliffs_delta": cliffs_delta_from_u(float(u_s), ni, nj),
                "p_tukey_hsd": float(tukey_p_matrix[i, j]) if tukey_p_matrix is not None else None,
                "p_games_howell": gh_p,
                "z_dunn": dunn_z,
                "p_dunn_raw": dunn_p,
                "p_welch_raw": w_p,
                "p_mw_raw": mw_pf,
            }
        )

    mw_holm = holm_adjust(raw_mw_ps)
    mw_fdr = bh_adjust(raw_mw_ps)
    w_holm = holm_adjust(raw_welch_ps)
    w_fdr = bh_adjust(raw_welch_ps)
    d_holm = holm_adjust(raw_dunn_ps)
    d_fdr = bh_adjust(raw_dunn_ps)
    for idx, row in enumerate(pairwise_rows):
        row["p_dunn_holm"] = d_holm[idx]
        row["p_dunn_bh_fdr"] = d_fdr[idx]
        row["p_mw_holm"] = mw_holm[idx]
        row["p_mw_bh_fdr"] = mw_fdr[idx]
        row["p_welch_holm"] = w_holm[idx]
        row["p_welch_bh_fdr"] = w_fdr[idx]

    return {
        "status": "ok",
        "design": f"k_independent_groups (k={k})",
        "unit": unit or "unspecified",
        "assumptions": {
            "normality": norms,
            "homogeneity_of_variance": hom,
            "ties": ties_combined,
        },
        "recommended_primary_method": primary_choice,
        "recommended_posthoc_method": posthoc_choice,
        "selection_rationale": rationale,
        "primary_result": primary_test,
        "all_omnibus_tests": {"one_way_anova": anova_res, "welch_anova": welch_res, "kruskal_wallis": kw_res},
        "warnings": warn_list,
        "effect_sizes": {
            "eta_squared": eta_sq,
            "omega_squared": {"value": omega_sq, "ci95_bootstrap": omega_ci},
            "epsilon_squared_kw": {
                "value": eps_sq,
                "formula": "(H - k + 1) / (N - k)",
                "epsilon_squared_h_over_n_minus_1": eps_sq_h_n1,
                "ci95_bootstrap": eps_ci,
            },
            "ci_meaning": CI_MEANING,
        },
        "posthoc_family_size": len(pairwise_rows),
        "posthoc_pairwise": pairwise_rows,
    }


def compare_paired(
    a_name: str,
    a_raw: pd.Series,
    b_name: str,
    b_raw: pd.Series,
    unit: str | None,
    seed: int,
    alignment_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    dfp = pd.DataFrame({"a": pd.to_numeric(a_raw, errors="coerce"), "b": pd.to_numeric(b_raw, errors="coerce")})
    n_total = len(dfp)
    valid = dfp.dropna()
    n_pairs = len(valid)
    if n_pairs < 3:
        out_insuff: dict[str, Any] = {
            "status": "insufficient_sample_size",
            "n_complete_pairs": n_pairs,
            "n_dropped": n_total - n_pairs,
            "reason": "At least 3 complete paired observations are required.",
        }
        if alignment_info:
            out_insuff["id_alignment"] = alignment_info
        return out_insuff
    a = valid["a"].to_numpy(dtype=float)
    b = valid["b"].to_numpy(dtype=float)
    diffs = a - b
    norm_d = assess_normality(diffs, seed)
    ties_d = tie_diagnostics(diffs)
    md = float(np.mean(diffs))
    sd = float(np.std(diffs, ddof=1))
    se = sd / math.sqrt(n_pairs)
    warn_list: list[str] = []
    if alignment_info:
        if alignment_info.get("unmatched_ids_dropped", 0) > 0:
            warn_list.append(
                f"Dropped {alignment_info['unmatched_ids_dropped']} unmatched subject/pair ID(s) missing one condition."
            )
        if alignment_info.get("duplicate_id_group_pairs_flagged", 0) > 0:
            warn_list.append(
                f"Detected {alignment_info['duplicate_id_group_pairs_flagged']} duplicate (id, condition) entries; averaged within cell or verify data integrity."
            )
    if n_pairs < 6:
        warn_list.append(f"Small paired sample size (n={n_pairs} < 6): two-sided Wilcoxon signed-rank minimum achievable p is >= {2.0 / (2 ** n_pairs):.4f}.")

    if sd > 0:
        t_stat, t_p = stats.ttest_rel(a, b)
        t_crit = float(stats.t.ppf(0.975, df=n_pairs - 1))
        ci_md = [md - t_crit * se, md + t_crit * se]
        j = 1.0 - 3.0 / (4.0 * (n_pairs - 1) - 1.0)
        gz: float | None = (md / sd) * j
        se_gz = math.sqrt(1.0 / n_pairs + (gz ** 2) / (2.0 * n_pairs))
        gz_ci: list[float] | None = [gz - 1.959964 * se_gz, gz + 1.959964 * se_gz]
        paired_t = {"method": "paired_t_test", "statistic_t": float(t_stat), "df": float(n_pairs - 1), "p_value": float(t_p)}
    else:
        ci_md = [md, md]
        gz, gz_ci = None, None
        paired_t = {"method": "paired_t_test", "status": "unavailable_zero_diff_variance"}
        warn_list.append("Paired differences have zero variance (all diffs identical); paired t-test and Hedges' gz are undefined.")

    nonzero = diffs[diffs != 0]
    n_zero_diffs = int(n_pairs - len(nonzero))
    if len(nonzero) >= 1:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            w_stat, w_p = stats.wilcoxon(a, b, zero_method="wilcox", alternative="two-sided")
        ranks = stats.rankdata(np.abs(nonzero))
        w_plus = float(np.sum(ranks[nonzero > 0]))
        w_minus = float(np.sum(ranks[nonzero < 0]))
        r_rb = (w_plus - w_minus) / (w_plus + w_minus) if (w_plus + w_minus) > 0 else 0.0
        wilcox = {
            "method": "wilcoxon_signed_rank",
            "statistic_W": float(w_stat),
            "p_value": 1.0 if math.isnan(float(w_p)) else float(w_p),
            "n_nonzero_diffs": int(len(nonzero)),
            "n_zero_diffs": n_zero_diffs,
        }
    else:
        r_rb = 0.0
        wilcox = {
            "method": "wilcoxon_signed_rank",
            "status": "all_differences_zero",
            "p_value": 1.0,
            "n_nonzero_diffs": 0,
            "n_zero_diffs": n_zero_diffs,
        }

    # Hodges-Lehmann pseudomedian & matched rank-biserial bootstrap 95% CIs
    # Use the EXACT same Walsh pseudomedian estimator for both point estimate and bootstrap CI across all n
    def _walsh_hl(d_arr: np.ndarray, pair_seed: int) -> float:
        m = len(d_arr)
        if m <= 250:
            w = (d_arr[:, None] + d_arr[None, :])[np.triu_indices(m)] / 2.0
            return float(np.median(w))
        rng_hl = np.random.default_rng(pair_seed)
        idx_i = rng_hl.integers(0, m, size=8000)
        idx_j = rng_hl.integers(0, m, size=8000)
        return float(np.median(0.5 * (d_arr[idx_i] + d_arr[idx_j])))

    def _matched_r_rb_fn(xa: np.ndarray, xb: np.ndarray) -> float:
        d = xa - xb
        nz = d[d != 0]
        if len(nz) == 0:
            return 0.0
        rk = stats.rankdata(np.abs(nz))
        wp = float(np.sum(rk[nz > 0]))
        wm = float(np.sum(rk[nz < 0]))
        return (wp - wm) / (wp + wm) if (wp + wm) > 0 else 0.0

    hl_pseudo = _walsh_hl(diffs, seed)
    hl_ci = bootstrap_paired_ci(lambda x, y: float(np.median(x - y)), a, b, n_boot=1000, seed=seed)
    hl_pseudo_ci = bootstrap_paired_ci(lambda x, y: _walsh_hl(x - y, seed), a, b, n_boot=600, seed=seed)
    r_rb_ci = bootstrap_paired_ci(_matched_r_rb_fn, a, b, n_boot=800, seed=seed)

    if norm_d.get("normal_plausible") and sd > 0:
        primary_choice = "paired_t_test"
        primary_test = paired_t
        rationale = "Paired differences pass normality check; Paired t-test selected with Wilcoxon cross-check."
    else:
        primary_choice = "wilcoxon_signed_rank"
        primary_test = wilcox
        rationale = "Paired differences non-normal or zero-variance; Wilcoxon signed-rank selected."

    out: dict[str, Any] = {
        "status": "ok",
        "design": "two_paired_groups",
        "direction": f"{a_name} - {b_name}",
        "unit": unit or "unspecified",
        "n_total": n_total,
        "n_complete_pairs": n_pairs,
        "n_dropped_incomplete": n_total - n_pairs,
        "assumptions": {"normality_of_differences": norm_d, "ties_in_differences": ties_d},
        "recommended_primary_method": primary_choice,
        "selection_rationale": rationale,
        "primary_result": primary_test,
        "all_tests": {"paired_t": paired_t, "wilcoxon_signed_rank": wilcox},
        "warnings": warn_list,
        "effect_sizes": {
            "mean_difference": {"value": md, "ci95": ci_md, "unit": unit or "unspecified"},
            "hedges_gz": {"value": gz, "ci95_analytic": gz_ci, "magnitude_benchmark": magnitude_label_d(gz)},
            "matched_rank_biserial_r": {"value": r_rb, "ci95_bootstrap": r_rb_ci, "magnitude_benchmark": magnitude_label_r(r_rb)},
            "median_diff_and_hl": {
                "hodges_lehmann_pseudomedian": hl_pseudo,
                "hodges_lehmann_ci95_bootstrap": hl_pseudo_ci,
                "median_diff_ci95_bootstrap": hl_ci,
            },
            "ci_meaning": CI_MEANING,
        },
    }
    if alignment_info:
        out["id_alignment"] = alignment_info
    return out


def _norm_level_label(v: Any) -> str:
    if isinstance(v, (float, np.floating)) and math.isfinite(float(v)) and float(v).is_integer():
        return str(int(v))
    s = str(v).strip()
    if s.endswith(".0"):
        try:
            fv = float(s)
            if math.isfinite(fv) and fv.is_integer():
                return str(int(fv))
        except Exception:
            pass
    return s


def align_paired_long(
    df: pd.DataFrame, target: str, group_col: str, id_col: str, level_a: Any = None, level_b: Any = None
) -> tuple[str, pd.Series, str, pd.Series, dict[str, Any]] | dict[str, Any]:
    sub = df[[id_col, group_col, target]].copy()
    sub[target] = pd.to_numeric(sub[target], errors="coerce")
    sub = sub.dropna(subset=[id_col, group_col])
    sub["_grp_str"] = sub[group_col].map(_norm_level_label)
    levels = sorted(sub["_grp_str"].unique().tolist())
    if level_a is not None and level_b is not None:
        la, lb = _norm_level_label(level_a), _norm_level_label(level_b)
        if la not in levels or lb not in levels:
            return {"status": "missing_levels", "requested": [la, lb], "available_levels": levels}
    else:
        if len(levels) != 2:
            return {
                "status": "ambiguous_paired_levels",
                "available_levels": levels,
                "reason": "Long-format paired_compare requires exactly 2 group levels or explicit level_a & level_b.",
            }
        # Deterministic ordering: level_a = second (often post/treated), level_b = first (often pre/baseline)
        lb, la = levels[0], levels[1]

    sub = sub[sub["_grp_str"].isin([la, lb])].copy()
    dup_cells = int(sub.duplicated(subset=[id_col, "_grp_str"]).sum())
    piv = sub.pivot_table(index=id_col, columns="_grp_str", values=target, aggfunc="mean")
    n_unique_ids = int(len(piv))
    matched = piv.dropna(subset=[la, lb]) if (la in piv.columns and lb in piv.columns) else pd.DataFrame(columns=[la, lb])
    unmatched = n_unique_ids - int(len(matched))
    align_info = {
        "alignment_mode": "long_id_aligned",
        "id_col": id_col,
        "group_col": group_col,
        "level_a": la,
        "level_b": lb,
        "n_unique_ids_seen": n_unique_ids,
        "n_matched_ids": int(len(matched)),
        "unmatched_ids_dropped": unmatched,
        "duplicate_id_group_pairs_flagged": dup_cells,
    }
    return la, matched[la].reset_index(drop=True), lb, matched[lb].reset_index(drop=True), align_info


def correlate_pair(x_name: str, x_raw: pd.Series, y_name: str, y_raw: pd.Series, seed: int) -> dict[str, Any]:
    dfp = pd.DataFrame({"x": pd.to_numeric(x_raw, errors="coerce"), "y": pd.to_numeric(y_raw, errors="coerce")})
    n_total = len(dfp)
    valid = dfp.dropna()
    n = len(valid)
    if n < 3:
        return {"status": "insufficient_sample_size", "pair": f"{x_name} vs {y_name}", "n_complete_pairs": n, "n_dropped": n_total - n}
    x = valid["x"].to_numpy(dtype=float)
    y = valid["y"].to_numpy(dtype=float)
    if float(np.std(x, ddof=1)) == 0.0 or float(np.std(y, ddof=1)) == 0.0:
        return {"status": "zero_variance", "pair": f"{x_name} vs {y_name}", "n_complete_pairs": n}

    norm_x = assess_normality(x, seed)
    norm_y = assess_normality(y, seed)
    ties_x = tie_diagnostics(x)
    ties_y = tie_diagnostics(y)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        pr, pp = stats.pearsonr(x, y)
        sr, sp = stats.spearmanr(x, y)
        kt, kp = stats.kendalltau(x, y)

    # Fisher-z CI for Pearson r (undefined when n <= 3 because SE = 1/sqrt(n-3))
    pr_ci: list[float] | None
    if n <= 3:
        pr_ci = None
    elif abs(float(pr)) < 0.999999:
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

    warn_list: list[str] = []
    if ties_x["tie_fraction"] >= 0.3 or ties_y["tie_fraction"] >= 0.3:
        warn_list.append(
            f"Heavy ties detected (x tie_fraction={ties_x['tie_fraction']:.2f}, y tie_fraction={ties_y['tie_fraction']:.2f}); Kendall tau-b is especially informative alongside Spearman rho."
        )
    if abs(float(pr) - float(sr)) >= 0.2:
        warn_list.append(
            f"Substantial divergence between Pearson r ({float(pr):.3f}) and Spearman rho ({float(sr):.3f}); check outliers or nonlinear monotonicity."
        )

    return {
        "status": "ok",
        "design": "correlation",
        "pair": f"{x_name} vs {y_name}",
        "n_total": n_total,
        "n_complete_pairs": n,
        "n_dropped_incomplete": n_total - n,
        "assumptions": {"normality": {x_name: norm_x, y_name: norm_y}, "ties": {x_name: ties_x, y_name: ties_y}},
        "recommended_primary_method": primary_choice,
        "selection_rationale": rationale,
        "warnings": warn_list,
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
    missing_cols = [c for c in [target] + list(predictors) if c not in df.columns]
    if missing_cols:
        return {"status": "missing_columns", "missing_columns": missing_cols}

    dropped_predictors: list[dict[str, str]] = []
    warn_list: list[str] = []
    clean_preds: list[str] = []
    seen_preds: set[str] = set()
    for p in predictors:
        if p == target:
            dropped_predictors.append({"column": str(p), "reason": "same_as_target"})
            warn_list.append(f"Excluded predictor '{p}' because it equals target column.")
            continue
        if p in seen_preds:
            dropped_predictors.append({"column": str(p), "reason": "duplicate_predictor"})
            warn_list.append(f"Deduplicated repeated predictor '{p}'.")
            continue
        seen_preds.add(p)
        clean_preds.append(p)
    if not clean_preds:
        return {"status": "no_valid_predictors", "dropped_predictors": dropped_predictors}

    orig_index = df.index
    raw_sub = df[[target] + clean_preds].copy().reset_index(drop=True)
    n_total = len(raw_sub)
    y_num = pd.to_numeric(raw_sub[target], errors="coerce")

    # Separate numeric vs categorical predictors (auto reference-coded dummies for low-cardinality categoricals)
    X_parts: list[pd.DataFrame] = []
    categorical_encodings: dict[str, Any] = {}

    for col in clean_preds:
        coerced = pd.to_numeric(raw_sub[col], errors="coerce")
        non_null_raw = int(raw_sub[col].notna().sum())
        if non_null_raw > 0 and int(coerced.notna().sum()) / non_null_raw >= 0.8:
            X_parts.append(coerced.to_frame(name=col))
        else:
            n_levels = int(raw_sub[col].dropna().nunique())
            if 2 <= n_levels <= 15:
                levels = sorted(raw_sub[col].dropna().astype(str).unique().tolist())
                ref_lvl = levels[0]
                cat_s = pd.Categorical(raw_sub[col].astype(str).where(raw_sub[col].notna(), np.nan), categories=levels)
                dummies = pd.get_dummies(cat_s, prefix=col, drop_first=True, dtype=float)
                dummies.index = raw_sub.index
                dummies.loc[raw_sub[col].isna(), :] = np.nan
                X_parts.append(dummies)
                categorical_encodings[col] = {"reference_level": ref_lvl, "dummy_columns": list(dummies.columns)}
            else:
                dropped_predictors.append({"column": col, "reason": f"non_numeric_with_{n_levels}_levels"})
                warn_list.append(f"Dropped predictor '{col}' (non-numeric with {n_levels} levels).")

    if not X_parts:
        return {"status": "no_valid_predictors", "dropped_predictors": dropped_predictors}

    X_df_all = pd.concat(X_parts, axis=1)
    combined = pd.concat([y_num.rename(target), X_df_all], axis=1).dropna()
    n = len(combined)
    y = combined[target].to_numpy(dtype=float)

    # Drop zero-variance predictors before fitting so design matrix does not crash OLS/VIF/HC3
    active_preds: list[str] = []
    for col in X_df_all.columns:
        if float(np.std(combined[col].to_numpy(dtype=float), ddof=1)) == 0.0 if n > 1 else True:
            dropped_predictors.append({"column": str(col), "reason": "zero_variance"})
            warn_list.append(f"Dropped constant/zero-variance predictor '{col}' prior to OLS fit.")
        else:
            active_preds.append(str(col))

    p_k = len(active_preds)
    if p_k == 0:
        return {"status": "all_predictors_constant", "n_complete": n, "dropped_predictors": dropped_predictors}
    if n <= p_k + 2:
        return {"status": "insufficient_sample_size", "n_complete": n, "n_predictors": p_k, "dropped_predictors": dropped_predictors}
    if float(np.std(y, ddof=1)) == 0.0:
        return {"status": "zero_variance_target", "target": target, "n_complete": n}

    try:
        import statsmodels.api as sm  # type: ignore
        from statsmodels.stats.diagnostic import het_breuschpagan  # type: ignore
        from statsmodels.stats.outliers_influence import variance_inflation_factor  # type: ignore
        from statsmodels.stats.stattools import durbin_watson  # type: ignore
        has_sm = True
    except Exception:
        has_sm = False

    X_raw = combined[active_preds]
    intercept_name = "_intercept" if "const" in active_preds else "const"
    if not has_sm:
        # Pure NumPy/SciPy OLS fallback
        X_mat = np.column_stack([np.ones(n), X_raw.to_numpy(dtype=float)])
        beta, _, rank, _ = np.linalg.lstsq(X_mat, y, rcond=None)
        y_hat = X_mat @ beta
        resid = y - y_hat
        df_model = max(1, rank - 1)
        df_resid = max(1, n - rank)
        mse = float(np.sum(resid ** 2)) / df_resid
        cov = mse * np.linalg.pinv(X_mat.T @ X_mat)
        se_arr = np.sqrt(np.maximum(0.0, np.diag(cov)))
        t_vals = np.divide(beta, se_arr, out=np.zeros_like(beta), where=se_arr > 0)
        p_vals = 2.0 * stats.t.sf(np.abs(t_vals), df=df_resid)
        t_crit = float(stats.t.ppf(0.975, df=df_resid))
        ss_tot = float(np.sum((y - np.mean(y)) ** 2))
        ss_res = float(np.sum(resid ** 2))
        r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0
        adj_r2 = 1.0 - (1.0 - r2) * (n - 1) / df_resid
        f_stat = ((ss_tot - ss_res) / df_model) / mse if mse > 0 else None
        f_p = float(stats.f.sf(f_stat, df_model, df_resid)) if f_stat is not None else None
        terms = [intercept_name] + active_preds
        return {
            "status": "ok",
            "design": "ols_linear_regression_numpy_fallback",
            "target": target,
            "predictors": active_preds,
            "categorical_encodings": categorical_encodings,
            "dropped_predictors": dropped_predictors,
            "n_total": n_total,
            "n_complete": n,
            "n_dropped_incomplete": n_total - n,
            "se_type_used": "classical_OLS_numpy_fallback",
            "warnings": warn_list + ["statsmodels unavailable; used NumPy/SciPy OLS fallback without BP/VIF."],
            "model_fit": {
                "r_squared": r2,
                "adj_r_squared": adj_r2,
                "f_statistic": f_stat,
                "df_model": float(df_model),
                "df_resid": float(df_resid),
                "f_p_value": f_p,
                "rmse": math.sqrt(float(np.mean(resid ** 2))),
            },
            "coefficients": [
                {
                    "term": terms[i],
                    "estimate": float(beta[i]),
                    "se": float(se_arr[i]),
                    "t_value": float(t_vals[i]),
                    "p_value": float(p_vals[i]),
                    "ci95": [float(beta[i] - t_crit * se_arr[i]), float(beta[i] + t_crit * se_arr[i])],
                }
                for i in range(len(terms))
            ],
            "ci_meaning": CI_MEANING,
        }

    X = X_raw.copy()
    X.insert(0, intercept_name, 1.0)
    exog_arr = X.to_numpy(dtype=float)
    rank = int(np.linalg.matrix_rank(exog_arr))
    full_rank = bool(rank == exog_arr.shape[1])
    cond_no = float(np.linalg.cond(exog_arr)) if full_rank else float("inf")
    if not full_rank:
        warn_list.append(
            f"Rank-deficient design matrix (rank={rank} < {exog_arr.shape[1]} columns): perfect multicollinearity detected; coefficient estimates are not uniquely identified."
        )
    elif cond_no > 1e4:
        warn_list.append(f"High condition number ({cond_no:.2e}): strong collinearity or unscaled predictors.")

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        model = sm.OLS(y, X).fit()
    resid = np.asarray(model.resid, dtype=float)
    resid_norm = assess_normality(resid, seed)
    dw_stat = float(durbin_watson(resid))

    # Leverage & Cook's D
    try:
        infl = model.get_influence()
        hat_diag = np.asarray(infl.hat_matrix_diag, dtype=float)
        max_leverage = float(np.max(hat_diag)) if len(hat_diag) else 0.0
        cooks_d = np.asarray(infl.cooks_distance[0], dtype=float)
        cooks_d_clean = np.where(np.isfinite(cooks_d), cooks_d, 0.0)
    except Exception:
        max_leverage = 0.0
        cooks_d_clean = np.zeros(n, dtype=float)
    infl_thresh = 4.0 / n
    infl_mask = cooks_d_clean > infl_thresh
    infl_count = int(np.sum(infl_mask))
    infl_indices = [
        int(orig_index[int(combined.index[i])]) if isinstance(orig_index[int(combined.index[i])], (int, np.integer)) else str(orig_index[int(combined.index[i])])
        for i in np.where(infl_mask)[0][:20]
    ]
    max_cooks = float(np.max(cooks_d_clean)) if len(cooks_d_clean) else 0.0

    # Breusch-Pagan heteroscedasticity test + safe robust SE switch
    bp_lm = bp_p = None
    heteroscedastic = False
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            lm_v, p_v, _, _ = het_breuschpagan(resid, model.model.exog)
        if math.isfinite(float(p_v)):
            bp_lm, bp_p = float(lm_v), float(p_v)
            heteroscedastic = bool(bp_p < 0.05)
    except Exception as exc:
        warn_list.append(f"Breusch-Pagan test unavailable ({exc}).")

    se_type = "classical_OLS"
    active_model = model
    if heteroscedastic:
        if not full_rank or max_leverage >= 0.9999:
            try:
                cand = model.get_robustcov_results(cov_type="HC1")
                if np.all(np.isfinite(np.asarray(cand.bse, dtype=float))):
                    active_model = cand
                    se_type = "HC1_heteroscedasticity_robust_high_leverage_fallback"
                    warn_list.append(
                        f"HC3 unstable (full_rank={full_rank}, max_leverage={max_leverage:.4f}); switched to HC1 robust SE."
                    )
            except Exception:
                warn_list.append("Robust SE failed due to singular/high-leverage design; retained classical OLS SE with caution.")
        else:
            try:
                cand = model.get_robustcov_results(cov_type="HC3")
                if np.all(np.isfinite(np.asarray(cand.bse, dtype=float))):
                    active_model = cand
                    se_type = "HC3_heteroscedasticity_robust"
                else:
                    cand1 = model.get_robustcov_results(cov_type="HC1")
                    active_model = cand1
                    se_type = "HC1_heteroscedasticity_robust_fallback"
                    warn_list.append("HC3 produced non-finite SEs; fell back to HC1 robust SE.")
            except Exception:
                warn_list.append("HC3 robust SE computation failed; retained classical OLS SE.")

    # Standardized beta
    y_sd = float(np.std(y, ddof=1))
    std_betas = {}
    for col in active_preds:
        x_sd = float(np.std(combined[col].to_numpy(dtype=float), ddof=1))
        std_betas[col] = float(model.params[col] * x_sd / y_sd) if y_sd > 0 else None

    vifs: dict[str, float | None] = {}
    high_vif_cols: list[dict[str, Any]] = []
    if p_k >= 2:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            for idx, col in enumerate(X.columns):
                if col == intercept_name:
                    continue
                try:
                    vf = float(variance_inflation_factor(exog_arr, idx))
                    if math.isinf(vf) or math.isnan(vf):
                        vifs[col] = None
                        high_vif_cols.append({"predictor": col, "vif": "infinite_perfect_collinearity"})
                    else:
                        vifs[col] = vf
                        if vf >= 10.0:
                            high_vif_cols.append({"predictor": col, "vif": round(vf, 3), "severity": "severe_ge_10"})
                        elif vf >= 5.0:
                            high_vif_cols.append({"predictor": col, "vif": round(vf, 3), "severity": "moderate_ge_5"})
                except Exception:
                    vifs[col] = None
                    high_vif_cols.append({"predictor": col, "vif": "computation_error"})
    if high_vif_cols:
        warn_list.append(f"Multicollinearity warning (VIF >= 5 or infinite): {high_vif_cols}")

    def _safe_scalar(val: Any) -> float | None:
        try:
            arr = np.asarray(val, dtype=float).ravel()
            if arr.size == 0:
                return None
            v = float(arr[0])
            return v if math.isfinite(v) else None
        except Exception:
            return None

    params_arr = np.asarray(active_model.params, dtype=float)
    bse_arr = np.asarray(active_model.bse, dtype=float)
    tvals_arr = np.asarray(active_model.tvalues, dtype=float)
    pvals_arr = np.asarray(active_model.pvalues, dtype=float)
    ci_arr = np.asarray(active_model.conf_int(alpha=0.05), dtype=float)
    coef_table = []
    for idx, name in enumerate(X.columns):
        coef_table.append(
            {
                "term": str(name),
                "estimate": _safe_scalar(params_arr[idx]),
                "se": _safe_scalar(bse_arr[idx]),
                "t_value": _safe_scalar(tvals_arr[idx]),
                "p_value": _safe_scalar(pvals_arr[idx]),
                "ci95": [_safe_scalar(ci_arr[idx, 0]), _safe_scalar(ci_arr[idx, 1])],
                "standardized_beta": std_betas.get(str(name)),
                "vif": vifs.get(str(name)),
            }
        )

    f_val_classical = _safe_scalar(getattr(model, "fvalue", None))
    f_p_classical = _safe_scalar(getattr(model, "f_pvalue", None))
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            f_val_active = _safe_scalar(active_model.fvalue)
            f_p_active = _safe_scalar(active_model.f_pvalue)
    except Exception:
        f_val_active, f_p_active = f_val_classical, f_p_classical
    if f_val_active is None:
        f_val_active = f_val_classical
    if f_p_active is None:
        f_p_active = f_p_classical

    return {
        "status": "ok",
        "design": "ols_linear_regression",
        "target": target,
        "predictors": active_preds,
        "categorical_encodings": categorical_encodings,
        "dropped_predictors": dropped_predictors,
        "n_total": n_total,
        "n_complete": n,
        "n_dropped_incomplete": n_total - n,
        "se_type_used": se_type,
        "warnings": warn_list,
        "model_fit": {
            "r_squared": _safe_scalar(model.rsquared),
            "adj_r_squared": _safe_scalar(model.rsquared_adj),
            "f_statistic": f_val_active,
            "f_statistic_classical": f_val_classical,
            "df_model": _safe_scalar(model.df_model),
            "df_resid": _safe_scalar(model.df_resid),
            "f_p_value": f_p_active,
            "f_p_value_classical": f_p_classical,
            "rmse": float(math.sqrt(np.mean(resid ** 2))),
            "aic": _safe_scalar(model.aic),
            "bic": _safe_scalar(model.bic),
        },
        "diagnostics": {
            "residual_normality": resid_norm,
            "breusch_pagan": {"lm_stat": bp_lm, "p_value": bp_p, "heteroscedastic": heteroscedastic},
            "durbin_watson": dw_stat,
            "design_matrix_rank": rank,
            "full_rank": full_rank,
            "condition_number": cond_no if math.isfinite(cond_no) else None,
            "max_leverage": max_leverage,
            "high_vif_predictors": high_vif_cols,
            "cooks_distance_gt_4_over_n_count": infl_count,
            "cooks_threshold": infl_thresh,
            "max_cooks_distance": max_cooks,
            "influential_row_indices": infl_indices,
        },
        "coefficients": coef_table,
        "ci_meaning": CI_MEANING,
    }


def _chi2_stat_from_codes(codes_a: np.ndarray, codes_b: np.ndarray, n_a: int, n_b: int) -> float:
    idx = codes_a * n_b + codes_b
    obs = np.bincount(idx, minlength=n_a * n_b).reshape((n_a, n_b)).astype(float)
    row_sums = obs.sum(axis=1, keepdims=True)
    col_sums = obs.sum(axis=0, keepdims=True)
    tot = obs.sum()
    if tot <= 0:
        return 0.0
    exp = (row_sums @ col_sums) / tot
    valid = exp > 0
    return float(np.sum(((obs[valid] - exp[valid]) ** 2) / exp[valid]))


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
    cochran_ok = bool(min_exp >= 1.0 and pct_lt5 <= 0.2 and (not (r == 2 and c == 2) or min_exp >= 5.0))
    use_fisher = bool((r == 2 and c == 2) and (min_exp < 5.0))
    use_mc_exact = bool((not use_fisher) and (not cochran_ok))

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

    # Fast vectorized codes for Monte Carlo permutation exact test and Cramér's V bootstrap
    codes_a, _ = pd.factorize(sub[col_a], sort=True)
    codes_b, _ = pd.factorize(sub[col_b], sort=True)

    mc_exact_res = None
    if use_mc_exact:
        rng_mc = np.random.default_rng(seed)
        n_perm = 2000
        exceed = 0
        obs_chi2 = float(chi2)
        for _ in range(n_perm):
            perm_b = rng_mc.permutation(codes_b)
            if _chi2_stat_from_codes(codes_a, perm_b, r, c) >= obs_chi2 - 1e-12:
                exceed += 1
        mc_p = (exceed + 1.0) / (n_perm + 1.0)
        mc_exact_res = {
            "method": "monte_carlo_chi_square_exact",
            "statistic_chi2": obs_chi2,
            "p_value": mc_p,
            "n_permutations": n_perm,
            "seed": seed,
        }

    def _v_boot(sa, sb):
        idx = sa * c + sb
        t = np.bincount(idx, minlength=r * c).reshape((r, c)).astype(float)
        t = t[t.sum(axis=1) > 0]
        t = t[:, t.sum(axis=0) > 0]
        if t.shape[0] < 2 or t.shape[1] < 2:
            return None
        ch, _, _, _ = stats.chi2_contingency(t, correction=False)
        return math.sqrt((float(ch) / len(sa)) / min(t.shape[0] - 1, t.shape[1] - 1))

    v_ci = bootstrap_paired_ci(_v_boot, codes_a, codes_b, n_boot=600, seed=seed)

    warn_list: list[str] = []
    if use_fisher:
        primary_choice = "fisher_exact"
        primary_test = fisher_res
        rationale = f"2x2 table has minimum expected count {min_exp:.2f} < 5; Fisher's exact test selected."
    elif use_mc_exact and mc_exact_res is not None:
        primary_choice = "monte_carlo_chi_square_exact"
        primary_test = mc_exact_res
        rationale = (
            f"Sparse {r}x{c} table violates Cochran's expected-count rule (min_expected={min_exp:.2f}, {pct_lt5:.1%} cells < 5); "
            f"deterministic Monte Carlo permutation exact chi-square test (2000 perms, seed={seed}) selected."
        )
        warn_list.append(rationale)
    else:
        primary_choice = "pearson_chi_square"
        primary_test = {"method": "pearson_chi_square", "statistic_chi2": float(chi2), "df": float(dof), "p_value": float(chi2_p)}
        rationale = "Expected count assumptions met; Pearson chi-square selected."

    exp_df = pd.DataFrame(expected, index=ct.index, columns=ct.columns)
    return {
        "status": "ok",
        "design": f"contingency_{r}x{c}",
        "variables": [col_a, col_b],
        "row_labels": [str(x) for x in ct.index.tolist()],
        "col_labels": [str(x) for x in ct.columns.tolist()],
        "n_complete": n,
        "observed_table": ct.to_dict(),
        "expected_table": exp_df.to_dict(),
        "min_expected_count": min_exp,
        "pct_expected_lt_5": pct_lt5,
        "recommended_primary_method": primary_choice,
        "selection_rationale": rationale,
        "primary_result": primary_test,
        "warnings": warn_list,
        "chi_square": {"statistic_chi2": float(chi2), "df": float(dof), "p_value": float(chi2_p)},
        "fisher_exact": fisher_res,
        "monte_carlo_exact": mc_exact_res,
        "effect_sizes": {
            "cramers_v": {"value": cramers_v, "bias_corrected_v": v_corr, "ci95_bootstrap": v_ci},
            "two_by_two": or_res,
            "ci_meaning": CI_MEANING,
        },
    }


def _normalize_task(task: dict[str, Any]) -> dict[str, Any]:
    """Accept common alias keys so declarative analysis_spec.json never crashes on minor naming variants."""
    t = dict(task)
    ttype = t.get("type", "")
    if "target" not in t:
        for k in ("y", "response", "outcome", "value", "column"):
            if k in t and ttype != "correlate":
                t["target"] = t[k]
                break
    if "group" not in t:
        for k in ("group_col", "by", "factor", "condition"):
            if k in t:
                t["group"] = t[k]
                break
    if "predictors" not in t and ttype == "regress":
        for k in ("x", "features", "covariates", "independent"):
            if k in t:
                v = t[k]
                t["predictors"] = [v] if isinstance(v, str) else list(v)
                break
    if "col_a" not in t:
        for k in ("a", "post", "after", "row", "var1"):
            if k in t:
                t["col_a"] = t[k]
                break
    if "col_b" not in t:
        for k in ("b", "pre", "before", "col", "var2"):
            if k in t:
                t["col_b"] = t[k]
                break
    if "id_col" not in t:
        for k in ("subject_col", "pair_id", "subject_id", "id"):
            if k in t:
                t["id_col"] = t[k]
                break
    if "columns" not in t and "cols" in t:
        t["columns"] = t["cols"]
    return t


def execute_task(df: pd.DataFrame, task: dict[str, Any], units: dict[str, str], seed: int) -> dict[str, Any]:
    task = _normalize_task(task)
    kind = task.get("type", "")
    name = task.get("name", kind)
    avail = [str(c) for c in df.columns]

    if kind == "describe":
        cols = task.get("columns") or [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c])]
        gcol = task.get("group")
        missing = [c for c in cols if c not in df.columns]
        res: dict[str, Any] = {"name": name, "type": kind, "status": "ok", "overall": {}}
        if missing:
            res["missing_columns"] = missing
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
        target, gcol = task.get("target"), task.get("group")
        missing = [c for c in (target, gcol) if not c or c not in df.columns]
        if missing:
            return {"name": name, "type": kind, "status": "missing_columns", "missing_columns": missing, "available_columns": avail}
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
        if task.get("id_col") and task.get("group") and task.get("target"):
            req = [task["id_col"], task["group"], task["target"]]
            missing = [c for c in req if c not in df.columns]
            if missing:
                return {"name": name, "type": kind, "status": "missing_columns", "missing_columns": missing, "available_columns": avail}
            aligned = align_paired_long(
                df, task["target"], task["group"], task["id_col"], task.get("level_a"), task.get("level_b")
            )
            if isinstance(aligned, dict):
                aligned.update({"name": name, "type": kind})
                return aligned
            la, sa, lb, sb, align_info = aligned
            out = compare_paired(la, sa, lb, sb, units.get(task["target"]), seed, alignment_info=align_info)
            out["name"] = name
            out["type"] = kind
            out["target"] = task["target"]
            return out
        ca, cb = task.get("col_a"), task.get("col_b")
        missing = [c for c in (ca, cb) if not c or c not in df.columns]
        if missing:
            return {"name": name, "type": kind, "status": "missing_columns", "missing_columns": missing, "available_columns": avail}
        out = compare_paired(ca, df[ca], cb, df[cb], units.get(ca), seed, alignment_info={"alignment_mode": "wide_row_aligned"})
        out["name"] = name
        out["type"] = kind
        out["col_a"] = ca
        out["col_b"] = cb
        return out

    if kind == "correlate":
        pairs = task.get("pairs") or ([(task["x"], task["y"])] if ("x" in task and "y" in task) else [])
        if not pairs:
            return {"name": name, "type": kind, "status": "missing_pairs"}
        results = []
        for x, y in pairs:
            if x not in df.columns or y not in df.columns:
                results.append({"status": "missing_columns", "pair": f"{x} vs {y}", "missing_columns": [c for c in (x, y) if c not in df.columns]})
            else:
                results.append(correlate_pair(x, df[x], y, df[y], seed))
        valid_count = sum(1 for r in results if r.get("status") == "ok")
        if valid_count > 1:
            p_p: list[float | None] = [r["pearson"]["p_value"] if r.get("status") == "ok" else None for r in results]
            s_p: list[float | None] = [r["spearman"]["p_value"] if r.get("status") == "ok" else None for r in results]
            p_holm, p_fdr = holm_adjust(p_p), bh_adjust(p_p)
            s_holm, s_fdr = holm_adjust(s_p), bh_adjust(s_p)
            for idx, r in enumerate(results):
                if r.get("status") == "ok":
                    r["pearson"]["p_holm"] = p_holm[idx]
                    r["pearson"]["p_bh_fdr"] = p_fdr[idx]
                    r["spearman"]["p_holm"] = s_holm[idx]
                    r["spearman"]["p_bh_fdr"] = s_fdr[idx]
        return {"name": name, "type": kind, "status": "ok", "family_size": valid_count, "pairs": results}

    if kind == "regress":
        target = task.get("target")
        preds = task.get("predictors") or []
        if not target or not preds:
            return {"name": name, "type": kind, "status": "missing_columns", "available_columns": avail}
        out = run_ols_regression(df, target, list(preds), seed)
        out["name"] = name
        out["type"] = kind
        return out

    if kind == "contingency":
        ca, cb = task.get("col_a"), task.get("col_b")
        missing = [c for c in (ca, cb) if not c or c not in df.columns]
        if missing:
            return {"name": name, "type": kind, "status": "missing_columns", "missing_columns": missing, "available_columns": avail}
        out = run_contingency(df, ca, cb, seed)
        out["name"] = name
        out["type"] = kind
        return out

    if kind == "one_sample":
        col = task.get("target")
        if not col or col not in df.columns:
            return {"name": name, "type": kind, "status": "missing_columns", "missing_columns": [col], "available_columns": avail}
        mu0 = float(task.get("mu0", 0.0))
        vals = pd.to_numeric(df[col], errors="coerce").dropna().to_numpy(dtype=float)
        n_v = len(vals)
        if n_v < 3:
            return {"name": name, "type": kind, "status": "insufficient_sample_size", "n": n_v}
        norm = assess_normality(vals, seed)
        mean_v = float(np.mean(vals))
        md = mean_v - mu0
        sd = float(np.std(vals, ddof=1))
        se = sd / math.sqrt(n_v)
        warn_list: list[str] = []
        if sd > 0:
            ts, tp = stats.ttest_1samp(vals, popmean=mu0)
            t_crit = float(stats.t.ppf(0.975, df=n_v - 1))
            ci_md = [md - t_crit * se, md + t_crit * se]
            t_res = {"method": "one_sample_t", "statistic_t": float(ts), "df": float(n_v - 1), "p_value": float(tp)}
            j = 1.0 - 3.0 / (4.0 * (n_v - 1) - 1.0)
            g_val: float | None = (md / sd) * j
            se_g = math.sqrt(1.0 / n_v + (g_val ** 2) / (2.0 * n_v))
            g_ci: list[float] | None = [g_val - 1.959964 * se_g, g_val + 1.959964 * se_g]
        else:
            ci_md = [md, md]
            t_res = {"method": "one_sample_t", "status": "zero_variance"}
            g_val, g_ci = None, None
            warn_list.append("Zero variance in sample; one-sample t-test and Hedges' g are undefined.")
        diffs_mu0 = vals - mu0
        if np.any(diffs_mu0 != 0):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                ws, wp = stats.wilcoxon(diffs_mu0, alternative="two-sided")
            w_res = {"method": "wilcoxon_one_sample", "statistic_W": float(ws), "p_value": 1.0 if math.isnan(float(wp)) else float(wp)}
        else:
            w_res = {"method": "wilcoxon_one_sample", "status": "all_equal_to_mu0", "statistic_W": 0.0, "p_value": 1.0}
        if norm.get("normal_plausible") and sd > 0:
            primary_choice = "one_sample_t"
            primary_test = t_res
            rationale = "Sample passes normality check; one-sample t-test selected with Wilcoxon cross-check."
        else:
            primary_choice = "wilcoxon_one_sample"
            primary_test = w_res
            rationale = "Sample non-normal or zero-variance; one-sample Wilcoxon signed-rank selected."
        return {
            "name": name,
            "type": kind,
            "status": "ok",
            "target": col,
            "mu0": mu0,
            "unit": units.get(col) or "unspecified",
            "descriptives": describe_array(pd.Series(vals), unit=units.get(col), seed=seed),
            "assumptions": {"normality": norm},
            "recommended_primary_method": primary_choice,
            "selection_rationale": rationale,
            "primary_result": primary_test,
            "warnings": warn_list,
            "all_tests": {"one_sample_t": t_res, "wilcoxon": w_res},
            "effect_sizes": {
                "mean_diff_vs_mu0": {"value": md, "ci95": ci_md, "unit": units.get(col) or "unspecified"},
                "hedges_g_vs_mu0": {"value": g_val, "ci95_analytic": g_ci, "magnitude_benchmark": magnitude_label_d(g_val)},
                "ci_meaning": CI_MEANING,
            },
        }

    return {"name": name, "type": kind, "status": "unsupported_task_type"}


def _extract_effect_by_name(obj: dict[str, Any], eff_name: str | None) -> float | None:
    if not eff_name or not isinstance(obj, dict):
        return None
    if eff_name == "pearson_r":
        return (obj.get("pearson") or {}).get("r")
    if eff_name == "spearman_rho":
        return (obj.get("spearman") or {}).get("rho")
    if eff_name == "adj_r_squared":
        return (obj.get("model_fit") or {}).get("adj_r_squared")
    es = obj.get("effect_sizes") or {}
    if eff_name == "hedges_g":
        return (es.get("hedges_g_pooled") or {}).get("value")
    if eff_name == "hedges_g_unpooled":
        return (es.get("hedges_g_unpooled") or {}).get("value")
    if eff_name == "cliffs_delta":
        return (es.get("cliffs_delta_and_rank_biserial_r") or {}).get("value")
    if eff_name == "omega_squared":
        return (es.get("omega_squared") or {}).get("value")
    if eff_name == "epsilon_squared_kw":
        return (es.get("epsilon_squared_kw") or {}).get("value")
    if eff_name == "hedges_gz":
        return (es.get("hedges_gz") or {}).get("value")
    if eff_name == "matched_rank_biserial_r":
        return (es.get("matched_rank_biserial_r") or {}).get("value")
    if eff_name == "cramers_v":
        return (es.get("cramers_v") or {}).get("value")
    if eff_name == "hedges_g_vs_mu0":
        v = es.get("hedges_g_vs_mu0")
        return v.get("value") if isinstance(v, dict) else v
    if eff_name == "mean_diff_vs_mu0":
        return (es.get("mean_diff_vs_mu0") or {}).get("value")
    return None


def extract_sensitivity_metrics(result: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract primary-method-matched (label, p_value, effect_name, effect_value, method, source_obj) entries."""
    atype = result.get("type")
    aname = result.get("name", atype)
    if atype == "correlate":
        items = []
        for pr in result.get("pairs", []):
            if pr.get("status") != "ok":
                items.append(
                    {"label": f"{aname}:{pr.get('pair')}", "p": None, "effect_name": None, "effect": None, "method": None, "obj": pr}
                )
                continue
            m = pr.get("recommended_primary_method", "spearman_rho")
            if m == "pearson_r":
                items.append(
                    {"label": f"{aname}:{pr['pair']}", "p": pr["pearson"]["p_value"], "effect_name": "pearson_r", "effect": pr["pearson"]["r"], "method": m, "obj": pr}
                )
            else:
                items.append(
                    {"label": f"{aname}:{pr['pair']}", "p": pr["spearman"]["p_value"], "effect_name": "spearman_rho", "effect": pr["spearman"]["rho"], "method": m, "obj": pr}
                )
        return items

    p_val = None
    if isinstance(result.get("primary_result"), dict) and "p_value" in result["primary_result"]:
        p_val = result["primary_result"]["p_value"]
    elif atype == "regress" and isinstance(result.get("model_fit"), dict):
        p_val = result["model_fit"].get("f_p_value")

    method = result.get("recommended_primary_method") or result.get("se_type_used")
    es = result.get("effect_sizes") or {}
    eff_name: str | None = None
    if method == "mann_whitney_u":
        eff_name = "cliffs_delta"
    elif method == "student_t_test":
        eff_name = "hedges_g" if (es.get("hedges_g_pooled") or {}).get("value") is not None else "cliffs_delta"
    elif method == "welch_t_test":
        eff_name = "hedges_g_unpooled" if (es.get("hedges_g_unpooled") or {}).get("value") is not None else "cliffs_delta"
    elif method == "kruskal_wallis_h":
        eff_name = "epsilon_squared_kw"
    elif method in ("one_way_anova", "welch_anova"):
        eff_name = "omega_squared"
    elif method == "wilcoxon_signed_rank":
        eff_name = "matched_rank_biserial_r"
    elif method == "paired_t_test":
        eff_name = "hedges_gz" if (es.get("hedges_gz") or {}).get("value") is not None else "matched_rank_biserial_r"
    elif method in ("pearson_chi_square", "fisher_exact", "monte_carlo_chi_square_exact"):
        eff_name = "cramers_v"
    elif method in ("one_sample_t", "wilcoxon_one_sample"):
        v = es.get("hedges_g_vs_mu0")
        eff_name = "hedges_g_vs_mu0" if (isinstance(v, dict) and v.get("value") is not None) else "mean_diff_vs_mu0"
    elif atype == "regress":
        eff_name = "adj_r_squared"

    eff_val = _extract_effect_by_name(result, eff_name)
    return [{"label": aname, "p": p_val, "effect_name": eff_name, "effect": eff_val, "method": method, "obj": result}]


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
            vname = s.get("variant_name", "variant")
            status = s.get("status")
            if status == "missing_file":
                lines.append(f"- Variant `{vname}`: missing file (`{s.get('path', '')}`)")
            elif status == "identical_to_primary_skipped":
                lines.append(f"- Variant `{vname}` ({s.get('variant_rows', 'N/A')} rows): identical to primary (skipped)")
            else:
                lines.append(
                    f"- Variant `{vname}` ({s.get('variant_rows', 'N/A')} rows): `{json.dumps(s.get('comparisons', []), ensure_ascii=False)[:500]}`"
                )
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
    out_json = Path(args.out_json)
    out_md = Path(args.out_md)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_md.parent.mkdir(parents=True, exist_ok=True)

    try:
        df = load_table(data_path, table=args.table)
    except Exception as exc:
        err_payload = {"schema_version": "stat-engine-output/v1", "status": "load_error", "data_path": str(data_path), "error": str(exc)}
        out_json.write_text(json.dumps(err_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[run_stats] ERROR loading {data_path}: {exc}")
        return 1

    units: dict[str, str] = {}
    tasks: list[dict[str, Any]] = []
    sens_specs: list[tuple[str, Path]] = []

    if args.spec:
        spec_obj = json.loads(Path(args.spec).read_text(encoding="utf-8-sig"))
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

    # Sensitivity comparisons across variants (skip redundant recomputation if variant file is byte-identical to primary)
    primary_sha = hashlib.sha256(data_path.read_bytes()).hexdigest() if data_path.is_file() else None
    sensitivity_outputs = []
    for vname, vpath in sens_specs:
        if not vpath.exists():
            sensitivity_outputs.append(
                {
                    "variant_name": vname,
                    "status": "missing_file",
                    "path": str(vpath),
                    "variant_rows": None,
                    "comparisons": [],
                }
            )
            continue
        if primary_sha is not None and vpath.is_file() and hashlib.sha256(vpath.read_bytes()).hexdigest() == primary_sha:
            sensitivity_outputs.append(
                {
                    "variant_name": vname,
                    "variant_path": str(vpath),
                    "status": "identical_to_primary_skipped",
                    "variant_rows": int(len(df)),
                    "comparisons": [],
                    "note": "Variant dataset is byte-identical to primary dataset (no rows removed/changed).",
                }
            )
            continue
        vdf = load_table(vpath)
        v_results = [execute_task(vdf, t, units, args.seed) for t in tasks if t.get("type") != "describe"]
        base_inf = [r for r in results if r.get("type") != "describe"]
        comps = []
        for br, vr in zip(base_inf, v_results):
            comparison_reason = None
            if br.get("type") == "compare_groups":
                if set(br.get("descriptives", {})) != set(vr.get("descriptives", {})):
                    comparison_reason = "group_levels_changed"
            elif br.get("type") == "paired_compare":
                ba = br.get("id_alignment") or {}
                va = vr.get("id_alignment") or {}
                if (ba.get("level_a"), ba.get("level_b")) != (va.get("level_a"), va.get("level_b")):
                    comparison_reason = "paired_levels_changed"
            b_items = extract_sensitivity_metrics(br)
            v_items = extract_sensitivity_metrics(vr)
            for bi, vi in zip(b_items, v_items):
                bp, vp = bi["p"], vi["p"]
                be = bi["effect"]
                # Compare apples-to-apples using primary's matched estimator on the variant dataset
                eff_name = bi["effect_name"]
                ve_matched = _extract_effect_by_name(vi.get("obj") or {}, eff_name)
                if comparison_reason:
                    ve_matched = None
                sig_same = None if (comparison_reason or bp is None or vp is None) else bool((bp < 0.05) == (vp < 0.05))
                dir_same = None
                rel_chg = None
                if be is not None and ve_matched is not None:
                    dir_same = bool((be == 0 and ve_matched == 0) or (be * ve_matched > 0))
                    if abs(be) > 1e-9:
                        rel_chg = round(100.0 * (ve_matched - be) / abs(be), 2)
                comps.append(
                    {
                        "analysis": bi["label"],
                        "comparison_status": (
                            "not_comparable" if comparison_reason
                            else ("unavailable" if bp is None or vp is None else "comparable")
                        ),
                        "comparison_reason": comparison_reason,
                        "primary_p": bp,
                        "variant_p": vp,
                        "significance_consistent_at_0_05": sig_same,
                        "effect_name": eff_name,
                        "primary_effect": be,
                        "variant_effect": ve_matched,
                        "variant_recommended_effect_name": vi["effect_name"],
                        "variant_recommended_effect": vi["effect"],
                        "direction_consistent": dir_same,
                        "relative_effect_change_pct": rel_chg,
                        "primary_method": bi["method"],
                        "variant_method": vi["method"],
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

    safe_payload = json_safe(payload)
    out_json.write_text(json.dumps(safe_payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    out_md.write_text(render_markdown_summary(safe_payload), encoding="utf-8")

    print(f"[run_stats] completed {len(results)} analysis block(s) + {len(sensitivity_outputs)} sensitivity variant(s)")
    print(f"[run_stats] wrote {out_json} and {out_md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
