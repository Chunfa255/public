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
import datetime
import decimal
import hashlib
import json
import math
import re
import sqlite3
import sys
import time
import warnings as py_warnings
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

sys.dont_write_bytecode = True

import numpy as np
import pandas as pd

try:
    from scipy import stats  # type: ignore
except ImportError:
    stats = None  # type: ignore

QC_COL_SUFFIXES = ("__censored_raw", "__unit", "__outlier_flag", "__raw_orig_unit", "__imputed_flag")
QC_EXACT_NAMES = {"__duplicate_flag"}
SQL_WRITE_KEYWORDS_RE = re.compile(
    r"\b(?:INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|ATTACH|DETACH|VACUUM|REINDEX|PRAGMA)\b",
    re.I,
)


def _require_scipy() -> None:
    if stats is None:
        raise RuntimeError("scipy is required for statistical inference tests but is not installed in this environment.")


def deduplicate_columns(df: pd.DataFrame) -> pd.DataFrame:
    if not df.columns.duplicated().any():
        return df
    seen: Dict[str, int] = {}
    new_cols: List[str] = []
    for c in df.columns:
        name = str(c)
        cnt = seen.get(name, 0) + 1
        seen[name] = cnt
        if cnt == 1:
            new_cols.append(name)
        else:
            new_name = f"{name}__dup{cnt}"
            while new_name in seen:
                cnt += 1
                new_name = f"{name}__dup{cnt}"
            seen[new_name] = 1
            new_cols.append(new_name)
    df = df.copy()
    df.columns = new_cols
    return df


def detect_numeric_columns(df: pd.DataFrame) -> List[str]:
    """Detect numeric or numeric-coercible data columns (handling keep_default_na=False raw CSVs and skipping QC cols)."""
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


def sanitize_json(obj: Any) -> Any:
    """Recursively convert numpy/pandas/NaN/Inf/bytes into strict RFC 8259 JSON values."""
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
    if isinstance(obj, (bytes, bytearray, memoryview)):
        return f"<BLOB:{len(obj)} bytes>"
    return obj


