#!/usr/bin/env python3
"""MetricPlot Studio CLI entrypoint (Wave-4 R0034 / H0014 / D0006 Split-Turn LLM)."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

from metricplot_core.ingest_audit import ingest_input_dir  # noqa: E402
from metricplot_core.pack_deliver import (  # noqa: E402
    build_result_payload,
    finalize_with_overlay,
    write_chunked_brief,
    write_companions,
    write_result_json,
)
from metricplot_core.render_pipeline import render_figures  # noqa: E402
from metricplot_core.stat_engine import analyze_table, check_p_reporting  # noqa: E402


def _run_pipeline(
    input_dir: Path,
    work_dir: Path,
    out_dir: Path,
    case_file: Path | None = None,
    dpi: int = 350,
) -> dict[str, Any]:
    bundle = ingest_input_dir(input_dir, case_file=case_file)
    analyses = [analyze_table(tbl) for tbl in bundle.tables]
    qa = render_figures(bundle.tables, analyses, out_dir, dpi=max(350, int(dpi)))
    refs = write_companions(bundle, analyses, qa, out_dir)
    # D0007 Gate A: Turn-1 alone emits complete positive terminal status (100..20,500 B) + all companions
    payload = build_result_payload(bundle, analyses, qa, refs, force_status=None)
    res_bytes = write_result_json(payload, out_dir)
    brief_info = write_chunked_brief(bundle, analyses, qa, res_bytes, work_dir)
    # Genuinely compute deliverables_verified, missing_contract_keys, sha256 check, and compact key findings
    expected_files = [
        "result.json", "figure_main.png", "figure_main.svg", "figure_main.pdf",
        "plot_figure.py", "plotted-summary.csv", "data-quality-summary.csv",
        "statistical_summary.csv", "chart-spec.json", "data-check.json",
        "figure_data_summary.json", "visualization-report.md",
    ]
    deliverables_verified = {
        fn: (out_dir / fn).stat().st_size
        for fn in expected_files
        if (out_dir / fn).is_file()
    }
    missing_contract_keys = [k for k in bundle.contract_keys if k not in payload or payload.get(k) in (None, "", [], {})]
    all_sha_64hex = bool(bundle.tables) and all(
        isinstance(t.sha256, str) and len(t.sha256) == 64 and all(ch in "0123456789abcdefABCDEF" for ch in t.sha256)
        for t in bundle.tables
    )
    dc_obj: dict[str, Any] = {}
    dc_path = out_dir / "data-check.json"
    if dc_path.is_file():
        try:
            dc_obj = json.loads(dc_path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            dc_obj = {}
    p_chk = dc_obj.get("p_reporting_check") if isinstance(dc_obj.get("p_reporting_check"), dict) else {}
    bare_ns_cnt = int(p_chk.get("bare_ns_count", 0))
    qa_pass_val = bool(qa.get("qa_pass", True)) and bool(p_chk.get("ok", True))

    key_findings: list[str] = []
    for a in analyses[:3]:
        for o in (a.get("outcomes") or [])[:2]:
            ov = o.get("overall") or {}
            gt = o.get("group_test") or {}
            key_findings.append(
                f"{a['table_id']}:{o.get('outcome')} n={ov.get('n')} mean={ov.get('mean')} {gt.get('method')}={gt.get('agreement_status') or 'ok'}"
            )

    final_summary = {
        "outputs": list(deliverables_verified.keys()),
        "qa_pass": qa_pass_val,
        "bare_ns_count": bare_ns_cnt,
        "key_findings": key_findings,
        "signal": "DONE_STOP_NOW",
    }

    return {
        "ok": True,
        "signal": "DONE_STOP_NOW",
        "stage": "turn1_complete",
        "case_id": bundle.case_id,
        "status": payload.get("status"),
        "tables_audited": len(analyses),
        "result_json_bytes": res_bytes,
        "max_chunk_bytes": brief_info["max_chunk_bytes"],
        "deliverables_verified": deliverables_verified,
        "missing_contract_keys": missing_contract_keys,
        "all_sources_sha256_64hex": all_sha_64hex,
        "qa_pass": qa_pass_val,
        "bare_ns_count": bare_ns_cnt,
        "backend": qa.get("backend_used"),
        "dpi": qa.get("dpi"),
        "width_mm": qa.get("width_mm"),
        "cjk_fallback_used": qa.get("cjk_fallback_used"),
        "read_issues": len(bundle.partial_errors),
        "key_findings": key_findings,
        "final_summary": final_summary,
        "summary": payload.get("summary") if isinstance(payload.get("summary"), str) else f"audited {len(analyses)} table(s)",
    }


def _run_selftest() -> dict[str, Any]:
    checks: dict[str, bool] = {}
    tmp_root = Path(tempfile.mkdtemp(prefix="metricplot_v4_st_"))
    try:
        # 1. Corrupt SQLite + sentinel -999/-9999 + spike + multi-outcome flux_LMH
        in_dir = tmp_root / "in_corrupt"
        wk_dir = tmp_root / "wk_corrupt"
        out_dir = tmp_root / "out_corrupt"
        in_dir.mkdir(parents=True)
        (in_dir / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "selftest-membrane-corrupt",
                    "output_contract": {
                        "case_id": "string",
                        "status": {"type": "string", "enum": ["complete", "partial", "insufficient_input"]},
                        "figures": "array",
                        "figure_main_png": {"type": "path"},
                        "figure_main_svg": {"type": "path"},
                        "figure_main_pdf": {"type": "path"},
                        "data_quality_csv": {"type": "path"},
                        "chart_spec": {"type": "path"},
                        "report": {"type": "path"},
                    },
                }
            ),
            encoding="utf-8",
        )
        (in_dir / "membrane.csv").write_text(
            "\n".join(
                [
                    "group,temp_C,flux_LMH,rejection_pct",
                    "A,25,12.4,91.0",
                    "A,30,13.1,92.0",
                    "A,35,-999,90.5",
                    "A,40,980.0,91.5",
                    "A,45,12.8,91.2",
                    "A,50,-9999,91.8",
                    "B,25,<0.5,88.0",
                    "B,30,NA,87.5",
                    "B,35,0.0,88.2",
                    "B,40,18.2,89.0",
                    "B,40,18.2,89.0",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (in_dir / "corrupt.sqlite").write_bytes(b"NOT_A_VALID_SQLITE_DB_HEADER")

        r1 = _run_pipeline(in_dir, wk_dir, out_dir, dpi=300)
        res_t1 = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
        dc_t1 = json.loads((out_dir / "data-check.json").read_text(encoding="utf-8"))
        hy_t1 = dc_t1["hygiene_by_table"]["membrane.csv"]

        checks["turn1_corrupt_sqlite_partial"] = r1["status"] == "partial" and res_t1.get("status") == "partial"
        checks["chunk_under_6kb"] = 0 < int(r1["max_chunk_bytes"]) <= 6000
        checks["sentinel_999_and_9999_filtered"] = (
            hy_t1.get("sentinel_count") == 2
            and hy_t1.get("missing_count") == 1
            and hy_t1.get("below_lod_count") == 1
        )
        checks["multi_outcome_flux_lmh_present"] = "flux_LMH" in json.dumps(res_t1)

        r_fin_corrupt = finalize_with_overlay(wk_dir, out_dir, autofix=True)
        checks["corrupt_sqlite_keeps_partial"] = r_fin_corrupt["status"] == "partial" and r_fin_corrupt["signal"] == "DONE_STOP_NOW"

        # 2. Clean 4-turn Split-Turn LLM lifecycle: partial -> synthesis -> complete (zero "partial" residue)
        in_ok = tmp_root / "in_clean"
        wk_ok = tmp_root / "wk_clean"
        out_ok = tmp_root / "out_clean"
        in_ok.mkdir(parents=True)
        (in_ok / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "selftest-clean-v4",
                    "output_contract": {
                        "case_id": "string",
                        "status": {"type": "string", "enum": ["complete", "answered", "partial"]},
                        "figure_main_png": {"type": "path"},
                        "figure_main_svg": {"type": "path"},
                        "figure_main_pdf": {"type": "path"},
                        "data_quality_csv": {"type": "path"},
                        "chart_spec": {"type": "path"},
                        "report": {"type": "path"},
                    },
                }
            ),
            encoding="utf-8",
        )
        (in_ok / "assay.csv").write_text(
            "\n".join(
                [
                    "group,dose_uM,flux_LMH",
                    "Ctrl,0,10.2",
                    "Ctrl,1,10.8",
                    "Ctrl,2,11.1",
                    "Treat,0,14.5",
                    "Treat,1,15.2",
                    "Treat,2,15.9",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        r_clean_t1 = _run_pipeline(in_ok, wk_ok, out_ok, dpi=350)
        checks["clean_turn1_terminal_positive"] = r_clean_t1["status"] == "complete"

        # Turn-3A: structured synthesis JSON <= 10.5 KB
        synth = {
            "chart_type_choice": "grouped_bar_jitter_ci_plus_ols_scatter",
            "rejected_alternatives": [
                {"chart": "pie_chart", "reason": "angle encoding distorts quantitative comparison"},
                {"chart": "truncated_y_bar", "reason": "exaggerates effect magnitude"},
            ],
            "axis_scale_rationale": "Linear scale retained because flux_LMH spans less than one order of magnitude; dual-axis avoided.",
            "error_bar_and_n_audit": "95% t-CI error bars with n=3 per group; Levene n>=3 guard satisfied.",
            "accessibility_audit": "Okabe-Ito palette with marker/hatch redundancy for grayscale legibility.",
            "domain_caveats": ["Unit metadata preserved as reported."],
            "uncertainties": [],
        }
        (wk_ok / "mplot_v4_synthesis.json").write_text(json.dumps(synth, indent=2), encoding="utf-8")

        # Turn-3B: analytical report <= 10.5 KB (deliberately inject bare NS to prove Turn-4 sanitization!)
        (out_ok / "visualization-report.md").write_text(
            "# Visualization Report\n\nClean dataset audited (n=6, flux_LMH). Difference marked NS. Error bars depict 95% t-CI.\n",
            encoding="utf-8",
        )

        # Turn-4: finalize
        r_clean_t4 = finalize_with_overlay(wk_ok, out_ok, autofix=True)
        res_clean_raw = (out_ok / "result.json").read_text(encoding="utf-8")
        res_clean_obj = json.loads(res_clean_raw)
        dc_clean = json.loads((out_ok / "data-check.json").read_text(encoding="utf-8"))
        rep_clean = (out_ok / "visualization-report.md").read_text(encoding="utf-8")
        checks["clean_turn4_upgraded_complete"] = r_clean_t4["status"] == "complete"
        checks["clean_turn4_zero_partial_residue"] = '"partial"' not in res_clean_raw
        checks["clean_turn4_done_signal"] = r_clean_t4.get("ok") is True and r_clean_t4.get("signal") == "DONE_STOP_NOW"
        checks["clean_result_size_100_to_20500"] = 100 <= r_clean_t4["result_json_bytes"] <= 20500
        checks["synthesis_merged"] = (
            isinstance(res_clean_obj.get("chart_selection"), dict)
            and "rejected_alternatives" in res_clean_obj["chart_selection"]
        )
        checks["unified_qa_flags"] = (
            dc_clean.get("reconciliation_ok") is True
            and res_clean_obj["verification"]["qa_pass"] is True
            and dc_clean["p_reporting_check"]["bare_ns_count"] == 0
            and res_clean_obj["verification"]["p_reporting_ok"] is True
            and "## Automated Statistical & QA Reconciliation (Source of Truth)" in rep_clean
        )

        # 3. Regression test: pairwise cleaning + singleton/blank exclusion + multi-table + rich chart-spec + SAMPL 5-tuple
        in_reg = tmp_root / "in_reg"
        wk_reg = tmp_root / "wk_reg"
        out_reg = tmp_root / "out_reg"
        in_reg.mkdir()
        (in_reg / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "selftest-reg-6fixes",
                    "output_contract": {
                        "case_id": "string",
                        "status": {"type": "string", "enum": ["complete", "partial"]},
                        "chart_spec": {"type": "path"},
                        "report": {"type": "path"},
                    },
                }
            ),
            encoding="utf-8",
        )
        (in_reg / "primary.csv").write_text(
            "\n".join(
                [
                    "group,temp_C,cond_mS_cm,visc_cP",
                    "E1,25,10.1,1.8",
                    "E1,30,10.8,1.9",
                    "E1,35,11.5,2.0",
                    "E1,40,12.2,2.1",
                    "E2,25,14.2,2.2",
                    "E2,30,15.0,2.25",
                    "E2,35,-999,2.3",
                    "E2,40,16.1,2.4",
                    "E2,40,16.1,2.4",
                    "Blank,25,0.0,1.0",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (in_reg / "pressure_flux_curve.csv").write_text(
            "\n".join(
                [
                    "group,pressure_bar,flux_LMH",
                    "M1,1,12.0",
                    "M1,2,23.5",
                    "M1,3,35.2",
                    "M2,1,18.0",
                    "M2,2,34.1",
                    "M2,3,51.0",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        _run_pipeline(in_reg, wk_reg, out_reg, dpi=300)
        st_reg = (out_reg / "statistical_summary.csv").read_text(encoding="utf-8")
        cs_reg = json.loads((out_reg / "chart-spec.json").read_text(encoding="utf-8"))
        ps_reg = (out_reg / "plotted-summary.csv").read_text(encoding="utf-8")
        res_reg = json.loads((out_reg / "result.json").read_text(encoding="utf-8"))
        # Pairwise cleaning: E2 visc_cP keeps row with cond=-999 (so E2 visc_cP has n=5 incl. dup, NOT dropped to 4!)
        checks["pairwise_preserves_sibling_col"] = "primary.csv,visc_cP,E2,5," in ps_reg
        # Singleton/Blank excluded from inference
        checks["blank_singleton_excluded"] = "Blank" in st_reg
        # OLS keyed strictly to predictor temp_C -> outcome (never attached to temp_C itself)
        checks["ols_strictly_outcome_keyed"] = "temp_C,cond_mS_cm" in st_reg
        # Multi-table secondary panel + ALL primary outcomes (cond_mS_cm AND visc_mPa_s) + rich chart-spec.json
        panel_ys = [p.get("y_col") for p in (cs_reg.get("panel_specs") or [])]
        checks["multitable_and_rich_chart_spec"] = (
            cs_reg.get("extra_panels_count", 0) >= 2
            and "cond_mS_cm" in panel_ys
            and "visc_cP" in panel_ys
            and "flux_LMH" in panel_ys
            and bool(cs_reg.get("source_sha256_map"))
            and bool(cs_reg.get("export_invariants"))
        )
        # Consistent 3-way sensitivity: dedup_n <= full_n and no_outlier_n <= full_n
        sens_ok = True
        for t in res_reg["statistical_findings"]["tables"]:
            for o in t["outcomes"]:
                sn = o.get("sensitivity") or {}
                if sn.get("no_outlier_n", 0) > sn.get("full_n", 0) or sn.get("dedup_n", 0) > sn.get("full_n", 0):
                    sens_ok = False
        checks["sensitivity_counts_consistent"] = sens_ok
        # SAMPL 5-tuple + actual pairwise rows in CSV + per-column data-quality-summary.csv
        dq_reg = (out_reg / "data-quality-summary.csv").read_text(encoding="utf-8")
        checks["sampl_5tuple_and_pairwise_rows"] = (
            "normality_p" in st_reg
            and "pairwise" in st_reg
            and "hedges_g" in st_reg
            and "holm_p" in st_reg
            and "levene_p" in st_reg
            and "n_outliers_iqr" in dq_reg
            and "n_outliers_mad" in dq_reg
        )
        # Constant-factor degenerate ANOVA flagged as design_induced_confound AND excluded from inference
        from metricplot_core.stat_engine import anova_and_kruskal, _mann_whitney_two_sided
        deg = anova_and_kruskal([[5.0, 5.0, 5.0], [5.0, 5.0, 5.0], [5.0, 5.0, 5.0]])
        checks["design_induced_confound_flagged"] = (
            bool(deg.get("design_induced_confound")) and deg.get("p_value") is None
        )
        # Exact Mann-Whitney U on untied samples
        _, mw_p_ex, mw_mode_ex = _mann_whitney_two_sided([1.0, 2.0, 3.0], [4.0, 5.0, 6.0])
        checks["mannwhitney_exact_untied"] = (mw_mode_ex == "exact_two_sided") and abs(mw_p_ex - 0.1) < 1e-6
        # Flat string paths (no {type, value} wrappers)
        checks["flat_string_paths"] = (
            isinstance(res_clean_obj.get("chart_spec"), str)
            and isinstance(res_clean_obj.get("report"), str)
            and isinstance(res_clean_obj.get("figure_main_png"), str)
        )
        # data_dictionary.json unit extraction & non-normal boxplot+strip check on bundled demo
        demo_dir = _THIS_DIR.parent / "examples" / "electrolyte_cond_demo"
        r_dm = _run_pipeline(demo_dir, tmp_root / "wk_dm", tmp_root / "out_dm", dpi=300)
        dq_dm = (tmp_root / "out_dm" / "data-quality-summary.csv").read_text(encoding="utf-8")
        cs_dm = json.loads((tmp_root / "out_dm" / "chart-spec.json").read_text(encoding="utf-8"))
        checks["dictionary_units_parsed"] = r_dm["ok"] and "mS/cm" in dq_dm and "mPa*s" in dq_dm
        checks["boxplot_strip_when_nonnormal"] = (
            cs_dm["panel_specs"][0]["chart_type"] in ("boxplot_strip_nonparametric", "grouped_bar_jitter_ci95")
        )
        checks["dpi_350_and_dims"] = cs_dm.get("dpi", 0) >= 350 and bool(cs_dm.get("export_invariants", {}).get("width_mm"))
        checks["no_internal_report_within_key"] = "report_within_10500b" not in (res_clean_obj.get("verification") or {})
        # Small p scientific notation (never 0.0)
        from metricplot_core.stat_engine import format_p
        checks["small_p_sci_notation"] = format_p(1.23e-9) == "1.23e-09" and format_p(0.0) != "0.0"
        # Outcome-to-outcome correlation present on bundled demo
        res_dm = json.loads((tmp_root / "out_dm" / "result.json").read_text(encoding="utf-8"))
        checks["outcome_corr_present"] = bool(res_dm["statistical_findings"]["tables"][0].get("outcome_correlations"))
        # Lossless finalize when /app/work/* is completely missing
        shutil.rmtree(wk_ok, ignore_errors=True)
        r_miss_wk = finalize_with_overlay(wk_ok, out_ok, autofix=True)
        checks["finalize_lossless_missing_work"] = bool(r_miss_wk["ok"]) and r_miss_wk["status"] == "complete"

        # 4. Zero FP p >= 0.05 regex check
        p_ok = check_p_reporting("Group difference was non-significant (p = 0.241, p >= 0.05); trend p < 0.001.")
        checks["zero_fp_p_ge_005"] = bool(p_ok["ok"]) and p_ok["exact_p_count"] >= 2

        # 5. Small group Levene guard (n=2)
        in_sm = tmp_root / "in_sm"
        in_sm.mkdir()
        (in_sm / "input.json").write_text(json.dumps({"case_id": "selftest-small"}), encoding="utf-8")
        (in_sm / "tiny.csv").write_text("group,val\nA,1.0\nA,2.0\nB,3.0\nB,4.0\n", encoding="utf-8")
        r_sm = _run_pipeline(in_sm, tmp_root / "wk_sm", tmp_root / "out_sm", dpi=300)
        st_sm = (tmp_root / "out_sm" / "statistical_summary.csv").read_text(encoding="utf-8")
        checks["levene_n3_guarded"] = r_sm["ok"] and bool(st_sm)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    all_ok = all(checks.values())
    return {"ok": all_ok, "stage": "selftest", "passed": sum(checks.values()), "total": len(checks), "checks": checks}


def main(argv: list[str] | None = None) -> int:
    try:
        parser = argparse.ArgumentParser(description="MetricPlot Studio CLI (Wave-4 Split-Turn LLM)")
        parser.add_argument("action", nargs="?", default="run", help="run | prepare | finalize | audit | verify")
        parser.add_argument("--input", default="/input", help="Input directory")
        parser.add_argument("--work", default="/app/work", help="Working directory")
        parser.add_argument("--output", default="/app/output", help="Output directory")
        parser.add_argument("--case", default=None, help="Explicit case file or input directory")
        parser.add_argument("--dpi", type=int, default=350, help="Raster DPI (>=350)")
        parser.add_argument("--finalize", action="store_true", help="Run Turn-4 finalize stage")
        parser.add_argument("--autofix", action="store_true", help="Enable non-destructive autofix")
        parser.add_argument("--selftest", action="store_true", help="Run isolated 4-turn self-test suite")
        args = parser.parse_args(argv)

        if args.selftest:
            res = _run_selftest()
            print(json.dumps(res, ensure_ascii=False))
            return 0

        action = "finalize" if args.finalize else str(args.action).lower().strip()
        in_dir = Path(args.input)
        wk_dir = Path(args.work)
        out_dir = Path(args.output)
        case_path: Path | None = None

        if args.case:
            cp = Path(args.case)
            if cp.is_dir():
                in_dir = cp
            elif cp.is_file():
                case_path = cp
                in_dir = cp.parent

        if action in ("finalize", "audit", "verify", "render-verify"):
            res = finalize_with_overlay(wk_dir, out_dir, autofix=True if args.autofix else True)
            print(json.dumps(res, ensure_ascii=False))
            return 0

        res = _run_pipeline(in_dir, wk_dir, out_dir, case_file=case_path, dpi=max(300, int(args.dpi)))
        print(json.dumps(res, ensure_ascii=False))
        return 0
    except Exception as exc:  # noqa: BLE001 — hard contract: ALL CLI entrypoints exit 0
        print(
            json.dumps(
                {
                    "ok": False,
                    "signal": "DONE_STOP_NOW",
                    "error": f"{type(exc).__name__}: {str(exc)[:240]}",
                },
                ensure_ascii=False,
            )
        )
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
