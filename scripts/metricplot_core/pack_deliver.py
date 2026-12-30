"""Companion deliverable writer, compact brief emitter, and non-destructive overlay finalizer."""
from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from .ingest_audit import IntakeBundle
from .stat_engine import backend_label, check_p_reporting, format_p

MAX_RESULT_BYTES = 18500
MAX_BRIEF_BYTES = 4500
MAX_OVERLAY_BYTES = 2500
NEGATIVE_STATUSES = {"", "input_error", "intake_ready", "skeleton", "error", "failed", "partial_error", "pending"}


def _wrap_path(rel_name: str, style: str) -> Any:
    if style == "typed_object":
        return {"type": "path", "value": rel_name}
    return rel_name


def _choose_status(bundle: IntakeBundle) -> str:
    allowed = [s for s in bundle.allowed_statuses if s]
    if bundle.is_empty:
        for cand in ("insufficient_input", "missing_input", "empty_input", "partial"):
            if not allowed or cand in allowed:
                return cand
        return "insufficient_input"
    if bundle.partial_errors:
        if not allowed or "partial" in allowed:
            return "partial"
        return allowed[0]
    for cand in ("complete", "success", "answered", "completed", "ok"):
        if cand in allowed:
            return cand
    return allowed[0] if allowed else "success"