def load_tabular_file(data_path: Path) -> pd.DataFrame:
    """Load CSV/TSV preserving literal categorical tokens ('None', 'NA', 'ND') via keep_default_na=False."""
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
        return pd.read_csv(
            data_path,
            sep=sep,
            encoding=used_enc,
            keep_default_na=False,
            na_values=[""],
        )
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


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
    _require_scipy()
    n = len(arr)
    if n < 3:
        return {"test": "none", "n": n, "normal": None, "reason": "n < 3 insufficient for normality test"}
    sd = float(np.std(arr, ddof=1))
    if sd == 0.0:
        return {"test": "none", "n": n, "normal": False, "reason": "zero variance"}
    skew_v = _round_opt(stats.skew(arr, bias=False)) if n >= 3 else None
    kurt_v = _round_opt(stats.kurtosis(arr, bias=False)) if n >= 4 else None
    if n <= 5000:
        stat, p = stats.shapiro(arr)
        rec: Dict[str, Any] = {
            "test": "shapiro_wilk",
            "n": n,
            "statistic": _round_opt(stat),
            "p_value": _round_opt(p),
            "normal": bool(p >= 0.05),
            "skewness": skew_v,
            "excess_kurtosis": kurt_v,
        }
        if n > 300:
            rec["large_n_caveat"] = "Shapiro-Wilk is sensitive to minor deviations at n > 300; inspect skewness/kurtosis and sensitivity test."
        return rec
    stat, p = stats.normaltest(arr)
    return {
        "test": "dagostino_pearson",
        "n": n,
        "statistic": _round_opt(stat),
        "p_value": _round_opt(p),
        "normal": bool(p >= 0.05),
        "skewness": skew_v,
        "excess_kurtosis": kurt_v,
    }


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
    df: pd.DataFrame,
    columns: List[str],
    units: Dict[str, str],
    facts: Dict[str, Any],
    group_col: Optional[str] = None,
    seed: int = 42,
) -> Dict[str, Any]:
    _require_scipy()
    if group_col is not None:
        if group_col not in df.columns:
            return {"status": "missing_column", "group_col": group_col}
        grouped_out: Dict[str, Any] = {"group_col": group_col, "overall": {}, "by_group": {}}
        grouped_out["overall"] = describe_columns(df, columns, units, facts, group_col=None, seed=seed)
        sub_g = df.dropna(subset=[group_col])
        for gval, gdf in sub_g.groupby(group_col, sort=True):
            gname = str(gval)
            g_facts: Dict[str, Any] = {}
            grouped_out["by_group"][gname] = describe_columns(gdf, columns, units, g_facts, group_col=None, seed=seed)
        return grouped_out

    out: Dict[str, Any] = {}
    for col in columns:
        if col not in df.columns:
            out[col] = {"status": "missing_column"}
            continue
        s = pd.to_numeric(df[col], errors="coerce")
        valid = s.dropna().to_numpy(dtype=float)
        valid = valid[np.isfinite(valid)]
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
        elif n_valid > 1:
            ci_mean = [_round_opt(mean_v), _round_opt(mean_v)]
        else:
            ci_mean = [None, None]
        ci_med = list(bootstrap_ci(valid, np.median, seed=seed))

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
    df: pd.DataFrame, target: str, group_col: str, units: Dict[str, str], facts: Dict[str, Any], seed: int = 42
) -> Dict[str, Any]:
    _require_scipy()
    key_prefix = f"group.{target}_by_{group_col}"
    if target == group_col:
        return {"status": "invalid_arguments", "error": "target and group_col must be distinct columns."}
    if target not in df.columns or group_col not in df.columns:
        return {"status": "missing_column", "target": target, "group_col": group_col}

    sub = df[[group_col, target]].copy()
    sub[target] = pd.to_numeric(sub[target], errors="coerce")
    sub = sub.dropna(subset=[group_col, target])
    sub = sub[np.isfinite(sub[target].to_numpy(dtype=float))]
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

    # Levene (Brown-Forsythe median-centered) homogeneity test (requires at least one group n>=3 for non-zero median deviations)
    can_levene = (
        min_n >= 2
        and any(len(a) >= 3 for a in arrays)
        and not all(float(np.std(a, ddof=1)) == 0.0 for a in arrays)
    )
    if can_levene:
        with py_warnings.catch_warnings():
            py_warnings.simplefilter("ignore", RuntimeWarning)
            lev_stat, lev_p = stats.levene(*arrays, center="median")
        lev_stat_c, lev_p_c = _clean_float(lev_stat), _clean_float(lev_p)
        if lev_stat_c is not None and lev_p_c is not None:
            levene_res = {
                "test": "levene_brown_forsythe",
                "statistic": _round_opt(lev_stat_c),
                "p_value": _round_opt(lev_p_c),
                "equal_variance": bool(lev_p_c >= 0.05),
            }
        else:
            levene_res = {"test": "levene_brown_forsythe", "equal_variance": None, "reason": "degenerate_median_deviations"}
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
            med_ci = list(bootstrap_diff_ci(a, b, np.median, seed=seed))
            mwu_res = {
                "method": "mann_whitney_u",
                "statistic": _round_opt(u_stat),
                "p_value": _round_opt(u_p),
                "median_diff": _round_opt(med_diff),
                "ci95_median_diff_boot": med_ci,
            }
        except Exception as exc:
            mwu_res = {"method": "mann_whitney_u", "error": str(exc)}

        if all_normal and not any_zero_var and welch_res and welch_res.get("p_value") is not None:
            primary = welch_res
            routing_reason = (
                "Both groups pass normality check (p>=0.05); Welch's t-test selected as primary "
                f"(Levene equal_variance={equal_var}; robust against mild variance differences)."
            )
        elif mwu_res.get("p_value") is not None:
            primary = mwu_res
            routing_reason = (
                "Normality rejected or small/zero-variance sample detected; "
                "non-parametric Mann-Whitney U selected as primary with Welch's t reported as sensitivity."
            )
        elif welch_res.get("p_value") is not None:
            primary = welch_res
            routing_reason = "Mann-Whitney U unavailable; Welch's t-test reported."
        else:
            primary = {"method": "none", "status": "degenerate_no_valid_test", "p_value": None}
            routing_reason = "Both parametric and non-parametric tests are degenerate (e.g., all values identical or n < 2)."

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
    if all_normal and equal_var and anova_res and anova_res.get("p_value") is not None:
        primary = anova_res
        use_param_posthoc = True
        routing_reason = "All groups pass normality and Levene equal-variance checks; one-way ANOVA selected as primary."
    elif all_normal and not equal_var and welch_anova_res and welch_anova_res.get("p_value") is not None:
        primary = welch_anova_res
        use_param_posthoc = True
        routing_reason = "Normality met but variances unequal (Levene p<0.05); heteroscedastic Alexander-Govern ANOVA selected as primary."
    elif kw_res.get("p_value") is not None:
        primary = kw_res
        use_param_posthoc = False
        routing_reason = "Normality rejected or degenerate group variance; non-parametric Kruskal-Wallis H test selected as primary."
    elif anova_res.get("p_value") is not None:
        primary = anova_res
        use_param_posthoc = True
        routing_reason = "Kruskal-Wallis unavailable; one-way ANOVA reported."
    else:
        primary = {
            "method": "none",
            "status": "degenerate_all_identical",
            "p_value": None,
            "reason": kw_res.get("error") or "All observations are identical or variance is degenerate across groups.",
        }
        use_param_posthoc = False
        routing_reason = "All observations are identical or variance is degenerate; omnibus inferential test skipped."
        limitations.append("Omnibus test degenerate (all observations identical across groups); no inferential p-value computed.")

    # Pairwise post-hoc with Holm-Bonferroni & BH-FDR corrections (adjust only across valid tested pairs)
    pairwise: List[Dict[str, Any]] = []
    valid_pair_indices: List[int] = []
    raw_pvals: List[float] = []
    for i in range(k):
        for j in range(i + 1, k):
            g1, g2 = gnames[i], gnames[j]
            a, b = grouped[g1], grouped[g2]
            pv_clean: Optional[float] = None
            st_val: Optional[float] = None
            pmethod = "welch_t" if (use_param_posthoc and len(a) >= 2 and len(b) >= 2) else "mann_whitney_u"
            pair_err: Optional[str] = None
            try:
                if pmethod == "welch_t" and not (np.std(a, ddof=1) == 0 and np.std(b, ddof=1) == 0):
                    st, pv = stats.ttest_ind(a, b, equal_var=False)
                else:
                    pmethod = "mann_whitney_u"
                    st, pv = stats.mannwhitneyu(a, b, alternative="two-sided")
                st_val = _clean_float(st)
                pv_clean = _clean_float(pv)
            except Exception as exc:
                pair_err = str(exc)

            hg_pw = hedges_g(a, b)
            rec_pw: Dict[str, Any] = {
                "pair": f"{g1} vs {g2}",
                "method": pmethod,
                "statistic": _round_opt(st_val),
                "p_raw": _round_opt(pv_clean),
                "mean_diff": _round_opt(float(np.mean(a) - np.mean(b))),
                "median_diff": _round_opt(float(np.median(a) - np.median(b))),
                "hedges_g": hg_pw.get("hedges_g"),
                "hedges_g_ci95": hg_pw.get("ci95"),
                "cliffs_delta": cliffs_delta(a, b),
            }
            if pair_err:
                rec_pw["error"] = pair_err
            if pv_clean is not None:
                valid_pair_indices.append(len(pairwise))
                raw_pvals.append(pv_clean)
            pairwise.append(rec_pw)

    holm_p = holm_bonferroni(raw_pvals)
    fdr_p = bh_fdr(raw_pvals)
    for idx_pw, hp, fp in zip(valid_pair_indices, holm_p, fdr_p):
        pairwise[idx_pw]["p_holm"] = _round_opt(hp)
        pairwise[idx_pw]["p_bh_fdr"] = _round_opt(fp)
        pairwise[idx_pw]["family_size_m"] = len(raw_pvals)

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
    if kw_res.get("epsilon_squared") is not None:
        facts[f"{key_prefix}.epsilon_squared"] = {"value": kw_res.get("epsilon_squared"), "unit": "proportion"}
    return result


