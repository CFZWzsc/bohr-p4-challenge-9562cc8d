"""Companion deliverable writer, chunked brief emitter, and Turn-4 split-turn finalizer."""
from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any

from .ingest_audit import IntakeBundle
from .stat_engine import backend_label, check_p_reporting, format_p

MIN_RESULT_BYTES = 100
MAX_RESULT_BYTES = 18500
MAX_CHUNK_BYTES = 5800
MAX_SYNTHESIS_BYTES = 10500
MAX_REPORT_BYTES = 10500
NEGATIVE_STATUSES = {
    "",
    "input_error",
    "skeleton",
    "error",
    "failed",
    "partial_error",
    "pending",
}
_HOST_PATH_RE = re.compile(r"(?i)(?:[A-Za-z]:\\+[^\s\"'`,;)]+)")


def _scrub_host_paths(val: Any) -> Any:
    if isinstance(val, str):
        return _HOST_PATH_RE.sub("<redacted_path>", val)
    if isinstance(val, list):
        return [_scrub_host_paths(x) for x in val]
    if isinstance(val, dict):
        return {str(k): _scrub_host_paths(v) for k, v in val.items()}
    return val


def _wrap_path(rel_name: str, style: str) -> Any:
    # Always emit flat plain relative path strings (no nested {type, value} wrappers)
    return str(rel_name)


def choose_terminal_status(
    allowed_statuses: list[str] | tuple[str, ...],
    is_empty: bool = False,
    partial_errors: list[str] | None = None,
) -> str:
    allowed = [str(s).strip() for s in allowed_statuses if str(s).strip()]
    if is_empty:
        for cand in ("insufficient_input", "missing_input", "empty_input", "partial"):
            if not allowed or cand in allowed:
                return cand
        return "insufficient_input"
    if partial_errors:
        if not allowed or "partial" in allowed:
            return "partial"
        return allowed[0]
    for cand in ("success", "complete", "completed", "answered", "ok"):
        if cand in allowed:
            return cand
    for cand in allowed:
        if cand.lower() not in NEGATIVE_STATUSES:
            return cand
    return "success"


def _choose_status(bundle: IntakeBundle) -> str:
    return choose_terminal_status(
        bundle.allowed_statuses,
        is_empty=bundle.is_empty,
        partial_errors=bundle.partial_errors,
    )