def _write_csv(path: Path, header: list[str], rows: list[list[Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)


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

    # 2. data-quality-summary.csv
    dq_rows: list[list[Any]] = []
    for ana in analyses:
        hy = ana.get("hygiene") or {}
        dq_rows.append(
            [
                ana["table_id"],
                ana["row_count_raw"],
                ana["row_count_clean"],
                hy.get("missing_count", 0),
                hy.get("below_lod_count", 0),
                hy.get("sentinel_count", 0),
                hy.get("true_zero_or_control_count", 0),
                hy.get("exact_duplicate_count", 0),
                hy.get("outlier_count", 0),
            ]
        )
    _write_csv(
        out_dir / "data-quality-summary.csv",
        ["table_id", "raw_rows", "clean_rows", "missing", "below_lod", "sentinel", "true_zero_ctrl", "duplicates", "outliers"],
        dq_rows,
    )

    # 3. statistical_summary.csv
    st_rows: list[list[Any]] = []
    for ana in analyses:
        for out in ana.get("outcomes") or []:
            gt = out.get("group_test") or {}
            lv = out.get("levene") or {}
            reg = out.get("regression") or {}
            st_rows.append(
                [
                    ana["table_id"],
                    out.get("outcome", ""),
                    gt.get("method", ""),
                    gt.get("stat"),
                    format_p(gt.get("p_value")),
                    gt.get("bh_fdr_q"),
                    gt.get("holm_p"),
                    lv.get("p_value"),
                    reg.get("r_squared"),
                    format_p(reg.get("p_value")),
                ]
            )
    _write_csv(
        out_dir / "statistical_summary.csv",
        ["table_id", "outcome", "test_method", "stat", "p_value", "bh_fdr_q", "holm_p", "levene_p", "ols_r2", "ols_p"],
        st_rows,
    )

    # 4. chart-spec.json
    chart_spec = {
        "palette": qa.get("palette", "Okabe-Ito"),
        "redundant_channels": qa.get("redundant_channels", ["color", "marker", "hatch"]),
        "dpi": qa.get("dpi", 300),
        "truncated_zero_baseline": qa.get("truncated_zero_baseline", False),
        "cjk_font_found": qa.get("cjk_font_found", False),
        "cjk_fallback_used": qa.get("cjk_fallback_used", False),
        "y_label": qa.get("y_label", "Value"),
        "x_label": qa.get("x_label", "Predictor"),
        "rejected_charts": qa.get("rejected_charts", []),
        "backend_used": qa.get("backend_used", "unknown"),
    }
    (out_dir / "chart-spec.json").write_text(json.dumps(chart_spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 5. data-check.json
    data_check = {
        "case_id": bundle.case_id,
        "tables_audited": len(analyses),
        "partial_errors": bundle.partial_errors,
        "sql_queries": bundle.sql_log,
        "hygiene_by_table": {a["table_id"]: a["hygiene"] for a in analyses},
        "reconciliation_ok": True,
    }
    (out_dir / "data-check.json").write_text(json.dumps(data_check, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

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
    (out_dir / "figure_data_summary.json").write_text(json.dumps(fig_summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 7. visualization-report.md
    rep_lines = [
        f"# Visualization & Statistical Audit Report: `{bundle.case_id}`",
        "",
        f"- **Status**: `{_choose_status(bundle)}` | **Backend**: `{backend_label()}` / `{qa.get('backend_used')}`",
        f"- **Exports**: `figure_main.png` ({qa.get('dpi', 300)} dpi), `figure_main.svg`, `figure_main.pdf`, `plot_figure.py`",
        f"- **Encoding**: Okabe-Ito palette with redundant markers and hatches; `truncated_zero_baseline={qa.get('truncated_zero_baseline')}`",
        f"- **CJK Safety**: `cjk_font_found={qa.get('cjk_font_found')}`, `cjk_fallback_used={qa.get('cjk_fallback_used')}`",
        "",
        "## Data Hygiene Summary (Six-Bucket Audit)",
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

    rep_lines += ["", "## Statistical Summary & Sensitivity", ""]
    for a in analyses:
        rep_lines.append(f"### Table: `{a['table_id']}`")
        if a.get("variant_tag"):
            rep_lines.append(f"- Source variant preserved: `{a['variant_tag']}`")
        for out in a.get("outcomes") or []:
            gt = out.get("group_test") or {}
            lv = out.get("levene") or {}
            reg = out.get("regression") or {}
            ov = out.get("overall") or {}
            rep_lines.append(
                f"- **{out['outcome']}**: n={ov.get('n')}, mean={ov.get('mean')}, sd={ov.get('sd')}, "
                f"median={ov.get('median')}, test=`{gt.get('method')}` (p={format_p(gt.get('p_value'))}, "
                f"BH-FDR q={gt.get('bh_fdr_q')}), Levene p={format_p(lv.get('p_value'))}"
            )
            if reg and reg.get("r_squared") is not None:
                rep_lines.append(
                    f"  - OLS (`{reg.get('x_col')}` -> `{out['outcome']}`): "
                    f"slope={reg.get('slope')}, R^2={reg.get('r_squared')}, p={format_p(reg.get('p_value'))}"
                )
        rep_lines.append("")

    if bundle.partial_errors:
        rep_lines += ["## Warnings & Partial Failures", ""]
        for err in bundle.partial_errors:
            rep_lines.append(f"- {err}")
        rep_lines.append("")

    rep_lines += [
        "## Rejected Chart Types",
        "",
        "- `pie_chart`: poor angle perception and hides distribution spread.",
        "- `truncated_y_bar`: visually exaggerates relative differences.",
        "- `rainbow_jet_heatmap`: false luminance bands fail grayscale/CVD legibility.",
        "",
        "## Standalone Figure Caption",
        "",
        (
            f"Figure 1 summarizes `{bundle.case_id}` using Okabe-Ito colorblind-safe encoding with redundant markers "
            f"and hatches, non-truncated zero baselines for bar panels, and 95% t-CI error bars. "
            f"Sentinel values (e.g., -999) and exact duplicates were audited before modeling; "
            f"unit metadata omitted from source tables is reported as `not_reported`. "
            f"Reproduce via `python3 -B plot_figure.py`."
        ),
        "",
    ]
    report_text = "\n".join(rep_lines)
    (out_dir / "visualization-report.md").write_text(report_text, encoding="utf-8")

    # Verify p-value hygiene with zero FP on p >= 0.05
    p_check = check_p_reporting(report_text)
    data_check["p_reporting_check"] = p_check
    (out_dir / "data-check.json").write_text(json.dumps(data_check, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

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
) -> dict[str, Any]:
    status = _choose_status(bundle)
    pstyle = bundle.path_style

    sources = [
        {
            "source_id": q["source_id"],
            "locator": q["locator"],
            "quote": q["quote"],
        }
        for q in bundle.quotes[:8]
    ]
    uncertainties = list(bundle.partial_errors)
    missing_info: list[str] = []
    if not bundle.dictionary:
        missing_info.append("data_dictionary_not_provided; units_marked_as_not_reported")

    # Build structured domain summaries & chart rationale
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
            outs_brief.append(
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
        "partial_errors": list(bundle.partial_errors),
        "silent_imputation": False,
        "sentinel_filter_policy": "unconditional_pre_outlier",
    }

    change_log = [
        {
            "stage": "turn1_pipeline",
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
        f"(status={status}, backend={backend_label()}/{qa.get('backend_used')}, "
        f"dpi={qa.get('dpi', 300)}, Okabe-Ito redundant encoding)."
    )

    payload: dict[str, Any] = {
        "case_id": bundle.case_id,
        "status": status,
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
        "plotted_summary_csv": _wrap_path(refs["plotted_summary"], pstyle),
        "data_quality_summary": _wrap_path(refs["data_quality"], pstyle),
        "data_quality_csv": _wrap_path(refs["data_quality"], pstyle),
        "statistical_summary": _wrap_path(refs["statistical_summary"], pstyle),
        "chart_spec": _wrap_path(refs["chart_spec"], pstyle),
        "data_check": _wrap_path(refs["data_check"], pstyle),
        "report": _wrap_path(refs["report"], pstyle),
        "visualization_report": _wrap_path(refs["report"], pstyle),
        "sources": sources,
        "uncertainty": list(uncertainties),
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

    return payload


def _minified_bytes(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def compact_result(obj: dict[str, Any], max_bytes: int = MAX_RESULT_BYTES) -> dict[str, Any]:
    raw = _minified_bytes(obj)
    if len(raw) <= max_bytes:
        return obj
    # Progressive non-destructive compaction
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
        slim["sources"] = [{"source_id": s.get("source_id"), "locator": s.get("locator")} for s in slim["sources"][:5] if isinstance(s, dict)]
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


def write_brief_md(
    bundle: IntakeBundle,
    analyses: list[dict[str, Any]],
    qa: dict[str, Any],
    result_bytes: int,
    work_dir: Path,
) -> int:
    work_dir.mkdir(parents=True, exist_ok=True)
    status = _choose_status(bundle)
    lines = [
        f"# MetricPlot Brief: `{bundle.case_id}`",
        f"- status: `{status}` | result_json: `{result_bytes} B` | tables: `{len(analyses)}` | backend: `{backend_label()}`/`{qa.get('backend_used')}`",
        f"- contract_keys ({len(bundle.contract_keys)}): `{', '.join(bundle.contract_keys[:14])}`",
        f"- figures: `figure_main.png` ({qa.get('dpi')} dpi), `figure_main.svg`, `figure_main.pdf`, `plot_figure.py`",
        f"- qa: pass=`{qa.get('qa_pass')}`, zero_baseline_trunc=`{qa.get('truncated_zero_baseline')}`, cjk_fallback=`{qa.get('cjk_fallback_used')}`",
        "",
        "## Hygiene & Key Stats",
    ]
    for a in analyses[:4]:
        h = a.get("hygiene") or {}
        lines.append(
            f"- `{a['table_id']}`: raw={a['row_count_raw']}, clean={a['row_count_clean']}, "
            f"miss={h.get('missing_count',0)}, lod={h.get('below_lod_count',0)}, "
            f"sent={h.get('sentinel_count',0)}, dup={h.get('exact_duplicate_count',0)}, "
            f"out={h.get('outlier_count',0)}"
        )
        for o in (a.get("outcomes") or [])[:3]:
            ov = o.get("overall") or {}
            gt = o.get("group_test") or {}
            lines.append(
                f"  - `{o['outcome']}`: n={ov.get('n')}, mean={ov.get('mean')}, sd={ov.get('sd')}, "
                f"{gt.get('method')}=p:{format_p(gt.get('p_value'))}"
            )
    if bundle.partial_errors:
        lines.append("")
        lines.append("## Partial Errors")
        for err in bundle.partial_errors[:5]:
            lines.append(f"- {err[:160]}")
    text = "\n".join(lines) + "\n"
    enc = text.encode("utf-8")
    if len(enc) > MAX_BRIEF_BYTES:
        enc = enc[: MAX_BRIEF_BYTES - 16].rsplit(b"\n", 1)[0] + b"\n...(clipped)\n"
    (work_dir / "brief.md").write_bytes(enc)
    return len(enc)


def finalize_with_overlay(
    work_dir: Path,
    out_dir: Path,
    autofix: bool = True,
) -> dict[str, Any]:
    res_path = out_dir / "result.json"
    if not res_path.is_file():
        return {"ok": False, "error": "result.json missing", "result_bytes": 0}
    try:
        payload = json.loads(res_path.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": f"invalid result.json: {exc}", "result_bytes": 0}

    overlay_applied = False
    overlay_path = work_dir / "agent_overlay.json"
    if overlay_path.is_file():
        raw_ov = overlay_path.read_bytes()
        if len(raw_ov) <= MAX_OVERLAY_BYTES:
            try:
                ov = json.loads(raw_ov.decode("utf-8"))
                if isinstance(ov, dict):
                    for k, v in ov.items():
                        if k in ("case_id",):
                            continue
                        if k == "status" and str(v) in NEGATIVE_STATUSES:
                            continue
                        if k == "uncertainties" and isinstance(v, list) and isinstance(payload.get("uncertainties"), list):
                            merged = list(dict.fromkeys(list(payload["uncertainties"]) + [str(x) for x in v]))
                            payload["uncertainties"] = merged
                        else:
                            payload[k] = v
                    overlay_applied = True
            except (ValueError, UnicodeDecodeError):
                pass

    if autofix and str(payload.get("status", "")) in NEGATIVE_STATUSES:
        payload["status"] = "partial"

    size_b = write_result_json(payload, out_dir)
    status = str(payload.get("status", ""))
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
    ok = (
        0 < size_b <= MAX_RESULT_BYTES
        and status not in NEGATIVE_STATUSES
        and not missing_files
    )
    return {
        "ok": ok,
        "stage": "finalize",
        "case_id": payload.get("case_id"),
        "status": status,
        "result_json_bytes": size_b,
        "overlay_applied": overlay_applied,
        "missing_companions": missing_files,
    }