def analyze_correlations(
    df: pd.DataFrame, columns: List[str], facts: Dict[str, Any]
) -> Dict[str, Any]:
    _require_scipy()
    valid_cols = list(dict.fromkeys(c for c in columns if c in df.columns))
    if len(valid_cols) < 2:
        return {"status": "insufficient_columns", "columns": valid_cols}
    num_df = df[valid_cols].apply(pd.to_numeric, errors="coerce")

    pairs: List[Dict[str, Any]] = []
    valid_pearson_idx: List[int] = []
    p_pearson: List[float] = []
    valid_spearman_idx: List[int] = []
    p_spearman: List[float] = []
    for i in range(len(valid_cols)):
        for j in range(i + 1, len(valid_cols)):
            c1, c2 = valid_cols[i], valid_cols[j]
            sub = num_df[[c1, c2]].dropna()
            sub = sub[np.isfinite(sub[c1].to_numpy(dtype=float)) & np.isfinite(sub[c2].to_numpy(dtype=float))]
            n = len(sub)
            if n < 3 or float(sub[c1].std(ddof=1)) == 0.0 or float(sub[c2].std(ddof=1)) == 0.0:
                pairs.append({"x": c1, "y": c2, "n": n, "status": "insufficient_n_or_zero_variance"})
                continue
            r, rp = stats.pearsonr(sub[c1], sub[c2])
            rho, sp = stats.spearmanr(sub[c1], sub[c2])
            r_clean, rp_clean = _clean_float(r), _clean_float(rp)
            rho_clean, sp_clean = _clean_float(rho), _clean_float(sp)
            # Fisher-z 95% CI for Pearson r (requires n > 3)
            if r_clean is not None and n > 3 and abs(r_clean) < 0.999999:
                z = np.arctanh(r_clean)
                se_z = 1.0 / math.sqrt(n - 3)
                r_ci = [_round_opt(np.tanh(z - 1.959964 * se_z)), _round_opt(np.tanh(z + 1.959964 * se_z))]
            elif r_clean is not None and n > 3:
                r_ci = [_round_opt(r_clean), _round_opt(r_clean)]
            else:
                r_ci = [None, None]
            pair_idx = len(pairs)
            pairs.append(
                {
                    "x": c1,
                    "y": c2,
                    "n": n,
                    "pearson_r": _round_opt(r_clean),
                    "pearson_ci95": r_ci,
                    "pearson_p": _round_opt(rp_clean),
                    "spearman_rho": _round_opt(rho_clean),
                    "spearman_p": _round_opt(sp_clean),
                }
            )
            if rp_clean is not None:
                valid_pearson_idx.append(pair_idx)
                p_pearson.append(rp_clean)
            if sp_clean is not None:
                valid_spearman_idx.append(pair_idx)
                p_spearman.append(sp_clean)
            facts[f"corr.{c1}_vs_{c2}.pearson_r"] = {"value": _round_opt(r_clean), "unit": "r"}
            facts[f"corr.{c1}_vs_{c2}.spearman_rho"] = {"value": _round_opt(rho_clean), "unit": "rho"}

    for idx_p, hp, fp in zip(valid_pearson_idx, holm_bonferroni(p_pearson), bh_fdr(p_pearson)):
        pairs[idx_p]["pearson_p_holm"] = _round_opt(hp)
        pairs[idx_p]["pearson_p_bh_fdr"] = _round_opt(fp)
        pairs[idx_p]["family_size_m"] = len(p_pearson)
    for idx_s, hs, fs in zip(valid_spearman_idx, holm_bonferroni(p_spearman), bh_fdr(p_spearman)):
        pairs[idx_s]["spearman_p_holm"] = _round_opt(hs)
        pairs[idx_s]["spearman_p_bh_fdr"] = _round_opt(fs)

    return {
        "status": "ok",
        "n_pairs": len(pairs),
        "n_tested_pairs": len(p_pearson),
        "pairs": pairs,
    }


def analyze_ols_regression(
    df: pd.DataFrame, target: str, features: List[str], facts: Dict[str, Any]
) -> Dict[str, Any]:
    _require_scipy()
    dedup_features = list(dict.fromkeys(f for f in features if f != target))
    limitations: List[str] = []
    if len(dedup_features) != len(features):
        limitations.append("Removed duplicate or target-identical column(s) from feature list.")
    if not dedup_features:
        return {"status": "invalid_features", "target": target, "limitations": ["No valid predictor columns provided."]}

    missing = [c for c in [target] + dedup_features if c not in df.columns]
    if missing:
        return {"status": "missing_columns", "missing": missing}
    sub = df[[target] + dedup_features].apply(pd.to_numeric, errors="coerce").dropna().reset_index(drop=True)
    finite_mask = np.all(np.isfinite(sub.to_numpy(dtype=float)), axis=1)
    sub = sub.loc[finite_mask].reset_index(drop=True)
    n = len(sub)
    p = len(dedup_features)
    if n <= p + 2:
        return {"status": "insufficient_rows", "n": n, "p": p, "limitations": ["Need n > p + 2 for OLS diagnostics."]}

    y = sub[target].to_numpy(dtype=float)
    X_raw = sub[dedup_features].to_numpy(dtype=float)
    const_features = [feat for idx, feat in enumerate(dedup_features) if float(np.std(X_raw[:, idx], ddof=1)) == 0.0]
    if const_features:
        limitations.append(f"Constant (zero-variance) predictor(s) detected: {const_features}; rank-deficient design matrix.")

    X = np.column_stack([np.ones(n), X_raw])
    intercept_label = "__intercept__" if "intercept" in dedup_features else "intercept"
    names = [intercept_label] + dedup_features

    beta, _, rank, _ = np.linalg.lstsq(X, y, rcond=None)
    yhat = X @ beta
    resid = y - yhat
    rss = float(np.sum(resid ** 2))
    tss = float(np.sum((y - np.mean(y)) ** 2))
    if tss == 0.0:
        limitations.append("Target variable has zero variance; R^2 and F-test are undefined.")
    r2 = 1.0 - rss / tss if tss > 0 else None
    rank_int = int(rank)
    is_rank_deficient = rank_int < X.shape[1]
    eff_df_model = max(rank_int - 1, 0)
    df_resid = n - rank_int
    adj_r2 = 1.0 - (1.0 - r2) * (n - 1) / df_resid if (r2 is not None and df_resid > 0) else None
    rmse = math.sqrt(rss / n)
    mae = float(np.mean(np.abs(resid)))

    # Condition number on column-standardized X_raw (excluding intercept); None if rank-deficient/constant
    cond_number: Optional[float] = None
    if not is_rank_deficient and not const_features and p >= 1:
        col_means = np.mean(X_raw, axis=0)
        col_stds = np.std(X_raw, axis=0, ddof=1)
        if np.all(col_stds > 0):
            X_std = (X_raw - col_means) / col_stds
            s_std = np.linalg.svd(X_std, compute_uv=False)
            tol_std = max(X_std.shape) * np.finfo(float).eps * (s_std[0] if len(s_std) else 1.0)
            if len(s_std) > 0 and s_std[-1] > tol_std:
                cond_number = _round_opt(float(s_std[0] / s_std[-1]), 2)

    # Parameter SEs, t, p, 95% CI (SVD-based pseudoinverse avoids squaring condition number)
    s2 = rss / df_resid if df_resid > 0 else 0.0
    u_svd, s_svd, vt_svd = np.linalg.svd(X, full_matrices=False)
    tol = max(X.shape) * np.finfo(float).eps * (s_svd[0] if len(s_svd) else 1.0)
    s_inv = np.where(s_svd > tol, 1.0 / s_svd, 0.0)
    xtx_inv_diag = np.sum((vt_svd.T * s_inv) ** 2, axis=1)
    se = np.sqrt(np.maximum(0.0, xtx_inv_diag * s2))
    t_crit = float(stats.t.ppf(0.975, df=max(df_resid, 1)))

    coefs = []
    for nm, b, se_i in zip(names, beta, se):
        is_const_term = nm in const_features
        t_val = float(b / se_i) if (se_i > 0 and not is_const_term and not is_rank_deficient) else None
        p_val = float(2.0 * stats.t.sf(abs(t_val), df=df_resid)) if (t_val is not None and df_resid > 0) else None
        ci = (
            [_round_opt(b - t_crit * se_i), _round_opt(b + t_crit * se_i)]
            if (not is_const_term and not is_rank_deficient)
            else [None, None]
        )
        coef_rec: Dict[str, Any] = {
            "term": nm,
            "estimate": _round_opt(b),
            "se": _round_opt(se_i) if not is_rank_deficient else None,
            "t_value": _round_opt(t_val),
            "p_value": _round_opt(p_val),
            "ci95": ci,
        }
        if is_const_term:
            coef_rec["note"] = "zero_variance_predictor"
        elif is_rank_deficient:
            coef_rec["note"] = "unidentifiable_under_exact_collinearity"
        coefs.append(coef_rec)

    # Overall F-test
    msr = (tss - rss) / eff_df_model if eff_df_model > 0 else 0.0
    f_stat = msr / s2 if (s2 > 0 and eff_df_model > 0) else None
    f_p = float(stats.f.sf(f_stat, eff_df_model, df_resid)) if (f_stat is not None and df_resid > 0) else None

    # Leverage & Cook's distance (influential observation diagnostic)
    cooks_diag: Dict[str, Any] = {}
    if s2 > 0 and rank_int > 0:
        u_eff = u_svd[:, s_svd > tol]
        h_diag = np.sum(u_eff ** 2, axis=1)
        denom = np.maximum(1.0 - h_diag, 1e-12)
        cooks_d = (resid ** 2) / (rank_int * s2) * (h_diag / (denom ** 2))
        thresh = 4.0 / n
        n_infl = int(np.sum(cooks_d > thresh))
        cooks_diag = {
            "max_cooks_d": _round_opt(float(np.max(cooks_d))),
            "threshold_4_over_n": _round_opt(thresh),
            "n_influential": n_infl,
            "max_leverage": _round_opt(float(np.max(h_diag))),
        }
        if n_infl > 0:
            limitations.append(f"Detected {n_infl} influential observation(s) with Cook's D > 4/n ({thresh:.4f}); check sensitivity.")

    # Breusch-Pagan heteroscedasticity check (regress resid^2 on X)
    bp_res: Dict[str, Any] = {}
    if rss > 0 and eff_df_model > 0:
        r2_sq_y = resid ** 2
        b_bp, _, _, _ = np.linalg.lstsq(X, r2_sq_y, rcond=None)
        yhat_bp = X @ b_bp
        tss_bp = float(np.sum((r2_sq_y - np.mean(r2_sq_y)) ** 2))
        rss_bp = float(np.sum((r2_sq_y - yhat_bp) ** 2))
        r2_bp = max(0.0, min(1.0, 1.0 - rss_bp / tss_bp)) if tss_bp > 0 else 0.0
        lm_stat = n * r2_bp
        bp_p = float(stats.chi2.sf(lm_stat, df=eff_df_model))
        bp_res = {"lm_statistic": _round_opt(lm_stat), "df": eff_df_model, "p_value": _round_opt(bp_p), "homoscedastic": bool(bp_p >= 0.05)}

    # VIF multicollinearity check
    vifs: Dict[str, Optional[float]] = {}
    if p >= 2:
        for i, feat in enumerate(dedup_features):
            yi = X_raw[:, i]
            Xi = np.column_stack([np.ones(n), np.delete(X_raw, i, axis=1)])
            bi, _, _, _ = np.linalg.lstsq(Xi, yi, rcond=None)
            tss_i = float(np.sum((yi - np.mean(yi)) ** 2))
            rss_i = float(np.sum((yi - Xi @ bi) ** 2))
            r2_i = max(0.0, min(1.0, 1.0 - rss_i / tss_i)) if tss_i > 0 else 1.0
            vifs[feat] = _round_opt(1.0 / (1.0 - r2_i)) if r2_i < 0.999999 else None

    if is_rank_deficient:
        limitations.append("Design matrix is rank-deficient (exact collinearity or constant predictor); coefficient SE/t/p suppressed.")
    if bp_res and bp_res.get("homoscedastic") is False:
        limitations.append("Breusch-Pagan test indicates heteroscedasticity (p<0.05); OLS standard errors may be biased.")
    high_vifs = [f for f, v in vifs.items() if v is None or v >= 10.0]
    if high_vifs:
        limitations.append(f"High multicollinearity (VIF >= 10 or infinite) in predictor(s): {high_vifs}.")

    facts[f"regress.{target}.r2"] = {"value": _round_opt(r2), "unit": "proportion"}
    facts[f"regress.{target}.adj_r2"] = {"value": _round_opt(adj_r2), "unit": "proportion"}
    facts[f"regress.{target}.rmse"] = {"value": _round_opt(rmse), "unit": ""}
    facts[f"regress.{target}.n"] = {"value": n, "unit": "count"}

    return {
        "status": "ok",
        "target": target,
        "features": dedup_features,
        "n": n,
        "rank": rank_int,
        "df_model": eff_df_model,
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
            "cooks_distance": cooks_diag,
            "condition_number": cond_number,
        },
        "limitations": limitations,
    }


