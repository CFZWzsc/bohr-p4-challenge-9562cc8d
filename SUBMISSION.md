# MetricPlot Studio — Submission Summary

## Problem Statement

Turning raw scientific spreadsheets and relational databases into publication-grade figures fails routinely when automation stops at textual advice, swaps chart types poorly, mixes `<LOD` or sentinel values (`-999`) with physical zeros, truncates bar baselines, omits units or error-bar definitions, ships low-resolution plots with missing CJK glyphs, or loses numeric agreement between chart, CSV, and summary report. MetricPlot Studio packages a deterministic, self-verifying visualization and auditing workflow built for reproducible scientific delivery.

## Architecture & Workflow

The package ships pure UTF-8 text modules under `scripts/run_skill.py` and `scripts/metricplot_core/`:

1. **`ingest_audit.py`**: Read-only parser for CSV/TSV, JSON, XLSX (via stdlib zip/XML), and SQLite databases. Separates six data-hygiene buckets unconditionally (missing, below-LOD, sentinel codes including `-999`/`-9999`/`9999`, true zero/blank controls, exact duplicates, and within-group IQR/MAD outliers) even when extreme spikes are present. Detects multiple numeric outcome columns automatically (e.g., `flux_LMH`, conductivity, strength). Unreadable SQLite files preserve valid sibling tables and degrade status honestly to `partial`.
2. **`stat_engine.py`**: Dual-path statistical kernel using optional NumPy/SciPy with automatic pure-stdlib fallback (incomplete beta/gamma continued fractions). Provides normality diagnostics, `n >= 3` guarded Brown-Forsythe Levene variance checks, parametric/nonparametric group tests, exact two-sided `p` values (accepting `p >= 0.05` cleanly without false-positive flagging), unbiased effect sizes with 95% CI, OLS slope/intercept fits, BH-FDR/Holm adjustments, and three-way sensitivity comparisons.
3. **`render_pipeline.py`**: Generates a zero-dependency standalone `plot_figure.py` and executes it in a subprocess to produce `>= 300 dpi` RGB PNG, editable `<text>` SVG, and Type-42 PDF figures using Okabe-Ito colorblind-safe encoding with redundant marker/hatch/line channels and non-truncated bar baselines. Detects CJK fonts automatically and falls back to English/SI canvas labels when headless environments lack CJK glyphs. Falls back to pure-stdlib SVG/PNG rendering if Matplotlib is unavailable.
4. **`pack_deliver.py`**: Emits minified `/app/output/result.json` (`<= 18,500 B`), companion CSV/JSON/Markdown artifacts, and a compact `/app/work/brief.md` (`<= 4,500 B`) in Turn 1. Provides non-destructive overlay merging and size/contract re-validation in `finalize --autofix`.

Execution follows a compact 4-turn loop: run CLI (`run`) -> read `/app/work/brief.md` -> optional tiny `/app/work/agent_overlay.json` (`<= 2,500 B`) -> run CLI (`finalize --autofix`).

## Verification & Scope

- **Self-test & Topology Matrix**: Verified via `--selftest` and four CLI input topologies (`/input/case.json`, `/input/input.json`, bundled `examples/electrolyte_cond_demo`, and explicit `--case`), plus `finalize --autofix` overlay merging.
- **Included Demo**: `examples/electrolyte_cond_demo/` provides a clean-room synthetic dataset (ionic conductivity and viscosity across formulations with missing, `<LOD`, `-999` sentinel, blank zero, duplicate, and outlier records).
- **Boundaries**: Targets structured tabular and SQLite scientific datasets; does not fabricate missing measurements, external DOIs, or unstated approvals. No external credentials or binary assets are bundled.
