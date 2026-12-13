#!/usr/bin/env python3
"""Generate an evidence-backed scientific visualization blueprint from case_profile.json."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
RULES_PATH = SCRIPT_DIR.parent / "resources" / "viz_rules.json"


def load_rules() -> Dict[str, Any]:
    return json.loads(RULES_PATH.read_text(encoding="utf-8"))


def pick_table(profile: Dict[str, Any], table_query: Optional[str]) -> Optional[Dict[str, Any]]:
    datasets = [d for d in profile.get("datasets", []) if "error" not in d and d.get("n_rows", 0) > 0]
    if not datasets:
        return None
    if not table_query:
        # Prefer the largest non-metadata table
        return max(datasets, key=lambda d: (d.get("n_rows", 0) * max(1, d.get("n_cols", 1))))
    q = table_query.lower()
    for d in datasets:
        if q == d.get("table_name", "").lower() or q == str(d.get("sqlite_table", "")).lower():
            return d
    for d in datasets:
        if q in d.get("table_name", "").lower():
            return d
    return datasets[0]


def infer_goal(table: Dict[str, Any], task_keywords: List[str], x: Optional[str], y: Optional[str], group: Optional[str]) -> str:
    num_cols = table.get("numeric_columns", [])
    cat_cols = table.get("categorical_columns", [])
    dt_cols = table.get("datetime_columns", [])

    if group and y:
        return "grouped_comparison"
    if x and y:
        if x in dt_cols:
            return "trend"
        if x in cat_cols and y in num_cols:
            return "grouped_comparison"
        return "relationship"

    for kw in ("trend", "grouped_comparison", "comparison", "relationship", "multivariate", "distribution"):
        if kw in task_keywords:
            if kw == "comparison":
                return "grouped_comparison" if cat_cols else ("multivariate" if len(num_cols) >= 3 else "relationship")
            if kw == "trend" and dt_cols:
                return "trend"
            if kw in ("relationship", "multivariate", "distribution"):
                return kw

    if dt_cols and num_cols:
        return "trend"
    if cat_cols and num_cols:
        return "grouped_comparison"
    if len(num_cols) >= 4:
        return "multivariate"
    if len(num_cols) >= 2:
        return "relationship"
    return "distribution_single"


def col_map(table: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {c["name"]: c for c in table.get("columns", [])}


def build_plan(
    profile: Dict[str, Any],
    table: Dict[str, Any],
    goal: str,
    x_col: Optional[str],
    y_col: Optional[str],
    group_col: Optional[str],
    journal: str,
    rules: Dict[str, Any],
) -> Dict[str, Any]:
    cmap = col_map(table)
    matrix = rules["chart_selection_matrix"]
    goal_key = goal if goal in matrix else "grouped_comparison"
    selection = matrix[goal_key]
    preset = rules["journal_presets"].get(journal, rules["journal_presets"]["nature_double"])

    num_cols = table.get("numeric_columns", [])
    cat_cols = table.get("categorical_columns", [])
    dt_cols = table.get("datetime_columns", [])

    # Auto-suggest role bindings if not explicitly passed
    if goal_key == "grouped_comparison":
        group_col = group_col or (cat_cols[0] if cat_cols else None)
        y_col = y_col or (num_cols[0] if num_cols else None)
    elif goal_key == "relationship":
        x_col = x_col or (num_cols[0] if len(num_cols) >= 1 else None)
        y_col = y_col or (num_cols[1] if len(num_cols) >= 2 else (num_cols[0] if num_cols else None))
        group_col = group_col or (cat_cols[0] if cat_cols else None)
    elif goal_key == "trend":
        x_col = x_col or (dt_cols[0] if dt_cols else (num_cols[0] if num_cols else None))
        y_col = y_col or (num_cols[0] if num_cols else None)
        group_col = group_col or (cat_cols[0] if cat_cols else None)
    elif goal_key == "distribution_single":
        x_col = x_col or (num_cols[0] if num_cols else None)

    # Check statistical & scale recommendations
    scale_advice: Dict[str, str] = {}
    skew_flags: List[str] = []
    outlier_flags: List[str] = []
    unit_warnings: List[str] = []
    cleaning_alerts: List[str] = []

    if table.get("exact_duplicate_rows", 0) > 0:
        cleaning_alerts.append(
            f"Exact duplicate rows detected: {table['exact_duplicate_rows']}. Verify true primary key before deduplicating and log exact action."
        )

    focus_cols = [c for c in [x_col, y_col, group_col] if c and c in cmap]
    if not focus_cols:
        focus_cols = [c["name"] for c in table.get("columns", [])[:8]]

    for cname in focus_cols:
        c = cmap[cname]
        if c.get("total_missing_or_sentinel", 0) > 0:
            cleaning_alerts.append(
                f"Column '{cname}': native_null={c['n_null_native']}, text_missing={c['n_text_missing']}, "
                f"lod_tokens={c['n_lod_tokens']}, numeric_sentinels={c['n_numeric_sentinels']}. Convert sentinels to NaN explicitly; NEVER replace with 0."
            )
        if c.get("case_or_whitespace_variants", 0) > 0:
            cleaning_alerts.append(
                f"Column '{cname}': {c['case_or_whitespace_variants']} case/whitespace category variants detected; normalize labels explicitly."
            )
        stats = c.get("stats")
        if stats:
            if abs(stats.get("skewness") or 0.0) >= 1.0:
                skew_flags.append(f"{cname} (skew={stats['skewness']})")
            if stats.get("iqr_outliers", 0) > 0:
                outlier_flags.append(f"{cname} ({stats['iqr_outliers']} IQR outliers)")
            dr = stats.get("dynamic_range_ratio")
            if stats.get("all_positive") and dr is not None and dr >= 100.0:
                scale_advice[cname] = f"log_candidate (all_positive=True, max/min={dr:.1f})"
            else:
                scale_advice[cname] = "linear"
            if not c.get("unit_hint"):
                unit_warnings.append(cname)

    # Category overflow check
    n_groups = cmap[group_col]["n_unique"] if (group_col and group_col in cmap) else 0
    encoding_advice = {
        "categorical_palette": rules["palettes"]["okabe_ito"][: max(1, min(8, n_groups or 4))],
        "sequential_cmap": rules["palettes"]["sequential_cmaps"][0],
        "diverging_cmap": rules["palettes"]["diverging_cmaps"][0],
        "redundant_channels": "markers + linestyles (ensures grayscale & colorblind separability)",
        "faceting_recommended": bool(n_groups > 6),
        "category_overflow_note": (
            f"Group column '{group_col}' has {n_groups} categories (>6); prefer small-multiple facets or top-k grouping over overloaded color hue."
            if n_groups > 6
            else "Group count fits within Okabe-Ito colorblind-safe palette."
        ),
    }

    # Statistical annotation recommendation
    n_rows = table.get("n_rows", 0)
    use_nonparametric = bool(skew_flags) or (n_rows < 30)
    if goal_key == "grouped_comparison":
        if n_groups == 2:
            stat_method = "Mann-Whitney U + Cliff's delta (non-parametric)" if use_nonparametric else "Welch's t-test + Hedges' g (parametric)"
        elif n_groups > 2:
            stat_method = "Kruskal-Wallis + Dunn/Holm post-hoc + epsilon^2" if use_nonparametric else "Welch/One-way ANOVA + Games-Howell/Holm post-hoc + eta^2"
        else:
            stat_method = "Descriptive summary only (n_groups < 2)"
        summary_metric = "Median + IQR (with jittered raw points)" if use_nonparametric else "Mean + 95% CI (with boxplot & jittered raw points)"
    elif goal_key == "relationship":
        stat_method = "Spearman rho + OLS/LOESS with 95% CI band" if use_nonparametric else "Pearson r, R^2, OLS fit + 95% CI band (also check Spearman rho)"
        summary_metric = "Regression line + 95% CI ribbon + raw points"
    else:
        stat_method = "Report n, median [IQR], mean +/- SD, and correlation/trend metrics where applicable"
        summary_metric = "Distribution + explicit error-bar definition"

    cjk_needed = bool(profile.get("cjk_required"))
    cjk_fonts = profile.get("environment", {}).get("cjk_fonts_available", [])
    font_warning = None
    if cjk_needed and not cjk_fonts:
        font_warning = "CJK characters detected in task/data, but no CJK font found in matplotlib fontManager; record font fallback in uncertainty and prefer ASCII/English axis labels or explicit font path."

    return {
        "case_id": profile.get("case", {}).get("case_id"),
        "target_table": table.get("table_name"),
        "source_path": table.get("source_path"),
        "storage": table.get("storage"),
        "analysis_goal": goal_key,
        "suggested_bindings": {
            "x": x_col,
            "y": y_col,
            "group": group_col,
            "all_numeric_columns": num_cols,
            "all_categorical_columns": cat_cols,
        },
        "chart_selection": {
            "primary": selection["primary"],
            "alternatives": selection["alternatives"],
            "rejected_antipatterns": selection["avoid"],
            "rationale": f"Matched data structure (num={len(num_cols)}, cat={len(cat_cols)}, dt={len(dt_cols)}, rows={n_rows}) with goal '{goal_key}'.",
        },
        "statistical_spec": {
            "recommended_summary": summary_metric,
            "recommended_test": stat_method,
            "skewed_columns": skew_flags,
            "iqr_outlier_columns": outlier_flags,
            "mandatory_annotations": [
                "Exact sample size n (total and per group)",
                "Explicit error-bar definition (95% CI, SD, SEM, or IQR)",
                "Physical units on every numeric axis (verify against data dictionary)",
                "Exact statistical test name, p-value, and effect size (when comparing groups/trends)",
            ],
        },
        "scale_advice": scale_advice,
        "encoding_advice": encoding_advice,
        "journal_export_spec": {
            "preset": journal,
            **preset,
            "formats": ["png", "pdf", "svg"],
            "font_embedding": {"pdf.fonttype": 42, "ps.fonttype": 42, "svg.fonttype": "none"},
            "cjk_required": cjk_needed,
            "cjk_fonts_available": cjk_fonts[:3],
            "font_warning": font_warning,
        },
        "cleaning_and_unit_alerts": cleaning_alerts,
        "columns_missing_unit_hint": unit_warnings,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Build an evidence-backed visualization plan.")
    parser.add_argument("--profile", type=Path, default=Path("/app/work/case_profile.json"))
    parser.add_argument("--table", type=str, default=None)
    parser.add_argument(
        "--goal",
        type=str,
        default="auto",
        choices=["auto", "distribution_single", "grouped_comparison", "relationship", "trend", "composition", "multivariate"],
    )
    parser.add_argument("--x", type=str, default=None)
    parser.add_argument("--y", type=str, default=None)
    parser.add_argument("--group", type=str, default=None)
    parser.add_argument(
        "--journal",
        type=str,
        default="nature_double",
        choices=["nature_single", "nature_1_5", "nature_double", "acs_single", "acs_double", "ieee_single", "report_wide"],
    )
    parser.add_argument("--out", type=Path, default=Path("/app/work/viz_plan.json"))
    args = parser.parse_args()

    profile = json.loads(args.profile.read_text(encoding="utf-8"))
    rules = load_rules()
    table = pick_table(profile, args.table)
    if table is None:
        plan = {
            "case_id": profile.get("case", {}).get("case_id"),
            "status": "no_tabular_data_found",
            "warning": "No readable tabular or SQLite dataset was found in case_profile.json; inspect /input manually.",
        }
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"[plan_viz] WARNING: no tabular dataset found -> {args.out}")
        return 0

    goal = args.goal
    if goal == "auto":
        goal = infer_goal(table, profile.get("case", {}).get("task_keywords", []), args.x, args.y, args.group)

    plan = build_plan(profile, table, goal, args.x, args.y, args.group, args.journal, rules)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"[plan_viz] table={plan['target_table']} goal={plan['analysis_goal']} primary={plan['chart_selection']['primary']}")
    print(f"[plan_viz] bindings={plan['suggested_bindings']['x']}/{plan['suggested_bindings']['y']}/group={plan['suggested_bindings']['group']}")
    print(f"[plan_viz] stat={plan['statistical_spec']['recommended_test']}")
    print(f"[plan_viz] journal={args.journal} ({plan['journal_export_spec']['width_mm']}mm, {plan['journal_export_spec']['dpi']}dpi) cjk={plan['journal_export_spec']['cjk_required']}")
    if plan["cleaning_and_unit_alerts"]:
        print(f"[plan_viz] cleaning_alerts={len(plan['cleaning_and_unit_alerts'])} (first: {plan['cleaning_and_unit_alerts'][0][:110]})")
    if plan["columns_missing_unit_hint"]:
        print(f"[plan_viz] verify_units_in_dictionary={plan['columns_missing_unit_hint']}")
    print(f"[plan_viz] plan written -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