def analyze_paired_comparison(
    df: pd.DataFrame,
    task: Dict[str, Any],
    units: Dict[str, str],
    facts: Dict[str, Any],
    seed: int = 42,
) -> Dict[str, Any]:
    """Paired two-condition comparison supporting wide (col_a, col_b) or long (target, group, id_col, level_a, level_b)."""
    _require_scipy()
    col_a = task.get("col_a")
    col_b = task.get("col_b")
    unit = ""
    if col_a is not None and col_b is not None:
        if col_a == col_b:
            return {"status": "invalid_arguments", "error": "col_a and col_b must be distinct columns."}
        if col_a not in df.columns or col_b not in df.columns:
            return {"status": "missing_column", "col_a": col_a, "col_b": col_b}
        sub = df[[col_a, col_b]].apply(pd.to_numeric, errors="coerce").dropna()
        a = sub[col_a].to_numpy(dtype=float)
        b = sub[col_b].to_numpy(dtype=float)
        label_a, label_b = str(col_a), str(col_b)
        unit = units.get(col_a, "") or units.get(col_b, "")
        key_prefix = f"paired.{col_a}_minus_{col_b}"
    else:
        target = task.get("target")
        group_col = task.get("group")
        id_col = task.get("id_col")
        level_a = task.get("level_a")
        level_b = task.get("level_b")
        missing = [c for c in (target, group_col, id_col) if not c or c not in df.columns]
        if missing:
            return {"status": "missing_column", "missing": missing}
        if len({target, group_col, id_col}) < 3:
            return {"status": "invalid_arguments", "error": "target, group, and id_col must be distinct columns."}
        sub = df[[id_col, group_col, target]].copy()
        sub[target] = pd.to_numeric(sub[target], errors="coerce")
        sub = sub.dropna(subset=[id_col, group_col, target])
        # Guard falsy levels such as 0 / 0.0 / False using explicit `is not None`
        if level_a is None or level_b is None:
            uniq = sorted(sub[group_col].astype(str).unique().tolist())
            if len(uniq) != 2:
                return {"status": "ambiguous_levels", "levels_found": uniq, "limitations": ["Specify level_a and level_b explicitly."]}
            level_a, level_b = uniq[0], uniq[1]
        str_a, str_b = str(level_a), str(level_b)
        if str_a == str_b:
            return {"status": "invalid_arguments", "error": "level_a and level_b must be distinct values."}
        sub["_grp_str"] = sub[group_col].astype(str)
        # Handle float-formatted integer strings like '0.0' vs '0'
        if str_a not in set(sub["_grp_str"]) or str_b not in set(sub["_grp_str"]):
            try:
                fa, fb = float(level_a), float(level_b)
                num_g = pd.to_numeric(sub[group_col], errors="coerce")
                sub = sub.loc[(num_g == fa) | (num_g == fb)].copy()
                sub["_grp_str"] = np.where(pd.to_numeric(sub[group_col], errors="coerce") == fa, str_a, str_b)
            except Exception:
                pass
        piv = sub[sub["_grp_str"].isin([str_a, str_b])].pivot_table(
            index=id_col, columns="_grp_str", values=target, aggfunc="mean"
        )
        if str_a not in piv.columns or str_b not in piv.columns:
            return {"status": "missing_paired_levels", "level_a": str_a, "level_b": str_b}
        piv = piv[[str_a, str_b]].dropna()
        a = piv[str_a].to_numpy(dtype=float)
        b = piv[str_b].to_numpy(dtype=float)
        label_a, label_b = str_a, str_b
        unit = units.get(str(target), "")
        key_prefix = f"paired.{target}.{str_a}_minus_{str_b}"

    finite = np.isfinite(a) & np.isfinite(b)
    a, b = a[finite], b[finite]
    n_pairs = int(len(a))
    if n_pairs < 2:
        return {"status": "insufficient_pairs", "n_pairs": n_pairs, "limitations": ["Need at least 2 complete pairs."]}

    diffs = a - b
    mean_d = float(np.mean(diffs))
    sd_d = float(np.std(diffs, ddof=1))
    med_d = float(np.median(diffs))
    norm_d = normality_test(diffs)
    limitations: List[str] = []
    if n_pairs < 3:
        limitations.append(f"Very small paired sample size (n_pairs={n_pairs}); inferential power is limited.")
    if sd_d == 0.0:
        limitations.append("All paired differences are identical (zero variance of differences).")

    # Paired t-test
    t_res: Dict[str, Any] = {}
    if sd_d > 0.0:
        t_stat, t_p = stats.ttest_rel(a, b)
        se_d = sd_d / math.sqrt(n_pairs)
        t_crit = float(stats.t.ppf(0.975, df=n_pairs - 1))
        t_res = {
            "method": "paired_t_test",
            "statistic": _round_opt(t_stat),
            "df": n_pairs - 1,
            "p_value": _round_opt(t_p),
            "mean_diff": _round_opt(mean_d),
            "ci95_mean_diff": [_round_opt(mean_d - t_crit * se_d), _round_opt(mean_d + t_crit * se_d)],
        }

    # Wilcoxon signed-rank test (guard all-zero differences)
    w_res: Dict[str, Any] = {}
    nonzero_diffs = diffs[diffs != 0.0]
    if len(nonzero_diffs) >= 1:
        try:
            w_stat, w_p = stats.wilcoxon(a, b, zero_method="wilcox", alternative="two-sided")
            med_ci = list(bootstrap_ci(diffs, np.median, seed=seed))
            # Rank-biserial correlation r = 1 - 2*W / (n_nz*(n_nz+1)/2) signed by median/mean diff
            n_nz = len(nonzero_diffs)
            total_rank_sum = n_nz * (n_nz + 1) / 2.0
            ranks = stats.rankdata(np.abs(nonzero_diffs))
            r_plus = float(np.sum(ranks[nonzero_diffs > 0]))
            r_minus = float(np.sum(ranks[nonzero_diffs < 0]))
            rb_r = (r_plus - r_minus) / total_rank_sum if total_rank_sum > 0 else 0.0
            w_res = {
                "method": "wilcoxon_signed_rank",
                "statistic": _round_opt(w_stat),
                "n_nonzero_diffs": int(n_nz),
                "p_value": _round_opt(w_p),
                "median_diff": _round_opt(med_d),
                "ci95_median_diff_boot": med_ci,
                "rank_biserial_r": _round_opt(rb_r),
            }
        except Exception as exc:
            w_res = {"method": "wilcoxon_signed_rank", "error": str(exc)}
    else:
        w_res = {"method": "wilcoxon_signed_rank", "status": "all_zero_differences", "p_value": None}

    dz = mean_d / sd_d if sd_d > 0 else None
    if norm_d.get("normal") is True and t_res.get("p_value") is not None:
        primary = t_res
        routing_reason = "Paired differences pass normality check (p>=0.05); paired t-test selected as primary."
    elif w_res.get("p_value") is not None:
        primary = w_res
        routing_reason = "Paired differences fail normality or small sample; Wilcoxon signed-rank selected as primary."
    elif t_res.get("p_value") is not None:
        primary = t_res
        routing_reason = "Wilcoxon unavailable; paired t-test reported."
    else:
        primary = {"method": "none", "status": "degenerate_zero_variance_diffs", "p_value": None}
        routing_reason = "All paired differences are identical; inferential test skipped."

    facts[f"{key_prefix}.n_pairs"] = {"value": n_pairs, "unit": "count"}
    facts[f"{key_prefix}.mean_diff"] = {"value": _round_opt(mean_d), "unit": unit}
    facts[f"{key_prefix}.p_value"] = {"value": primary.get("p_value"), "unit": "p"}
    if dz is not None:
        facts[f"{key_prefix}.cohens_dz"] = {"value": _round_opt(dz), "unit": "SD"}

    return {
        "status": "ok",
        "comparison_direction": f"{label_a} - {label_b}",
        "unit": unit,
        "n_pairs": n_pairs,
        "mean_diff": _round_opt(mean_d),
        "sd_diff": _round_opt(sd_d),
        "median_diff": _round_opt(med_d),
        "assumptions": {"diff_normality": norm_d},
        "routing_reason": routing_reason,
        "primary_test": primary,
        "sensitivity_tests": {"paired_t_test": t_res, "wilcoxon_signed_rank": w_res},
        "effect_sizes": {
            "cohens_dz": _round_opt(dz),
            "rank_biserial_r": w_res.get("rank_biserial_r"),
        },
        "limitations": limitations,
    }


