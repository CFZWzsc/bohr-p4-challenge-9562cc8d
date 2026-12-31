# MetricPlot Studio — R0034 Split-Turn Submission Summary

## Problem Statement

Turning raw scientific spreadsheets and SQLite databases into publication-grade figures breaks down whenever workflows stop at generic chart advice, confuse `<LOD` or sentinel codes (`-999`, `-9999`) with physical zero, truncate bar baselines, omit units or error-bar definitions, export low-resolution bitmaps with missing CJK glyphs, or drift numerically between figure, CSV, and narrative report. MetricPlot Studio (Wave-4 R0034) pairs deterministic auditing and rendering with a structured split-turn synthesis protocol so every visual element remains tied to source data and verifiable statistics.

## Architecture & Split-Turn Workflow

The package ships pure UTF-8 text modules under `scripts/run_skill.py` and `scripts/metricplot_core/`:

1. **`ingest_audit.py`**: Read-only parser for CSV/TSV, JSON, XLSX (stdlib zip/XML), and SQLite databases. Separates six data-hygiene buckets unconditionally (missing, below-LOD, sentinel codes `-999`/`-9999`/`9999`, true zero/blank controls, exact duplicates, and within-group IQR/MAD outliers) even alongside extreme spikes. Profiles multiple numeric outcome columns automatically (such as `flux_LMH`, conductivity, strength). Corrupt SQLite files preserve valid sibling tables gracefully and retain honest `partial` status.
2. **`stat_engine.py`**: Dual-path statistical engine using optional NumPy/SciPy with automatic pure-stdlib fallback. Computes normality diagnostics, `n >= 3` guarded Brown-Forsythe Levene variance checks, parametric/nonparametric group tests, exact two-sided `p` values (accepting `p >= 0.05` cleanly), unbiased effect sizes with 95% CI, OLS fits, BH-FDR/Holm adjustments, and three-way sensitivity tables.
3. **`render_pipeline.py`**: Synthesizes a standalone `plot_figure.py` and runs it in a subprocess to export `>= 300 dpi` RGB PNG, editable `<text>` SVG, and Type-42 PDF figures using Okabe-Ito colorblind-safe encoding with redundant marker/hatch/line channels and non-truncated bar baselines. Detects CJK fonts automatically with English/SI fallback in headless containers and falls back to pure-stdlib SVG/PNG when Matplotlib is absent.
4. **`pack_deliver.py`**: Implements the Paradigm 1 split-turn delivery layer:
   - **Turn 1 (`run`)**: Emits companion CSV/JSON artifacts, initial `/app/output/result.json` with intermediate `status="partial"`, deterministic state `/app/work/mplot_v4_state.json`, and chunked JSON briefs `/app/work/mplot_v4_brief_chunk_*.json` (`<= 6 KB` each).
   - **Turn 2**: Agent reads chunked briefs to review exact statistics, hygiene buckets, QA checks, and source quotes.
   - **Turn 3A & 3B**: Agent writes compact synthesis `/app/work/mplot_v4_synthesis.json` (`<= 10.5 KB` covering chart-type choice, rejected alternatives, log/dual-axis rationale, error-bar/`n`/significance self-audit, and accessibility audit) and analytical prose `/app/output/visualization-report.md` (`<= 10.5 KB`).
   - **Turn 4 (`finalize --autofix`)**: Non-blocking finalizer wrapped in top-level `try/except -> exit 0`. Merges Turn-1 deterministic math with Turn-3A/3B synthesis, validates numeric references and verbatim quotes, upgrades status to the contract terminal enum (`complete` / `answered` / `success` with zero `"partial"` residue on clean runs), enforces `result.json` within `100..20,500 B`, and prints `{"ok": true, "signal": "DONE_STOP_NOW"}`.

## Verification & Boundaries

- **Self-test & Validation**: Verified via `pyflakes` (zero errors), `--selftest` (corrupt SQLite partial preservation, sentinel `-999`/`-9999` filtering despite spikes, multi-outcome `flux_LMH`, `n >= 3` Levene guard, zero-FP `p >= 0.05` check, full 4-turn `partial -> complete` upgrade), and isolated mock 4-turn CLI execution.
- **Included Demo**: `examples/electrolyte_cond_demo/` supplies a clean-room synthetic dataset demonstrating mixed hygiene conditions.
- **Scope**: Targets structured tabular and SQLite scientific datasets; does not fabricate measurements, external DOIs, host paths, or unstated approvals. No credentials or binary files are bundled.