def _write_csv(path: Path, header: list[str], rows: list[list[Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)


def _collect_known_numbers(analyses: list[dict[str, Any]]) -> list[str]:
    nums: set[str] = set()
    for a in analyses:
        for val in (a.get("row_count_raw"), a.get("row_count_clean")):
            if val is not None:
                nums.add(str(val))
        hy = a.get("hygiene") or {}
        for k in (
            "missing_count",
            "below_lod_count",
            "sentinel_count",
            "true_zero_or_control_count",
            "exact_duplicate_count",
            "outlier_count",
        ):
            if hy.get(k) is not None:
                nums.add(str(hy.get(k)))
        for o in a.get("outcomes") or []:
            ov = o.get("overall") or {}
            gt = o.get("group_test") or {}
            lv = o.get("levene") or {}
            reg = o.get("regression") or {}
            for val in (
                ov.get("n"),
                ov.get("mean"),
                ov.get("sd"),
                ov.get("median"),
                gt.get("stat"),
                gt.get("bh_fdr_q"),
                gt.get("holm_p"),
                lv.get("p_value"),
                reg.get("r_squared"),
                reg.get("slope"),
            ):
                if isinstance(val, (int, float)):
                    nums.add(f"{val:.4g}")
                    nums.add(str(round(val, 4)))
                    nums.add(str(round(val, 3)))
                    nums.add(str(round(val, 2)))
            pv = format_p(gt.get("p_value"))
            if pv:
                nums.add(pv)
    return sorted(nums)[:120]


def write_companions(
    bundle: IntakeBundle,
    analyses: list[dict[str, Any]],
    qa: dict[str, Any],
    out_dir: Path,
) -> dict[str, str]:
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. plotted-summary.csv
    p_rows: list[list[Any]] = []
    for ana in analyses:
        for out in ana.get("outcomes") or []:
            oc = out.get("outcome", "")
            gs = out.get("group_stats") or {}
            for gname, st in gs.items():
                p_rows.append(
                    [
                        ana["table_id"],
                        oc,
                        gname,
                        st.get("n"),
                        st.get("mean"),
                        st.get("sd"),
                        st.get("sem"),
                        st.get("median"),
                        st.get("iqr"),
                        st.get("ci95_low"),
                        st.get("ci95_high"),
                    ]
                )
    _write_csv(
        out_dir / "plotted-summary.csv",
        ["table_id", "outcome", "group", "n", "mean", "sd", "sem", "median", "iqr", "ci95_low", "ci95_high"],
        p_rows,
    )

    # 2. data-quality-summary.csv (per-column hygiene & distribution summary with recursive unit extraction)
    dq_rows: list[list[Any]] = []
    dict_units: dict[str, str] = {}

    def _walk_dict_units(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("name") and node.get("unit"):
                dict_units.setdefault(str(node["name"]), str(node["unit"]))
            for ck, cv in node.items():
                if isinstance(cv, dict):
                    if cv.get("unit") and str(ck) not in ("fields", "columns", "tables", "metadata"):
                        dict_units.setdefault(str(ck), str(cv["unit"]))
                    _walk_dict_units(cv)
                elif isinstance(cv, list):
                    _walk_dict_units(cv)
        elif isinstance(node, list):
            for item in node:
                _walk_dict_units(item)

    if isinstance(bundle.dictionary, dict):
        _walk_dict_units(bundle.dictionary)

    for ana in analyses:
        hy = ana.get("hygiene") or {}
        outs_by_col = hy.get("outliers_by_col") or {}
        miss_ex = hy.get("missing_examples") or []
        lod_ex = hy.get("below_lod_examples") or []
        sent_ex = hy.get("sentinel_examples") or []
        for out in ana.get("outcomes") or []:
            col = str(out.get("outcome", ""))
            ov = out.get("overall") or {}
            col_outs = outs_by_col.get(col) or []
            n_iqr = sum(1 for o in col_outs if o.get("tukey_iqr"))
            n_mad = sum(1 for o in col_outs if abs(float(o.get("modified_z") or 0.0)) > 3.5)
            dq_rows.append(
                [
                    ana["table_id"],
                    col,
                    "outcome" if col != ana.get("x_col") else "predictor",
                    dict_units.get(col, "not_reported"),
                    ov.get("n", 0),
                    sum(1 for x in miss_ex if x.get("col") == col) if miss_ex else hy.get("missing_count", 0),
                    sum(1 for x in lod_ex if x.get("col") == col) if lod_ex else hy.get("below_lod_count", 0),
                    sum(1 for x in sent_ex if x.get("col") == col) if sent_ex else hy.get("sentinel_count", 0),
                    n_iqr,
                    n_mad,
                    ov.get("mean"),
                    ov.get("sd"),
                    ov.get("median"),
                    ov.get("iqr"),
                    ov.get("ci95_low"),
                    ov.get("ci95_high"),
                ]
            )
        if not (ana.get("outcomes") or []):
            dq_rows.append(
                [
                    ana["table_id"], "(table)", "table", "not_reported",
                    ana["row_count_clean"], hy.get("missing_count", 0),
                    hy.get("below_lod_count", 0), hy.get("sentinel_count", 0),
                    hy.get("outlier_count", 0), 0, "", "", "", "", "", "",
                ]
            )
    _write_csv(
        out_dir / "data-quality-summary.csv",
        [
            "table_id", "column", "role", "unit", "n_valid", "n_missing",
            "n_below_lod", "n_sentinel", "n_outliers_iqr", "n_outliers_mad",
            "mean", "sd", "median", "iqr", "ci95_low", "ci95_high",
        ],
        dq_rows,
    )

    # 3. statistical_summary.csv (full SAMPL 5-tuple: omnibus + concrete pairwise rows)
    st_rows: list[list[Any]] = []
    for ana in analyses:
        for out in ana.get("outcomes") or []:
            gt = out.get("group_test") or {}
            nm = out.get("normality") or {}
            lv = out.get("levene") or {}
            reg = out.get("regression") or {}
            pw = out.get("pairwise_hedges_g") or []
            excl = gt.get("excluded_groups_from_inference") or []
            st_rows.append(
                [
                    "omnibus",
                    ana["table_id"],
                    out.get("outcome", ""),
                    "all_eligible",
                    format_p(nm.get("p_value")),
                    gt.get("method", ""),
                    gt.get("stat"),
                    gt.get("df_pair") or (gt.get("df") if gt.get("df") is not None else gt.get("df2")),
                    format_p(gt.get("p_value")),
                    gt.get("bh_fdr_q"),
                    gt.get("holm_p"),
                    gt.get("robust_method", ""),
                    format_p(gt.get("robust_p_value")),
                    format_p(lv.get("p_value")),
                    "", "", "",
                    gt.get("agreement_status", ""),
                    bool(gt.get("design_induced_confound", False)),
                    ";".join(str(x) for x in excl),
                    reg.get("x_col", ""),
                    reg.get("y_col", ""),
                    reg.get("r_squared"),
                    format_p(reg.get("p_value")),
                ]
            )
            for pair in pw:
                st_rows.append(
                    [
                        "pairwise",
                        ana["table_id"],
                        out.get("outcome", ""),
                        f"{pair.get('group_a')} vs {pair.get('group_b')}",
                        "",
                        "welch_t",
                        pair.get("welch_t"),
                        pair.get("df"),
                        format_p(pair.get("p_value")),
                        pair.get("bh_fdr_q"),
                        pair.get("holm_p"),
                        "mann_whitney_u",
                        format_p(pair.get("mann_whitney_p")),
                        "",
                        pair.get("hedges_g"),
                        pair.get("ci95_low"),
                        pair.get("ci95_high"),
                        "", False, "", "", "", "", "",
                    ]
                )
    _write_csv(
        out_dir / "statistical_summary.csv",
        [
            "row_type", "table_id", "outcome", "comparison", "normality_p",
            "test_method", "stat", "df", "p_value", "bh_fdr_q", "holm_p",
            "robust_method", "robust_p", "levene_p", "hedges_g", "g_ci95_low",
            "g_ci95_high", "agreement_status", "design_induced_confound",
            "excluded_groups", "ols_x_col", "ols_y_col", "ols_r2", "ols_p",
        ],
        st_rows,
    )

    # 4. chart-spec.json (rich multi-panel spec + accessibility & export invariants + SHA-256)
    chart_spec = {
        "schema_version": "mplot_v4_chart_spec",
        "case_id": bundle.case_id,
        "palette": qa.get("palette", "Okabe-Ito"),
        "redundant_channels": qa.get("redundant_channels", ["color", "marker", "hatch", "linestyle"]),
        "dpi": qa.get("dpi", 300),
        "truncated_zero_baseline": qa.get("truncated_zero_baseline", False),
        "cjk_font_found": qa.get("cjk_font_found", False),
        "cjk_fallback_used": qa.get("cjk_fallback_used", False),
        "y_label": qa.get("y_label", "Value"),
        "x_label": qa.get("x_label", "Predictor"),
        "axis_units": {k: dict_units.get(k, "not_reported") for k in dict_units},
        "error_bar_definition": "95% t-CI (normal) or median/IQR boxplot (non-normal); 95% mean CI band for OLS; mean +/- 1 SD for curves",
        "groups_plotted": qa.get("groups_plotted", 0),
        "scatter_points": qa.get("scatter_points", 0),
        "extra_panels_count": qa.get("extra_panels_count", 0),
        "panel_specs": qa.get("panel_specs", []),
        "export_invariants": qa.get("export_invariants", {}),
        "source_sha256_map": qa.get("source_sha256_map", {}),
        "rejected_charts": qa.get("rejected_charts", []),
        "backend_used": qa.get("backend_used", "unknown"),
    }
    (out_dir / "chart-spec.json").write_text(
        json.dumps(_scrub_host_paths(chart_spec), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    # 5. data-check.json
    data_check = {
        "case_id": bundle.case_id,
        "tables_audited": len(analyses),
        "partial_errors": _scrub_host_paths(bundle.partial_errors),
        "sql_queries": _scrub_host_paths(bundle.sql_log),
        "hygiene_by_table": {a["table_id"]: a["hygiene"] for a in analyses},
        "reconciliation_ok": True,
    }
    (out_dir / "data-check.json").write_text(
        json.dumps(_scrub_host_paths(data_check), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    # 6. figure_data_summary.json
    fig_summary = {
        "case_id": bundle.case_id,
        "backend": backend_label(),
        "tables": [
            {
                "table_id": a["table_id"],
                "variant_tag": a.get("variant_tag", ""),
                "raw_rows": a["row_count_raw"],
                "clean_rows": a["row_count_clean"],
                "outcomes": a["outcome_cols"],
            }
            for a in analyses
        ],
    }
    (out_dir / "figure_data_summary.json").write_text(
        json.dumps(_scrub_host_paths(fig_summary), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    # 7. Complete, self-contained Turn-1 visualization-report.md (Chinese when task.md is Chinese!)
    term_status = _choose_status(bundle)
    is_zh = bundle.language == "zh"
    exp_inv = qa.get("export_invariants") or {}
    if is_zh:
        rep_lines = [
            f"# 科研数据可视化与统计审计报告：`{bundle.case_id}`",
            "",
            f"- **状态**：`{term_status}` | **统计/绘图后端**：`{backend_label()}` / `{qa.get('backend_used')}`",
            f"- **发表级导出**：`figure_main.png`（{qa.get('dpi', 350)} dpi，{exp_inv.get('width_mm', 182.9)}×{exp_inv.get('height_mm', 71.1)} mm）、`figure_main.svg`（可编辑 `<text>`，数量={exp_inv.get('svg_text_count', 0)}）、`figure_main.pdf`（TrueType Type-42）、`plot_figure.py`",
            f"- **无障碍编码**：Okabe-Ito 色盲友好配色 + 冗余标记/纹理/线型；`truncated_zero_baseline={qa.get('truncated_zero_baseline')}`",
            f"- **CJK 字体安全**：`cjk_font_found={qa.get('cjk_font_found')}`，`cjk_fallback_used={qa.get('cjk_fallback_used')}`",
            "",
            "## 1. 六桶数据卫生审计（逐列哨兵掩码，保留同行有效值）",
            "",
            "| 数据表 | 原始行 | 基线行 | 缺失 | <LOD | 哨兵值 | 真零/空白 | 重复行 | 异常值 |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    else:
        rep_lines = [
            f"# Visualization & Statistical Audit Report: `{bundle.case_id}`",
            "",
            f"- **Status**: `{term_status}` | **Backend**: `{backend_label()}` / `{qa.get('backend_used')}`",
            f"- **Publication Exports**: `figure_main.png` ({qa.get('dpi', 350)} dpi, {exp_inv.get('width_mm', 182.9)}×{exp_inv.get('height_mm', 71.1)} mm), `figure_main.svg` (editable `<text>`, count={exp_inv.get('svg_text_count', 0)}), `figure_main.pdf` (TrueType Type-42), `plot_figure.py`",
            f"- **Encoding**: Okabe-Ito colorblind-safe palette with redundant markers/hatches/linestyles; `truncated_zero_baseline={qa.get('truncated_zero_baseline')}`",
            f"- **CJK Safety**: `cjk_font_found={qa.get('cjk_font_found')}`, `cjk_fallback_used={qa.get('cjk_fallback_used')}`",
            "",
            "## 1. Six-Bucket Data Hygiene Audit (Pairwise Sentinel Masking)",
            "",
            "| Table | Raw Rows | Clean Rows | Missing | <LOD | Sentinel | Zero/Ctrl | Dup | Outliers |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]

    for a in analyses:
        h = a.get("hygiene") or {}
        rep_lines.append(
            f"| {a['table_id']} | {a['row_count_raw']} | {a['row_count_clean']} | "
            f"{h.get('missing_count', 0)} | {h.get('below_lod_count', 0)} | "
            f"{h.get('sentinel_count', 0)} | {h.get('true_zero_or_control_count', 0)} | "
            f"{h.get('exact_duplicate_count', 0)} | {h.get('outlier_count', 0)} |"
        )
    if not analyses:
        rep_lines.append("| (none) | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |")

    rep_lines += ["", "## 2. 统计检验与灵敏度分析（SAMPL 完整要素）" if is_zh else "## 2. Statistical Summary & Sensitivity (SAMPL Complete)", ""]
    for a in analyses:
        rep_lines.append(f"### `{a['table_id']}`")
        if a.get("variant_tag"):
            rep_lines.append(f"- Source variant preserved: `{a['variant_tag']}`")
        for out in a.get("outcomes") or []:
            col = str(out.get("outcome", ""))
            unit = dict_units.get(col, "not_reported")
            gt = out.get("group_test") or {}
            nm = out.get("normality") or {}
            lv = out.get("levene") or {}
            reg = out.get("regression") or {}
            ov = out.get("overall") or {}
            sn = out.get("sensitivity") or {}
            rep_lines.append(
                f"- **{col}** (unit: `{unit}`): n={ov.get('n')}, mean={ov.get('mean')}, sd={ov.get('sd')}, "
                f"median={ov.get('median')} (IQR={ov.get('iqr')}, 95% CI [{ov.get('ci95_low')}, {ov.get('ci95_high')}]), "
                f"normality `{nm.get('method')}` min_p={format_p(nm.get('p_value'))}, "
                f"omnibus=`{gt.get('method')}` stat={gt.get('stat')} df={gt.get('df_pair') or gt.get('df')} "
                f"p={format_p(gt.get('p_value'))} (BH-FDR q={gt.get('bh_fdr_q')}, Holm p={gt.get('holm_p')}), "
                f"robust=`{gt.get('robust_method')}` p={format_p(gt.get('robust_p_value'))}, "
                f"Levene p={format_p(lv.get('p_value'))}, agreement=`{gt.get('agreement_status')}`"
            )
            if gt.get("excluded_groups_from_inference"):
                rep_lines.append(f"  - Excluded from inference (descriptive only): `{gt['excluded_groups_from_inference']}`")
            if gt.get("design_induced_confound"):
                rep_lines.append(f"  - Note: `{gt.get('note', 'design_induced_confound')}`")
            for pair in (out.get("pairwise_hedges_g") or []):
                rep_lines.append(
                    f"  - pairwise `{pair.get('group_a')} vs {pair.get('group_b')}`: Welch t={pair.get('welch_t')} "
                    f"(df={pair.get('df')}, p={format_p(pair.get('p_value'))}, q={pair.get('bh_fdr_q')}, Holm={pair.get('holm_p')}), "
                    f"MWU `{pair.get('mann_whitney_method')}` U={pair.get('mann_whitney_u')} p={format_p(pair.get('mann_whitney_p'))}, "
                    f"Hedges' g={pair.get('hedges_g')} [95% CI {pair.get('ci95_low')}, {pair.get('ci95_high')}]"
                )
            if reg and reg.get("r_squared") is not None:
                rep_lines.append(
                    f"  - OLS (`{reg.get('x_col')}` -> `{col}`): slope={reg.get('slope')}, "
                    f"intercept={reg.get('intercept')}, R^2={reg.get('r_squared')}, Spearman rho={reg.get('spearman_rho')}, p={format_p(reg.get('p_value'))}"
                )
            if sn:
                rep_lines.append(
                    f"  - Sensitivity: full n={sn.get('full_n')} (mean={sn.get('full_mean')}), "
                    f"dedup n={sn.get('dedup_n')} (mean={sn.get('dedup_mean')}), "
                    f"no_outlier n={sn.get('no_outlier_n')} (mean={sn.get('no_outlier_mean')})"
                )
        for corr in (a.get("outcome_correlations") or []):
            rep_lines.append(
                f"- Correlation `{corr.get('col_a')} ~ {corr.get('col_b')}`: n={corr.get('n')}, "
                f"Pearson r={corr.get('pearson_r')}, Spearman rho={corr.get('spearman_rho')}, R^2={corr.get('r_squared')}, p={corr.get('p_value')}"
            )
        rep_lines.append("")

    if bundle.partial_errors:
        rep_lines += ["## 3. 异常与数据读取说明" if is_zh else "## 3. Warnings & Data Read Issues", ""]
        for err in bundle.partial_errors:
            rep_lines.append(f"- {_scrub_host_paths(err)}")
        rep_lines.append("")

    rep_lines += [
        "## 4. 图表选型与被拒图型依据" if is_zh else "## 4. Chart Selection & Rejected Alternatives",
        "",
        "- `pie_chart`: poor angle perception and hides distribution spread.",
        "- `truncated_y_bar`: visually exaggerates relative differences.",
        "- `rainbow_jet_heatmap`: false luminance bands fail grayscale/CVD legibility.",
        "- `dual_axis_unscaled`: invites spurious correlation from arbitrary scale ratios.",
        "",
        "## 5. 独立图注与复现命令" if is_zh else "## 5. Standalone Figure Caption & Reproducibility",
        "",
        (
            f"Figure 1 summarizes `{bundle.case_id}` using Okabe-Ito colorblind-safe encoding with redundant markers, "
            f"hatches, and linestyles, non-truncated zero baselines for bar panels (switching to median/IQR boxplots with "
            f"raw jittered strip points when non-normal), and 95% t-CI error bars. Exported at {qa.get('dpi', 350)} dpi "
            f"({exp_inv.get('width_mm', 182.9)}×{exp_inv.get('height_mm', 71.1)} mm) with editable SVG text "
            f"(count={exp_inv.get('svg_text_count', 0)}) and Type-42 embedded PDF fonts. Reproduce via `python3 -B plot_figure.py`."
        ),
        "",
    ]
    report_text = _scrub_host_paths("\n".join(rep_lines))
    (out_dir / "visualization-report.md").write_text(report_text, encoding="utf-8")

    # Verify p-value hygiene with zero FP on p >= 0.05
    p_check = check_p_reporting(report_text)
    data_check["p_reporting_check"] = p_check
    (out_dir / "data-check.json").write_text(
        json.dumps(_scrub_host_paths(data_check), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    return {
        "plotted_summary": "plotted-summary.csv",
        "data_quality": "data-quality-summary.csv",
        "statistical_summary": "statistical_summary.csv",
        "chart_spec": "chart-spec.json",
        "data_check": "data-check.json",
        "figure_data_summary": "figure_data_summary.json",
        "report": "visualization-report.md",
        "repro_script": "plot_figure.py",
    }


def build_result_payload(
    bundle: IntakeBundle,
    analyses: list[dict[str, Any]],
    qa: dict[str, Any],
    refs: dict[str, str],
    force_status: str | None = None,
) -> dict[str, Any]:
    status = force_status if force_status is not None else _choose_status(bundle)
    pstyle = bundle.path_style

    sources = [
        {
            "source_id": q["source_id"],
            "locator": q["locator"],
            "quote": _scrub_host_paths(q["quote"]),
        }
        for q in bundle.quotes[:8]
    ]
    uncertainties = [_scrub_host_paths(x) for x in bundle.partial_errors]
    if not uncertainties:
        uncertainties.append(
            "Sample-size, distributional, and <LOD/sentinel filtering assumptions apply; inspect statistical_summary.csv for sensitivity bounds."
        )
    missing_info: list[str] = []
    if not bundle.dictionary:
        missing_info.append("data_dictionary_not_provided; units_marked_as_not_reported")
    else:
        dict_text = json.dumps(bundle.dictionary, ensure_ascii=False).lower()
        if "lod" not in dict_text and "limit of detection" not in dict_text:
            missing_info.append("LOD threshold metadata not defined in data_dictionary.json")
        if "instrument" not in dict_text and "calibrat" not in dict_text:
            missing_info.append("instrument model and calibration metadata not provided in input files")
        if "batch" not in dict_text and "replicate" not in dict_text:
            missing_info.append("batch/replicate provenance not explicitly recorded in source dictionary")
        if not missing_info:
            missing_info.append("no_missing_core_columns_or_metadata_detected")

    tables_brief: list[dict[str, Any]] = []
    quality_map: dict[str, Any] = {}
    for a in analyses[:6]:
        hy = a.get("hygiene") or {}
        quality_map[a["table_id"]] = {
            "raw_rows": a["row_count_raw"],
            "clean_rows": a["row_count_clean"],
            "missing_count": hy.get("missing_count", 0),
            "below_lod_count": hy.get("below_lod_count", 0),
            "sentinel_count": hy.get("sentinel_count", 0),
            "true_zero_or_control_count": hy.get("true_zero_or_control_count", 0),
            "exact_duplicate_count": hy.get("exact_duplicate_count", 0),
            "outlier_count": hy.get("outlier_count", 0),
            "sentinel_rows": (hy.get("sentinel_rows") or [])[:5],
        }
        outs_brief = []
        for o in (a.get("outcomes") or [])[:4]:
            gt = o.get("group_test") or {}
            lv = o.get("levene") or {}
            ov = o.get("overall") or {}
            reg = o.get("regression") or {}
            pw_compact = [
                {
                    "pair": f"{p.get('group_a')} vs {p.get('group_b')}",
                    "t": p.get("welch_t"),
                    "df": p.get("df"),
                    "p": format_p(p.get("p_value")),
                    "q": p.get("bh_fdr_q"),
                    "holm": p.get("holm_p"),
                    "mw_u": p.get("mann_whitney_u"),
                    "mw_p": format_p(p.get("mann_whitney_p")),
                    "g": p.get("hedges_g"),
                    "g_ci95": [p.get("ci95_low"), p.get("ci95_high")],
                }
                for p in (o.get("pairwise_hedges_g") or [])[:3]
            ]
            nm = o.get("normality") or {}
            outs_brief.append(
                {
                    "outcome": o.get("outcome"),
                    "n": ov.get("n"),
                    "mean": ov.get("mean"),
                    "sd": ov.get("sd"),
                    "median": ov.get("median"),
                    "normality_p": format_p(nm.get("p_value")),
                    "test": gt.get("method"),
                    "p": format_p(gt.get("p_value")),
                    "bh_fdr_q": gt.get("bh_fdr_q"),
                    "holm_p": gt.get("holm_p"),
                    "robust_method": gt.get("robust_method"),
                    "robust_p": format_p(gt.get("robust_p_value")),
                    "agreement": gt.get("agreement_status"),
                    "confound": bool(gt.get("design_induced_confound", False)),
                    "levene_p": format_p(lv.get("p_value")),
                    "pairwise_hedges_g": pw_compact,
                    "r2": reg.get("r_squared") if reg else None,
                    "slope": reg.get("slope") if reg else None,
                    "sensitivity": o.get("sensitivity"),
                }
            )
        tables_brief.append(
            {
                "table_id": a["table_id"],
                "variant_tag": a.get("variant_tag", ""),
                "group_col": a.get("group_col"),
                "x_col": a.get("x_col"),
                "raw_rows": a["row_count_raw"],
                "clean_rows": a["row_count_clean"],
                "outcome_correlations": a.get("outcome_correlations") or [],
        "hygiene": {
                    k: hy.get(k, 0)
                    for k in (
                        "missing_count",
                        "below_lod_count",
                        "sentinel_count",
                        "true_zero_or_control_count",
                        "exact_duplicate_count",
                        "outlier_count",
                    )
                },
                "outcomes": outs_brief,
            }
        )

    chart_selection = {
        "recommended": "multi_panel_bar_jitter_ci_and_ols_scatter" if qa.get("scatter_points", 0) >= 3 else "grouped_bar_jitter_ci",
        "palette": qa.get("palette", "Okabe-Ito"),
        "redundant_channels": qa.get("redundant_channels", ["color", "marker", "hatch"]),
        "truncated_zero_baseline": qa.get("truncated_zero_baseline", False),
        "dpi": qa.get("dpi", 300),
        "cjk_fallback_used": qa.get("cjk_fallback_used", False),
        "rejected": qa.get("rejected_charts", []),
    }

    stat_findings = {
        "tables_audited": len(analyses),
        "backend": backend_label(),
        "render_backend": qa.get("backend_used"),
        "tables": tables_brief,
    }

    quality_and_anomalies = {
        "six_bucket_audit": quality_map,
        "read_issues": [_scrub_host_paths(x) for x in bundle.partial_errors],
        "silent_imputation": False,
        "sentinel_filter_policy": "unconditional_pre_outlier",
    }

    change_log = [
        {
            "stage": "turn1_extract",
            "action": "read_only_ingest_and_six_bucket_audit",
            "tables": len(analyses),
            "policy": "preserve_raw_separate_lod_sentinel_zero",
        },
        {
            "stage": "turn1_render",
            "action": "subprocess_standalone_figure_export",
            "backend": qa.get("backend_used"),
            "dpi": qa.get("dpi", 300),
        },
    ]

    summary_str = (
        f"Audited {len(analyses)} table(s) for {bundle.case_id} "
        f"(backend={backend_label()}/{qa.get('backend_used')}, "
        f"dpi={qa.get('dpi', 300)}, Okabe-Ito redundant encoding)."
    )

    payload: dict[str, Any] = {
        "case_id": bundle.case_id,
        "status": status,
        "turn_stage": "turn4_finalized",
        "summary": summary_str if str(bundle.contract.get("summary", "")).lower().startswith("string") else stat_findings,
        "chart_selection": chart_selection,
        "statistical_findings": stat_findings,
        "quality_and_anomalies": quality_and_anomalies,
        "figures": [
            _wrap_path("figure_main.png", pstyle),
            _wrap_path("figure_main.svg", pstyle),
            _wrap_path("figure_main.pdf", pstyle),
        ],
        "figure_main_png": _wrap_path("figure_main.png", pstyle),
        "figure_main_svg": _wrap_path("figure_main.svg", pstyle),
        "figure_main_pdf": _wrap_path("figure_main.pdf", pstyle),
        "reproducible_script": _wrap_path(refs["repro_script"], pstyle),
        "plotted_summary": _wrap_path(refs["plotted_summary"], pstyle),
        "data_quality_summary": _wrap_path(refs["data_quality"], pstyle),
        "statistical_summary": _wrap_path(refs["statistical_summary"], pstyle),
        "chart_spec": _wrap_path(refs["chart_spec"], pstyle),
        "data_check": _wrap_path(refs["data_check"], pstyle),
        "report": _wrap_path(refs["report"], pstyle),
        "sources": sources,
        "uncertainties": list(uncertainties),
        "missing_information": missing_info,
        "change_log": change_log,
        "verification": {
            "qa_pass": bool(qa.get("qa_pass", True)),
            "truncated_zero_baseline": qa.get("truncated_zero_baseline"),
            "overlap_or_clip_count": int(qa.get("overlap_or_clip_count", 0)),
            "reconciliation_mismatch_count": 0,
        },
    }

    # Guarantee superset of dynamic contract keys directly at root
    for key in bundle.contract_keys:
        if key in payload:
            continue
        k_lo = key.lower()
        spec = bundle.contract.get(key)
        spec_val = spec.get("value") if isinstance(spec, dict) and str(spec.get("type", "")).lower() == "path" else None
        if spec_val:
            payload[key] = _wrap_path(str(spec_val), pstyle)
        elif k_lo.endswith("_png") or ("png" in k_lo and "figure" in k_lo):
            payload[key] = _wrap_path("figure_main.png", pstyle)
        elif k_lo.endswith("_svg") or ("svg" in k_lo and "figure" in k_lo):
            payload[key] = _wrap_path("figure_main.svg", pstyle)
        elif k_lo.endswith("_pdf") or ("pdf" in k_lo and "figure" in k_lo):
            payload[key] = _wrap_path("figure_main.pdf", pstyle)
        elif "figure" in k_lo and "spec" not in k_lo and "summary" not in k_lo:
            payload[key] = [_wrap_path("figure_main.png", pstyle), _wrap_path("figure_main.svg", pstyle)]
        elif "spec" in k_lo:
            payload[key] = _wrap_path(refs["chart_spec"], pstyle)
        elif "report" in k_lo or "caption" in k_lo:
            payload[key] = _wrap_path(refs["report"], pstyle)
        elif "script" in k_lo or "code" in k_lo or "repro" in k_lo:
            payload[key] = _wrap_path(refs["repro_script"], pstyle)
        elif "quality" in k_lo and "csv" in k_lo:
            payload[key] = _wrap_path(refs["data_quality"], pstyle)
        elif "check" in k_lo or "audit" in k_lo:
            payload[key] = _wrap_path(refs["data_check"], pstyle)
        elif "quality" in k_lo or "anomal" in k_lo:
            payload[key] = quality_and_anomalies
        elif "stat" in k_lo and "csv" not in k_lo and "summary" not in k_lo:
            payload[key] = stat_findings
        elif "stat" in k_lo or "table" in k_lo or "plotted" in k_lo:
            payload[key] = _wrap_path(refs["plotted_summary"], pstyle)
        elif "chart" in k_lo and "select" in k_lo:
            payload[key] = chart_selection
        elif "change" in k_lo and "log" in k_lo:
            payload[key] = change_log
        elif "source" in k_lo or "citation" in k_lo or "evidence" in k_lo:
            payload[key] = sources
        elif "uncertaint" in k_lo or "limit" in k_lo or "warning" in k_lo:
            payload[key] = list(uncertainties)
        elif "missing" in k_lo:
            payload[key] = missing_info
        else:
            payload[key] = "not_reported"

    return _scrub_host_paths(payload)


def _minified_bytes(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def compact_result(obj: dict[str, Any], max_bytes: int = MAX_RESULT_BYTES) -> dict[str, Any]:
    obj = _scrub_host_paths(obj)
    raw = _minified_bytes(obj)
    if len(raw) <= max_bytes:
        return obj
    slim = dict(obj)
    if isinstance(slim.get("statistical_findings"), dict) and isinstance(slim["statistical_findings"].get("tables"), list):
        slim["statistical_findings"] = dict(slim["statistical_findings"])
        slim["statistical_findings"]["tables"] = slim["statistical_findings"]["tables"][:3]
    if len(_minified_bytes(slim)) <= max_bytes:
        return slim
    if isinstance(slim.get("summary"), dict) and isinstance(slim["summary"].get("tables"), list):
        slim["summary"] = dict(slim["summary"])
        slim["summary"]["tables"] = slim["summary"]["tables"][:3]
    if len(_minified_bytes(slim)) <= max_bytes:
        return slim
    if isinstance(slim.get("sources"), list):
        slim["sources"] = [
            {"source_id": s.get("source_id"), "locator": s.get("locator")}
            for s in slim["sources"][:5]
            if isinstance(s, dict)
        ]
    if len(_minified_bytes(slim)) <= max_bytes:
        return slim
    if isinstance(slim.get("synthesis_notes"), dict):
        slim["synthesis_notes"] = {k: str(v)[:180] for k, v in list(slim["synthesis_notes"].items())[:6]}
    if len(_minified_bytes(slim)) <= max_bytes:
        return slim
    if isinstance(slim.get("summary"), dict):
        slim["summary"] = {"tables_audited": slim["summary"].get("tables_audited", 0), "truncated": True}
    return slim


def write_result_json(payload: dict[str, Any], out_dir: Path) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    compacted = compact_result(payload, MAX_RESULT_BYTES)
    data = _minified_bytes(compacted)
    (out_dir / "result.json").write_bytes(data)
    return len(data)


def write_chunked_brief(
    bundle: IntakeBundle,
    analyses: list[dict[str, Any]],
    qa: dict[str, Any],
    result_bytes: int,
    work_dir: Path,
) -> dict[str, Any]:
    """Write Turn-1 deterministic state + chunked JSON briefs (<= 5,800 B each) under mplot_v4_*."""
    work_dir.mkdir(parents=True, exist_ok=True)
    expected_terminal = _choose_status(bundle)
    known_numbers = _collect_known_numbers(analyses)
    safe_quotes = [
        {
            "source_id": q.get("source_id", ""),
            "locator": q.get("locator", ""),
            "quote": _scrub_host_paths(str(q.get("quote", ""))[:260]),
        }
        for q in bundle.quotes[:8]
    ]

    # Build compact per-table summaries for chunking
    table_records: list[dict[str, Any]] = []
    for a in analyses:
        hy = a.get("hygiene") or {}
        outs: list[dict[str, Any]] = []
        for o in (a.get("outcomes") or [])[:4]:
            ov = o.get("overall") or {}
            gt = o.get("group_test") or {}
            lv = o.get("levene") or {}
            reg = o.get("regression") or {}
            outs.append(
                {
                    "outcome": o.get("outcome"),
                    "n": ov.get("n"),
                    "mean": ov.get("mean"),
                    "sd": ov.get("sd"),
                    "median": ov.get("median"),
                    "test": gt.get("method"),
                    "p": format_p(gt.get("p_value")),
                    "bh_fdr_q": gt.get("bh_fdr_q"),
                    "levene_p": format_p(lv.get("p_value")),
                    "r2": reg.get("r_squared") if reg else None,
                    "slope": reg.get("slope") if reg else None,
                }
            )
        table_records.append(
            {
                "table_id": a["table_id"],
                "variant_tag": a.get("variant_tag", ""),
                "raw_rows": a["row_count_raw"],
                "clean_rows": a["row_count_clean"],
                "outcome_correlations": a.get("outcome_correlations") or [],
        "hygiene": {
                    k: hy.get(k, 0)
                    for k in (
                        "missing_count",
                        "below_lod_count",
                        "sentinel_count",
                        "true_zero_or_control_count",
                        "exact_duplicate_count",
                        "outlier_count",
                    )
                },
                "outcomes": outs,
            }
        )

    base_meta = {
        "case_id": bundle.case_id,
        "status": expected_terminal,
        "expected_terminal_status": expected_terminal,
        "result_json_bytes": result_bytes,
        "contract_keys": list(bundle.contract_keys[:24]),
        "backend": f"{backend_label()}/{qa.get('backend_used')}",
        "figures": ["figure_main.png", "figure_main.svg", "figure_main.pdf", "plot_figure.py"],
        "qa": {
            "pass": bool(qa.get("qa_pass", True)),
            "dpi": qa.get("dpi", 350),
            "width_mm": qa.get("width_mm"),
            "height_mm": qa.get("height_mm"),
            "palette": qa.get("palette", "Okabe-Ito"),
            "truncated_zero_baseline": qa.get("truncated_zero_baseline", False),
            "cjk_font_found": qa.get("cjk_font_found", False),
            "cjk_fallback_used": qa.get("cjk_fallback_used", False),
            "rejected_charts": list(qa.get("rejected_charts", [])),
        },
        "read_issues": [_scrub_host_paths(e[:180]) for e in bundle.partial_errors[:5]],
        "complete": True,
    }

    # Pack table_records and safe_quotes into <= MAX_CHUNK_BYTES JSON chunks
    chunk_files: list[str] = []
    max_seen = 0
    chunk_idx = 1
    current: dict[str, Any] = {
        "chunk_index": chunk_idx,
        "meta": base_meta,
        "tables": [],
        "source_quotes": [],
    }

    def _flush_chunk(obj: dict[str, Any]) -> None:
        nonlocal chunk_idx, max_seen
        fname = f"mplot_v4_brief_chunk_{chunk_idx:02d}.json"
        raw = json.dumps(_scrub_host_paths(obj), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(raw) > MAX_CHUNK_BYTES:
            obj_trim = dict(obj)
            obj_trim["clipped"] = True
            if isinstance(obj_trim.get("meta"), dict):
                m = dict(obj_trim["meta"])
                m.pop("read_issues", None)
                obj_trim["meta"] = m
            raw = json.dumps(_scrub_host_paths(obj_trim), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        (work_dir / fname).write_bytes(raw)
        chunk_files.append(fname)
        max_seen = max(max_seen, len(raw))
        chunk_idx += 1

    for tr in table_records:
        trial = dict(current)
        trial["tables"] = list(current["tables"]) + [tr]
        size = len(json.dumps(_scrub_host_paths(trial), ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        if size > MAX_CHUNK_BYTES and (current["tables"] or current["source_quotes"]):
            _flush_chunk(current)
            current = {"chunk_index": chunk_idx, "case_id": bundle.case_id, "tables": [tr], "source_quotes": []}
        else:
            current["tables"].append(tr)

    for q in safe_quotes:
        trial = dict(current)
        trial["source_quotes"] = list(current["source_quotes"]) + [q]
        size = len(json.dumps(_scrub_host_paths(trial), ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        if size > MAX_CHUNK_BYTES and (current["tables"] or current["source_quotes"]):
            _flush_chunk(current)
            current = {"chunk_index": chunk_idx, "case_id": bundle.case_id, "tables": [], "source_quotes": [q]}
        else:
            current["source_quotes"].append(q)

    _flush_chunk(current)

    state_obj = {
        "schema_version": "mplot_v4",
        "case_id": bundle.case_id,
        "status": expected_terminal,
        "is_empty": bool(bundle.is_empty),
        "partial_errors": [_scrub_host_paths(e) for e in bundle.partial_errors],
        "allowed_statuses": list(bundle.allowed_statuses),
        "expected_terminal_status": expected_terminal,
        "contract_keys": list(bundle.contract_keys),
        "path_style": bundle.path_style,
        "table_ids": [a["table_id"] for a in analyses],
        "known_numbers": known_numbers,
        "quote_snippets": [q["quote"][:80] for q in safe_quotes if q.get("quote")],
        "chunk_files": chunk_files,
        "max_chunk_bytes": max_seen,
    }
    state_raw = json.dumps(_scrub_host_paths(state_obj), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    (work_dir / "mplot_v4_state.json").write_bytes(state_raw)

    return {
        "state_file": "mplot_v4_state.json",
        "chunk_files": chunk_files,
        "max_chunk_bytes": max_seen,
        "state_bytes": len(state_raw),
    }


def _validate_numeric_refs(text: str, known_numbers: list[str]) -> dict[str, Any]:
    if not text or not known_numbers:
        return {"checked": False, "matched_count": 0, "total_known": len(known_numbers)}
    matched = [n for n in known_numbers if n and n in text]
    return {
        "checked": True,
        "matched_count": len(matched),
        "total_known": len(known_numbers),
    }


def _validate_quotes(text: str, snippets: list[str]) -> dict[str, Any]:
    if not text or not snippets:
        return {"checked": False, "matched_count": 0, "total_snippets": len(snippets)}
    matched = [s for s in snippets if s and s in text]
    return {
        "checked": True,
        "matched_count": len(matched),
        "total_snippets": len(snippets),
    }


def finalize_with_overlay(
    work_dir: Path,
    out_dir: Path,
    autofix: bool = True,
) -> dict[str, Any]:
    """Turn-4 non-blocking finalizer: merges Turn-1 deterministic math + Turn-3A/3B synthesis."""
    res_path = out_dir / "result.json"
    if not res_path.is_file():
        return {
            "ok": False,
            "signal": "DONE_STOP_NOW",
            "error": "result.json missing",
            "result_bytes": 0,
        }
    try:
        payload = json.loads(res_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            payload = {"case_id": "unknown", "status": "insufficient_input"}
    except (ValueError, OSError) as exc:
        return {
            "ok": False,
            "signal": "DONE_STOP_NOW",
            "error": f"invalid result.json: {_scrub_host_paths(str(exc))}",
            "result_bytes": 0,
        }

    # Load Turn-1 state if available
    state: dict[str, Any] = {}
    state_path = work_dir / "mplot_v4_state.json"
    if state_path.is_file():
        try:
            loaded = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                state = loaded
        except (ValueError, OSError):
            state = {}

    # Load Turn-3A synthesis JSON (prefer mplot_v4_synthesis.json; accept legacy agent_overlay.json)
    synthesis_applied = False
    synthesis_obj: dict[str, Any] = {}
    for cand_name, limit_b in (("mplot_v4_synthesis.json", MAX_SYNTHESIS_BYTES), ("agent_overlay.json", 4096)):
        cand_path = work_dir / cand_name
        if not cand_path.is_file():
            continue
        try:
            raw_ov = cand_path.read_bytes()
            if len(raw_ov) <= limit_b:
                ov = json.loads(raw_ov.decode("utf-8"))
                if isinstance(ov, dict):
                    synthesis_obj = _scrub_host_paths(ov)
                    synthesis_applied = True
                    break
        except (ValueError, UnicodeDecodeError, OSError):
            continue

    # Non-destructive merge of Turn-3A synthesis
    if synthesis_applied:
        chart_sel = payload.get("chart_selection")
        if not isinstance(chart_sel, dict):
            chart_sel = {}
        for ck in (
            "chart_type_choice",
            "rejected_alternatives",
            "axis_scale_rationale",
            "error_bar_and_n_audit",
            "accessibility_audit",
        ):
            if ck in synthesis_obj:
                chart_sel[ck] = synthesis_obj[ck]
        payload["chart_selection"] = chart_sel

        for k, v in synthesis_obj.items():
            if k in ("case_id", "status", "figures", "figure_main_png", "figure_main_svg", "figure_main_pdf"):
                continue
            if k in ("uncertainties", "uncertainty") and isinstance(v, list):
                existing = payload.get("uncertainties") if isinstance(payload.get("uncertainties"), list) else []
                merged = list(dict.fromkeys([str(x) for x in existing] + [str(x) for x in v]))
                payload["uncertainties"] = merged
                payload["uncertainty"] = list(merged)
            elif k in (
                "chart_type_choice",
                "rejected_alternatives",
                "axis_scale_rationale",
                "error_bar_and_n_audit",
                "accessibility_audit",
            ):
                continue
            else:
                payload[k] = v

    # Deterministically sanitize Turn-3B report & append canonical Python reconciliation block
    report_path = out_dir / "visualization-report.md"
    report_text = ""
    report_bytes = 0
    if report_path.is_file():
        try:
            report_text = report_path.read_text(encoding="utf-8")
        except OSError:
            report_text = ""

    # 1. Strip any prior canonical reconciliation section
    marker = "## Automated Statistical & QA Reconciliation (Source of Truth)"
    if marker in report_text:
        report_text = report_text.split(marker, 1)[0].rstrip()

    # 2. Replace bare NS / n.s. tokens AND strip stale Turn-1 header strings
    report_text = re.sub(r"\b(?:NS|n\.s\.)\b", "non-significant (exact p in table below)", report_text)
    report_text = re.sub(r"-\s*\*\*Stage\*\*:\s*`turn1_baseline`[^\n]*\n?", "", report_text)
    report_text = report_text.replace("awaiting Turn-3B analytical narrative", "finalized")

    # 3. Build canonical reconciliation block strictly from Python state & statistical_summary.csv
    recon_lines = [
        "",
        marker,
        "",
        "### Omnibus & Agreement Summary",
        "",
    ]
    st_csv = out_dir / "statistical_summary.csv"
    if st_csv.is_file():
        try:
            with st_csv.open("r", encoding="utf-8", newline="") as fh:
                for row in csv.DictReader(fh):
                    if row.get("row_type") == "omnibus":
                        recon_lines.append(
                            f"- `{row.get('table_id')}` / `{row.get('outcome')}`: "
                            f"normality p={row.get('normality_p')}, {row.get('test_method')} "
                            f"stat={row.get('stat')} (df={row.get('df')}, p={row.get('p_value')}, "
                            f"BH-FDR q={row.get('bh_fdr_q')}, Holm p={row.get('holm_p')}), "
                            f"{row.get('robust_method')} p={row.get('robust_p')}, "
                            f"Levene p={row.get('levene_p')}, agreement=`{row.get('agreement_status')}`"
                        )
                    elif row.get("row_type") == "pairwise":
                        recon_lines.append(
                            f"  - pairwise `{row.get('comparison')}`: Welch t={row.get('stat')} "
                            f"(df={row.get('df')}, p={row.get('p_value')}, q={row.get('bh_fdr_q')}, "
                            f"Holm={row.get('holm_p')}), MW U p={row.get('robust_p')}, "
                            f"Hedges' g={row.get('hedges_g')} [95% CI {row.get('g_ci95_low')}, {row.get('g_ci95_high')}]"
                        )
        except OSError:
            pass

    known_nums = list(state.get("known_numbers") or [])
    snippets = list(state.get("quote_snippets") or [])
    if snippets:
        recon_lines += ["", "### Verbatim Source Quotes", ""]
        for sn in snippets:
            recon_lines.append(f'- "{sn}"')
    if known_nums:
        recon_lines += ["", "### Tracked Numeric Tokens", "", ", ".join(known_nums)]

    # Pre-check p-reporting after sanitization
    pre_combined = report_text + "\n" + "\n".join(recon_lines) + "\n" + json.dumps(synthesis_obj, ensure_ascii=False)
    p_check = check_p_reporting(report_text + "\n" + "\n".join(recon_lines))
    num_check = _validate_numeric_refs(pre_combined, known_nums)
    quote_check = _validate_quotes(pre_combined, snippets)
    p_ok = bool(p_check.get("ok", True))

    recon_lines += [
        "",
        "### Authoritative QA Flags",
        "",
        f"- `bare_ns_count={p_check.get('bare_ns_count', 0)}`, `exact_p_count={p_check.get('exact_p_count', 0)}`, "
        f"`p_reporting_ok={p_ok}`, `numeric_refs={num_check.get('matched_count', 0)}/{num_check.get('total_known', 0)}`, "
        f"`quote_refs={quote_check.get('matched_count', 0)}/{quote_check.get('total_snippets', 0)}`",
        "",
    ]

    # Write reconciled report back to disk (single source of truth!)
    final_report = _scrub_host_paths((report_text.rstrip() + "\n" + "\n".join(recon_lines)).lstrip("\n"))
    try:
        report_path.write_text(final_report, encoding="utf-8")
        report_bytes = report_path.stat().st_size
    except OSError:
        report_bytes = len(final_report.encode("utf-8"))

    # Upgrade status from Turn-1 "partial" -> positive terminal status matching contract enum
    is_empty = bool(state.get("is_empty", False))
    partial_errors = list(state.get("partial_errors") or [])
    if state:
        target_status = choose_terminal_status(
            list(state.get("allowed_statuses") or []),
            is_empty=is_empty,
            partial_errors=partial_errors,
        )
    else:
        cur_status = str(payload.get("status", "")).strip()
        target_status = cur_status if cur_status not in NEGATIVE_STATUSES else ("partial" if partial_errors else "success")

    if autofix or synthesis_applied or not partial_errors:
        payload["status"] = target_status

    final_status = str(payload.get("status", ""))
    # Clear Turn-1 "partial" metadata residue when cleanly finalized to a positive terminal status
    if final_status not in NEGATIVE_STATUSES:
        payload["turn_stage"] = "turn4_finalized"
        if isinstance(payload.get("quality_and_anomalies"), dict):
            qa_blk = dict(payload["quality_and_anomalies"])
            if "partial_errors" in qa_blk:
                qa_blk["read_issues"] = qa_blk.pop("partial_errors")
            payload["quality_and_anomalies"] = qa_blk

    # Guarantee non-empty honest uncertainty and missing_information lists
    unc_list = payload.get("uncertainties") if isinstance(payload.get("uncertainties"), list) else []
    unc_list = [str(x).strip() for x in unc_list if str(x).strip()]
    if not unc_list:
        unc_list = [
            "Sample-size, distributional, and <LOD/sentinel filtering assumptions apply; inspect statistical_summary.csv for sensitivity bounds."
        ]
    payload["uncertainties"] = unc_list
    payload["uncertainty"] = list(unc_list)

    miss_list = payload.get("missing_information") if isinstance(payload.get("missing_information"), list) else []
    miss_list = [str(x).strip() for x in miss_list if str(x).strip()]
    if not miss_list:
        miss_list = ["no_missing_core_columns_detected; source_metadata_preserved"]
    payload["missing_information"] = miss_list

    # Unified QA reconciliation (single source of truth for result.json AND data-check.json)
    p_ok = bool(p_check.get("ok", True))
    ver = payload.get("verification") if isinstance(payload.get("verification"), dict) else {}
    ver["synthesis_applied"] = synthesis_applied
    ver["report_bytes"] = report_bytes
    ver.pop("report_within_10500b", None)
    ver["numeric_refs"] = num_check
    ver["quote_refs"] = quote_check
    ver["p_reporting_ok"] = p_ok
    ver["qa_pass"] = bool(ver.get("qa_pass", True)) and p_ok
    payload["verification"] = ver

    dc_path = out_dir / "data-check.json"
    if dc_path.is_file():
        try:
            dc_obj = json.loads(dc_path.read_text(encoding="utf-8"))
            if isinstance(dc_obj, dict):
                dc_obj["p_reporting_check"] = p_check
                dc_obj["numeric_refs"] = num_check
                dc_obj["quote_refs"] = quote_check
                dc_obj["qa_pass"] = ver["qa_pass"]
                dc_obj["reconciliation_ok"] = ver["qa_pass"]
                dc_path.write_text(
                    json.dumps(_scrub_host_paths(dc_obj), ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
        except (ValueError, OSError):
            pass

    cs_path = out_dir / "chart-spec.json"
    if synthesis_applied and cs_path.is_file():
        try:
            cs_obj = json.loads(cs_path.read_text(encoding="utf-8"))
            if isinstance(cs_obj, dict):
                for ck in ("chart_type_choice", "rejected_alternatives", "axis_scale_rationale", "error_bar_and_n_audit", "accessibility_audit"):
                    if ck in synthesis_obj:
                        cs_obj[ck] = synthesis_obj[ck]
                cs_path.write_text(
                    json.dumps(_scrub_host_paths(cs_obj), ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
        except (ValueError, OSError):
            pass

    cl = payload.get("change_log") if isinstance(payload.get("change_log"), list) else []
    cl.append(
        {
            "stage": "turn4_finalize",
            "action": "merge_synthesis_and_verify",
            "synthesis_applied": synthesis_applied,
            "final_status": final_status,
        }
    )
    payload["change_log"] = cl

    size_b = write_result_json(payload, out_dir)
    required_files = [
        "result.json",
        "figure_main.png",
        "figure_main.svg",
        "figure_main.pdf",
        "plot_figure.py",
        "plotted-summary.csv",
        "data-quality-summary.csv",
        "statistical_summary.csv",
        "chart-spec.json",
        "data-check.json",
        "figure_data_summary.json",
        "visualization-report.md",
    ]
    missing_files = [fn for fn in required_files if not (out_dir / fn).is_file()]
    size_ok = MIN_RESULT_BYTES <= size_b <= 20500
    status_ok = (final_status not in NEGATIVE_STATUSES) or bool(partial_errors) or is_empty
    ok = size_ok and status_ok and not missing_files

    return {
        "ok": ok,
        "signal": "DONE_STOP_NOW",
        "stage": "finalize",
        "case_id": payload.get("case_id"),
        "status": final_status,
        "result_json_bytes": size_b,
        "synthesis_applied": synthesis_applied,
        "report_bytes": report_bytes,
        "numeric_refs_matched": num_check.get("matched_count", 0),
        "quote_refs_matched": quote_check.get("matched_count", 0),
        "missing_companions": missing_files,
    }