def analyze_contingency(
    df: pd.DataFrame, col_a: str, col_b: str, facts: Dict[str, Any]
) -> Dict[str, Any]:
    """Categorical association: Chi-square / Fisher's exact (2x2 or sparse), Cramer's V, and Odds Ratio."""
    _require_scipy()
    if col_a == col_b:
        return {"status": "invalid_arguments", "error": "col_a and col_b must be distinct columns."}
    if col_a not in df.columns or col_b not in df.columns:
        return {"status": "missing_column", "col_a": col_a, "col_b": col_b}
    sub = df[[col_a, col_b]].dropna()
    if sub.empty:
        return {"status": "no_valid_observations", "col_a": col_a, "col_b": col_b}
    ct = pd.crosstab(sub[col_a].astype(str), sub[col_b].astype(str))
    r_dim, c_dim = ct.shape
    n_total = int(ct.to_numpy().sum())
    if r_dim < 2 or c_dim < 2 or n_total == 0:
        return {
            "status": "insufficient_levels",
            "shape": [int(r_dim), int(c_dim)],
            "n_total": n_total,
            "limitations": ["Contingency table needs at least 2 rows and 2 columns."],
        }

    obs = ct.to_numpy(dtype=float)
    chi2_stat, chi2_p, dof, expected = stats.chi2_contingency(obs, correction=False)
    min_expected = float(np.min(expected))
    pct_lt5 = float(np.mean(expected < 5.0))
    cramers_v = math.sqrt(chi2_stat / (n_total * min(r_dim - 1, c_dim - 1))) if n_total > 0 else None

    chi2_res = {
        "method": "pearson_chi_square",
        "statistic": _round_opt(chi2_stat),
        "df": int(dof),
        "p_value": _round_opt(chi2_p),
    }

    fisher_res: Dict[str, Any] = {}
    odds_ratio_info: Dict[str, Any] = {}
    if r_dim == 2 and c_dim == 2:
        f_or, f_p = stats.fisher_exact(obs.astype(int), alternative="two-sided")
        fisher_res = {"method": "fisher_exact_2x2", "odds_ratio": _round_opt(f_or), "p_value": _round_opt(f_p)}
        # Haldane-Anscombe 0.5 continuity correction if any cell is 0 for finite 95% CI
        a0, b0, c0, d0 = obs[0, 0], obs[0, 1], obs[1, 0], obs[1, 1]
        corrected = any(v == 0 for v in (a0, b0, c0, d0))
        if corrected:
            a1, b1, c1, d1 = a0 + 0.5, b0 + 0.5, c0 + 0.5, d0 + 0.5
        else:
            a1, b1, c1, d1 = a0, b0, c0, d0
        or_val = (a1 * d1) / (b1 * c1)
        se_log_or = math.sqrt(1.0 / a1 + 1.0 / b1 + 1.0 / c1 + 1.0 / d1)
        log_or = math.log(or_val)
        odds_ratio_info = {
            "odds_ratio": _round_opt(or_val),
            "ci95": [_round_opt(math.exp(log_or - 1.959964 * se_log_or)), _round_opt(math.exp(log_or + 1.959964 * se_log_or))],
            "haldane_anscombe_0_5_applied": corrected,
        }

    limitations: List[str] = []
    if min_expected < 5.0:
        limitations.append(f"Sparse contingency table (min expected count={min_expected:.2f}, {pct_lt5*100:.1f}% cells < 5).")

    if r_dim == 2 and c_dim == 2 and (min_expected < 5.0 or n_total < 40):
        primary = fisher_res
        routing_reason = "2x2 table with sparse expected count (<5) or small n (<40); Fisher's exact test selected as primary."
    else:
        primary = chi2_res
        routing_reason = (
            "Expected cell counts meet Cochran criteria; Pearson chi-square selected as primary."
            if min_expected >= 5.0
            else "Multi-way sparse table (r x c > 2x2 with min expected < 5); Pearson chi-square reported with sparsity caveat."
        )

    key_prefix = f"contingency.{col_a}_x_{col_b}"
    facts[f"{key_prefix}.n_total"] = {"value": n_total, "unit": "count"}
    facts[f"{key_prefix}.p_value"] = {"value": primary.get("p_value"), "unit": "p"}
    facts[f"{key_prefix}.cramers_v"] = {"value": _round_opt(cramers_v), "unit": "V"}

    return {
        "status": "ok",
        "col_a": col_a,
        "col_b": col_b,
        "n_total": n_total,
        "shape": [int(r_dim), int(c_dim)],
        "observed_table": {str(r): {str(c): int(ct.loc[r, c]) for c in ct.columns} for r in ct.index},
        "min_expected_count": _round_opt(min_expected, 3),
        "routing_reason": routing_reason,
        "primary_test": primary,
        "sensitivity_tests": {"pearson_chi_square": chi2_res, **({"fisher_exact_2x2": fisher_res} if fisher_res else {})},
        "effect_sizes": {"cramers_v": _round_opt(cramers_v), **({"odds_ratio_2x2": odds_ratio_info} if odds_ratio_info else {})},
        "limitations": limitations,
    }


