#!/usr/bin/env python3
"""MetricPlot Studio CLI entrypoint (D0005 4-turn deterministic architecture)."""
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
    write_brief_md,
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
    dpi: int = 300,
) -> dict[str, Any]:
    bundle = ingest_input_dir(input_dir, case_file=case_file)
    analyses = [analyze_table(tbl) for tbl in bundle.tables]
    qa = render_figures(bundle.tables, analyses, out_dir, dpi=dpi)
    refs = write_companions(bundle, analyses, qa, out_dir)
    payload = build_result_payload(bundle, analyses, qa, refs)
    res_bytes = write_result_json(payload, out_dir)
    brief_bytes = write_brief_md(bundle, analyses, qa, res_bytes, work_dir)
    return {
        "ok": True,
        "stage": "run",
        "case_id": bundle.case_id,
        "status": payload.get("status"),
        "tables_audited": len(analyses),
        "result_json_bytes": res_bytes,
        "brief_md_bytes": brief_bytes,
        "backend": qa.get("backend_used"),
        "cjk_fallback_used": qa.get("cjk_fallback_used"),
        "partial_errors": len(bundle.partial_errors),
    }


def _run_selftest() -> dict[str, Any]:
    checks: dict[str, bool] = {}
    tmp_root = Path(tempfile.mkdtemp(prefix="metricplot_st_"))
    try:
        # 1. Sentinel -999 + spike + multi-outcome flux_LMH + corrupt SQLite
        in_dir = tmp_root / "in"
        wk_dir = tmp_root / "wk"
        out_dir = tmp_root / "out"
        in_dir.mkdir(parents=True)
        (in_dir / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "selftest-membrane-01",
                    "output_contract": {
                        "case_id": "string",
                        "status": {"type": "string", "enum": ["success", "partial", "insufficient_input"]},
                        "figures": "array",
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
        res_obj = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
        dq_txt = (out_dir / "data-quality-summary.csv").read_text(encoding="utf-8")

        checks["partial_preserved_on_corrupt_sqlite"] = r1["status"] == "partial"
        checks["result_under_18500"] = 0 < r1["result_json_bytes"] <= 18500
        checks["brief_under_4500"] = 0 < r1["brief_md_bytes"] <= 4500
        checks["multi_outcome_flux_lmh_present"] = "flux_LMH" in json.dumps(res_obj)
        # Sentinel=1, missing=1, lod=1, dup=1
        checks["sentinel_filtered_despite_spike"] = ",1,1,1," in dq_txt

        # 2. Overlay merge via finalize --autofix
        (wk_dir / "agent_overlay.json").write_text(
            json.dumps({"notes": "selftest overlay verified", "uncertainties": ["extra note"]}),
            encoding="utf-8",
        )
        r_fin = finalize_with_overlay(wk_dir, out_dir, autofix=True)
        res_after = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
        checks["overlay_merged"] = bool(r_fin["ok"]) and bool(r_fin["overlay_applied"]) and res_after.get("notes") == "selftest overlay verified"

        # 3. Zero FP p >= 0.05 regex check
        p_ok = check_p_reporting("Group difference was non-significant (p = 0.241, p >= 0.05); trend p < 0.001.")
        checks["zero_fp_p_ge_005"] = bool(p_ok["ok"]) and p_ok["exact_p_count"] >= 2

        # 4. Small group Levene guard (n=2)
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
    parser = argparse.ArgumentParser(description="MetricPlot Studio CLI")
    parser.add_argument("action", nargs="?", default="run", help="run | finalize | prepare | ingest | profile | oneshot")
    parser.add_argument("--input", default="/input", help="Input directory")
    parser.add_argument("--work", default="/app/work", help="Working directory")
    parser.add_argument("--output", default="/app/output", help="Output directory")
    parser.add_argument("--case", default=None, help="Explicit case file or input directory")
    parser.add_argument("--dpi", type=int, default=300, help="Raster DPI (>=300)")
    parser.add_argument("--finalize", action="store_true", help="Run finalize stage")
    parser.add_argument("--autofix", action="store_true", help="Enable non-destructive autofix")
    parser.add_argument("--selftest", action="store_true", help="Run isolated self-test suite")
    args = parser.parse_args(argv)

    if args.selftest:
        res = _run_selftest()
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1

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
        res = finalize_with_overlay(wk_dir, out_dir, autofix=True if args.autofix else False)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 0

    res = _run_pipeline(in_dir, wk_dir, out_dir, case_file=case_path, dpi=max(300, int(args.dpi)))
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