def analyze_one_sample(
    df: pd.DataFrame, target: str, mu0: float, units: Dict[str, str], facts: Dict[str, Any], seed: int = 42
) -> Dict[str, Any]:
    """One-sample test against reference mu0 (t-test + Wilcoxon signed-rank + Cohen's d)."""
    _require_scipy()
    if target not in df.columns:
        return {"status": "missing_column", "target": target}
    s = pd.to_numeric(df[target], errors="coerce").dropna().to_numpy(dtype=float)
    s = s[np.isfinite(s)]
    n = int(len(s))
    if n < 2:
        return {"status": "insufficient_n", "n": n, "limitations": ["Need at least 2 observations for one-sample test."]}

    unit = units.get(target, "")
    mean_v = float(np.mean(s))
    sd_v = float(np.std(s, ddof=1))
    med_v = float(np.median(s))
    norm = normality_test(s)
    diffs = s - mu0
    limitations: List[str] = []
    if n < 3:
        limitations.append(f"Small sample size (n={n}); normality cannot be verified.")
    if sd_v == 0.0:
        limitations.append("Zero variance in sample; parametric t-test is degenerate.")

    t_res: Dict[str, Any] = {}
    if sd_v > 0.0:
        t_stat, t_p = stats.ttest_1samp(s, popmean=mu0)
        se = sd_v / math.sqrt(n)
        t_crit = float(stats.t.ppf(0.975, df=n - 1))
        t_res = {
            "method": "one_sample_t_test",
            "statistic": _round_opt(t_stat),
            "df": n - 1,
            "p_value": _round_opt(t_p),
            "mean_minus_mu0": _round_opt(mean_v - mu0),
            "ci95_mean": [_round_opt(mean_v - t_crit * se), _round_opt(mean_v + t_crit * se)],
        }

    w_res: Dict[str, Any] = {}
    nz = diffs[diffs != 0.0]
    if len(nz) >= 1:
        try:
            w_stat, w_p = stats.wilcoxon(diffs, alternative="two-sided")
            w_res = {
                "method": "wilcoxon_signed_rank",
                "statistic": _round_opt(w_stat),
                "p_value": _round_opt(w_p),
                "median_minus_mu0": _round_opt(med_v - mu0),
                "ci95_median_boot": list(bootstrap_ci(s, np.median, seed=seed)),
            }
        except Exception as exc:
            w_res = {"method": "wilcoxon_signed_rank", "error": str(exc)}
    else:
        w_res = {"method": "wilcoxon_signed_rank", "status": "all_equal_to_mu0", "p_value": None}

    d_val = (mean_v - mu0) / sd_v if sd_v > 0 else None
    if norm.get("normal") is True and t_res.get("p_value") is not None:
        primary = t_res
        routing_reason = "Sample passes normality check (p>=0.05); one-sample t-test selected as primary."
    elif w_res.get("p_value") is not None:
        primary = w_res
        routing_reason = "Normality rejected or small/zero-variance sample; Wilcoxon signed-rank selected as primary."
    elif t_res.get("p_value") is not None:
        primary = t_res
        routing_reason = "Wilcoxon unavailable; one-sample t-test reported."
    else:
        primary = {"method": "none", "status": "degenerate", "p_value": None}
        routing_reason = "All values equal mu0 or zero variance; inferential test skipped."

    key_prefix = f"one_sample.{target}"
    facts[f"{key_prefix}.n"] = {"value": n, "unit": "count"}
    facts[f"{key_prefix}.p_value"] = {"value": primary.get("p_value"), "unit": "p"}
    if d_val is not None:
        facts[f"{key_prefix}.cohens_d"] = {"value": _round_opt(d_val), "unit": "SD"}

    return {
        "status": "ok",
        "target": target,
        "mu0": _round_opt(mu0),
        "unit": unit,
        "n": n,
        "mean": _round_opt(mean_v),
        "sd": _round_opt(sd_v),
        "median": _round_opt(med_v),
        "assumptions": {"normality": norm},
        "routing_reason": routing_reason,
        "primary_test": primary,
        "sensitivity_tests": {"one_sample_t_test": t_res, "wilcoxon_signed_rank": w_res},
        "effect_sizes": {"cohens_d": _round_opt(d_val)},
        "limitations": limitations,
    }


def _strip_sql_literals_and_comments(sql: str) -> str:
    """Strip single/double-quoted literals and -- / /* */ comments accurately in one scan."""
    out: List[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            out.append(" ")
        elif ch == "/" and i + 1 < n and sql[i + 1] == "*":
            i += 2
            while i + 1 < n and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            i += 2
            out.append(" ")
        elif ch in ("'", '"'):
            quote_ch = ch
            i += 1
            while i < n:
                if sql[i] == quote_ch:
                    if i + 1 < n and sql[i + 1] == quote_ch:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            out.append(" '' ")
        else:
            out.append(ch)
            i += 1
    return "".join(out).strip()


def run_sqlite_query(db_path: Path, sql: str, export_csv: Optional[Path] = None) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    if db_path.stat().st_size == 0:
        raise ValueError("SQLite database file is 0 bytes.")
    body = _strip_sql_literals_and_comments(sql).rstrip(";").strip()
    if ";" in body:
        raise ValueError("Rejected multi-statement SQL; only a single read-only SELECT/WITH statement is permitted.")
    stripped = body.lstrip("(").upper()
    if not (stripped.startswith("SELECT") or stripped.startswith("WITH")):
        raise ValueError("Rejected non-read-only SQL query; only SELECT/WITH statements are permitted.")
    if SQL_WRITE_KEYWORDS_RE.search(body):
        raise ValueError("Rejected SQL containing non-read-only keyword.")
    encoded_path = quote(db_path.resolve().as_posix(), safe="/:")
    t0 = time.time()
    conn = None
    read_mode = "ro"
    last_exc: Optional[Exception] = None
    for uri, mode_lbl in ((f"file:{encoded_path}?mode=ro", "ro"), (f"file:{encoded_path}?mode=ro&immutable=1", "ro_immutable_fallback")):
        try:
            cand = sqlite3.connect(uri, uri=True)
            df = pd.read_sql_query(sql, cand)
            conn = cand
            read_mode = mode_lbl
            break
        except Exception as exc:
            last_exc = exc
            try:
                cand.close()  # type: ignore[name-defined]
            except Exception:
                pass
    if conn is None:
        raise ValueError(f"SQLite read-only query failed: {last_exc}")
    conn.close()
    df = deduplicate_columns(df)
    elapsed = round(time.time() - t0, 4)
    csv_bytes = df.to_csv(index=False).encode("utf-8")
    res_sha = hashlib.sha256(csv_bytes).hexdigest()
    meta: Dict[str, Any] = {
        "db_path": str(db_path),
        "sql": sql,
        "read_mode": read_mode,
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


def execute_spec_tasks(
    df: pd.DataFrame,
    tasks: List[Dict[str, Any]],
    units: Dict[str, str],
    facts: Dict[str, Any],
    seed: int = 42,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    key_owners: Dict[str, str] = {}
    mode_aliases = {
        "compare_groups": "group",
        "paired_compare": "paired",
        "crosstab": "contingency",
    }
    for idx, task in enumerate(tasks):
        if not isinstance(task, dict):
            out[f"task_{idx+1}"] = {"status": "task_error", "error": f"Task entry {idx} must be a JSON object, got {type(task).__name__}."}
            continue
        tname = task.get("name") or f"task_{idx+1}"
        raw_mode = task.get("mode") or task.get("type") or "describe"
        tmode = mode_aliases.get(str(raw_mode), str(raw_mode))
        task_facts: Dict[str, Any] = {}
        try:
            if tmode == "describe":
                cols = task.get("columns") or task.get("cols") or detect_numeric_columns(df)
                out[tname] = describe_columns(df, cols, units, task_facts, group_col=task.get("group"), seed=seed)
            elif tmode == "group":
                out[tname] = analyze_group_comparison(df, task["target"], task["group"], units, task_facts, seed=seed)
            elif tmode == "correlate":
                cols = task.get("columns") or task.get("cols") or detect_numeric_columns(df)
                out[tname] = analyze_correlations(df, cols, task_facts)
            elif tmode == "regress":
                feats = task.get("features") or task.get("predictors") or []
                out[tname] = analyze_ols_regression(df, task["target"], feats, task_facts)
            elif tmode == "paired":
                out[tname] = analyze_paired_comparison(df, task, units, task_facts, seed=seed)
            elif tmode == "contingency":
                out[tname] = analyze_contingency(df, task["col_a"], task["col_b"], task_facts)
            elif tmode == "one_sample":
                mu0_raw = task.get("mu0")
                mu0 = float(mu0_raw) if mu0_raw is not None else 0.0
                out[tname] = analyze_one_sample(df, task["target"], mu0, units, task_facts, seed=seed)
            elif tmode == "sql_only":
                out[tname] = sanitize_json(df.head(10).to_dict(orient="records"))
            else:
                out[tname] = {"status": "unsupported_mode", "mode": tmode}
        except Exception as exc:
            out[tname] = {"status": "task_error", "mode": tmode, "error": str(exc)}

        # Merge task_facts without overwriting colliding keys across tasks
        for fk, fv in task_facts.items():
            if fk not in facts and fk not in key_owners:
                facts[fk] = fv
                key_owners[fk] = tname
            else:
                # Preserve first owner under namespaced key too on first collision
                if fk in facts and fk in key_owners:
                    prev_owner = key_owners[fk]
                    facts[f"{prev_owner}.{fk}"] = facts.pop(fk)
                facts[f"{tname}.{fk}"] = fv
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Assumption-checked scientific statistical analysis.")
    parser.add_argument("--data", required=True, help="Cleaned CSV/TSV or SQLite DB path")
    parser.add_argument("--table", default=None, help="SQLite table name (if --data is SQLite)")
    parser.add_argument("--sql", default=None, help="Read-only SQLite SELECT query")
    parser.add_argument("--export-query-csv", default=None, help="Optional path to save SQLite query output CSV")
    parser.add_argument("--spec", default=None, help="Optional JSON analysis spec for multi-task execution")
    parser.add_argument(
        "--mode",
        default="describe",
        choices=["describe", "group", "correlate", "regress", "paired", "contingency", "one_sample", "sql_only"],
    )
    parser.add_argument("--target", default=None, help="Numeric target column")
    parser.add_argument("--group", default=None, help="Grouping column for --mode group / paired")
    parser.add_argument("--features", default=None, help="Comma-separated columns for describe/correlate/regress")
    parser.add_argument("--col-a", default=None, help="First column for --mode paired (wide) or contingency")
    parser.add_argument("--col-b", default=None, help="Second column for --mode paired (wide) or contingency")
    parser.add_argument("--id-col", default=None, help="Subject/pair ID column for long-format --mode paired")
    parser.add_argument("--level-a", default=None, help="First condition level for long-format --mode paired")
    parser.add_argument("--level-b", default=None, help="Second condition level for long-format --mode paired")
    parser.add_argument("--mu0", type=float, default=0.0, help="Reference mean/median for --mode one_sample")
    parser.add_argument("--seed", type=int, default=42, help="Random seed for bootstrap CIs")
    parser.add_argument(
        "--sensitivity-data",
        action="append",
        default=[],
        help="Optional sensitivity dataset view(s) as label=path (e.g., no_outliers=/app/work/no_outliers.csv)",
    )
    parser.add_argument("--out", default="/app/work/analysis_results.json", help="Output JSON path")
    args = parser.parse_args()

    data_path = Path(args.data)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    spec: Dict[str, Any] = {}
    if args.spec:
        try:
            parsed_spec = json.loads(Path(args.spec).read_text(encoding="utf-8-sig"))
            if not isinstance(parsed_spec, dict):
                raise ValueError(f"Spec JSON must be an object, got {type(parsed_spec).__name__}.")
            if "units" in parsed_spec and parsed_spec["units"] is not None and not isinstance(parsed_spec["units"], dict):
                raise ValueError(f"Spec 'units' must be an object, got {type(parsed_spec['units']).__name__}.")
            for tkey in ("tasks", "analyses"):
                if tkey in parsed_spec and parsed_spec[tkey] is not None and not isinstance(parsed_spec[tkey], list):
                    raise ValueError(f"Spec '{tkey}' must be a list, got {type(parsed_spec[tkey]).__name__}.")
            spec = parsed_spec
        except Exception as exc:
            out_obj = {"status": "spec_error", "spec_path": str(args.spec), "error": str(exc), "facts": {}}
            out_path.write_text(json.dumps(sanitize_json(out_obj), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
            print(f"[run_analysis] SPEC ERROR: {exc}")
            return 0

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
            df = deduplicate_columns(load_tabular_file(data_path))
    except Exception as exc:
        out_obj = {"status": "load_or_sql_error", "error": str(exc), "facts": {}}
        out_path.write_text(json.dumps(sanitize_json(out_obj), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        print(f"[run_analysis] ERROR: {exc}")
        return 0

    results: Dict[str, Any] = {
        "status": "ok",
        "data_source": str(data_path),
        "n_rows": int(len(df)),
        "n_cols": int(len(df.columns)),
        "random_seed": int(args.seed),
        "sql_provenance": sql_provenance,
        "analyses": {},
        "facts": facts,
    }

    spec_tasks = spec.get("tasks") or spec.get("analyses") if isinstance(spec, dict) else None
    effective_tasks: Optional[List[Dict[str, Any]]] = None
    if spec_tasks and isinstance(spec_tasks, list):
        effective_tasks = spec_tasks
        results["analyses"] = execute_spec_tasks(df, effective_tasks, units, facts, seed=args.seed)
    else:
        feat_list = [c.strip() for c in args.features.split(",") if c.strip()] if args.features else []
        if args.mode == "describe":
            cols = feat_list or ([args.target] if args.target else detect_numeric_columns(df))
            effective_tasks = [{"name": "descriptive", "mode": "describe", "columns": cols, "group": args.group}]
            results["analyses"] = execute_spec_tasks(df, effective_tasks, units, facts, seed=args.seed)
        elif args.mode == "group":
            if not args.target or not args.group:
                results["status"] = "invalid_arguments"
                results["error"] = "--mode group requires both --target and --group"
            else:
                effective_tasks = [{"name": "group_comparison", "mode": "group", "target": args.target, "group": args.group}]
                results["analyses"] = execute_spec_tasks(df, effective_tasks, units, facts, seed=args.seed)
        elif args.mode == "correlate":
            cols = feat_list or detect_numeric_columns(df)
            effective_tasks = [{"name": "correlation", "mode": "correlate", "columns": cols}]
            results["analyses"] = execute_spec_tasks(df, effective_tasks, units, facts, seed=args.seed)
        elif args.mode == "regress":
            if not args.target or not feat_list:
                results["status"] = "invalid_arguments"
                results["error"] = "--mode regress requires --target and --features"
            else:
                effective_tasks = [{"name": "regression", "mode": "regress", "target": args.target, "features": feat_list}]
                results["analyses"] = execute_spec_tasks(df, effective_tasks, units, facts, seed=args.seed)
        elif args.mode == "paired":
            ptask = {
                "name": "paired_comparison",
                "mode": "paired",
                "col_a": args.col_a,
                "col_b": args.col_b,
                "target": args.target,
                "group": args.group,
                "id_col": args.id_col,
                "level_a": args.level_a,
                "level_b": args.level_b,
            }
            effective_tasks = [ptask]
            results["analyses"] = execute_spec_tasks(df, effective_tasks, units, facts, seed=args.seed)
        elif args.mode == "contingency":
            if not args.col_a or not args.col_b:
                results["status"] = "invalid_arguments"
                results["error"] = "--mode contingency requires --col-a and --col-b"
            else:
                effective_tasks = [{"name": "contingency", "mode": "contingency", "col_a": args.col_a, "col_b": args.col_b}]
                results["analyses"] = execute_spec_tasks(df, effective_tasks, units, facts, seed=args.seed)
        elif args.mode == "one_sample":
            if not args.target:
                results["status"] = "invalid_arguments"
                results["error"] = "--mode one_sample requires --target"
            else:
                effective_tasks = [{"name": "one_sample", "mode": "one_sample", "target": args.target, "mu0": args.mu0}]
                results["analyses"] = execute_spec_tasks(df, effective_tasks, units, facts, seed=args.seed)
        elif args.mode == "sql_only":
            results["analyses"]["sql_preview"] = sanitize_json(df.head(10).to_dict(orient="records"))

    # Optional sensitivity dataset comparisons (works for BOTH --spec and single-task CLI modes)
    if args.sensitivity_data and effective_tasks:
        sens_results: Dict[str, Any] = {}
        for item in args.sensitivity_data:
            if "=" in item:
                label, spath = item.split("=", 1)
            else:
                spath = item
                label = Path(item).stem
            try:
                s_df = deduplicate_columns(load_tabular_file(Path(spath)))
                s_facts: Dict[str, Any] = {}
                s_analyses = execute_spec_tasks(s_df, effective_tasks, units, s_facts, seed=args.seed)
                sens_results[label] = {"n_rows": int(len(s_df)), "analyses": s_analyses}
            except Exception as exc:
                sens_results[label] = {"status": "load_error", "error": str(exc)}
        results["sensitivity_views"] = sens_results

    out_path.write_text(json.dumps(sanitize_json(results), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    print(
        f"[run_analysis] status={results['status']} rows={len(df)} analyses={list(results['analyses'].keys())} "
        f"facts={len(facts)} -> {out_path}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
