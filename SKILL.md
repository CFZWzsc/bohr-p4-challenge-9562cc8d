---
name: metricplot-studio
description: Reproducible scientific chart generation and statistical auditing for tabular CSV/TSV/JSON/XLSX and SQLite datasets, delivering publication-grade figures (PNG >=300 dpi, SVG, PDF), standalone plotting scripts, six-bucket quality checks, and contract-aligned JSON reports.
---

# MetricPlot Studio

End-to-end deterministic workflow that turns raw scientific tables and read-only SQLite databases into publication-ready multi-panel figures, verifiable statistical summaries, standalone plotting scripts, and compact contract-compliant JSON deliverables.

## Directory Layout

- `/input` (read-only): `case.json`, `input.json`, `task.md`, data dictionaries, `.csv`/`.tsv`/`.json`/`.xlsx`, `.sqlite`/`.db`.
- `/app/work`: compact review brief (`/app/work/brief.md`, `<= 4,500 B`) and optional patch (`/app/work/agent_overlay.json`, `<= 2,500 B`).
- `/app/output`: minified `result.json` (`<= 18,500 B`), `figure_main.png` (`>= 300 dpi` RGB), `figure_main.svg` (editable `<text>`), `figure_main.pdf` (TrueType Type-42), standalone `plot_figure.py`, `plotted-summary.csv`, `data-quality-summary.csv`, `statistical_summary.csv`, `chart-spec.json`, `data-check.json`, `figure_data_summary.json`, and `visualization-report.md`.

## 4-Turn Execution Protocol

### Turn 1 — Run Full Deterministic Pipeline
Execute one CLI command without pipes or extra probing:
```bash
python3 -B /skills/weekly-skill/scripts/run_skill.py run --input /input --work /app/work --output /app/output
```
This single call parses every table and read-only SQLite source, runs six-bucket data hygiene auditing, computes distribution/group/regression statistics with sensitivity checks, synthesizes and subprocess-executes standalone `/app/output/plot_figure.py`, and writes:
- Complete minified `/app/output/result.json` (`<= 18,500 B`, positive terminal status, root-level contract keys)
- All required companion deliverables (`figure_main.png/svg/pdf`, CSV summaries, JSON specs, `visualization-report.md`)
- Compact `/app/work/brief.md` (`<= 4,500 B`) summarizing data provenance, key numbers, visual QA, and any warnings.

### Turn 2 — Read the Compact Brief
Call `read_file` on `/app/work/brief.md` (and `/input/case.json` only if contract keys need confirmation).
Verify: exact `case_id`, terminal `status`, primary numeric outcomes, six-bucket counts (missing, `<LOD`, sentinel, true zero/blank, duplicates, IQR/MAD outliers), visual QA flags, and source attribution.

### Turn 3 (Optional) — Tiny Narrative Overlay Patch
Only when refinement of wording, domain caveats, caption summary, or reviewer notes is genuinely helpful, write a single small `/app/work/agent_overlay.json` (`<= 2,500 B`).
Example:
```json
{
  "notes": "Verified Okabe-Ito encoding and exact non-truncated zero baselines.",
  "caption_addon": "Error bars show 95% t-CI; sentinel -999 excluded before modeling.",
  "uncertainties": ["Unit omitted in source table; marked as not_reported."]
}
```
Keep overlays strictly scoped to small JSON patches (`<= 2,500 B`) so full `/app/output/result.json` remains intact and compact.

### Turn 4 — Finalize and Re-Validate
Execute:
```bash
python3 -B /skills/weekly-skill/scripts/run_skill.py finalize --input /input --work /app/work --output /app/output --autofix
```
This command non-destructively merges `/app/work/agent_overlay.json` (if present) into `/app/output/result.json`, guarantees every `output_contract` key stays flattened at root, checks size `<= 18,500 B`, confirms all companion deliverables exist, and returns `rc=0` with a concise JSON summary. Once `ok: true`, return the final answer immediately.

## Data Hygiene & Sentinel Rules

| Bucket | Detection Rule | Handling Policy |
| --- | --- | --- |
| Missing | empty, `NA`, `NaN`, `null`, `-`, `?` | Pairwise exclusion; never silently impute |
| Below LOD | `<0.5`, `<=0.2`, `ND`, `BLQ`, `LOD` | Separated from `NA` and physical `0.0`; row indices logged |
| Sentinel | `-999`, `-9999`, `9999`, `-999.0` | Filtered unconditionally even when extreme spikes exist |
| True zero / control | numeric `0` or `blank`/`dark` tag | Preserved with physical meaning; separated from assay groups |
| Exact duplicate | identical full row tuple | Flagged with first-seen row; main vs raw sensitivity tracked |
| Within-group outlier | Tukey `1.5*IQR` or modified `|Z| > 3.5` | Kept visible; sensitivity table quantifies impact of removal |

- Multiple numeric outcomes (including domain columns such as `flux_LMH`, conductivity, strength, or yield) are profiled and compared automatically.
- Corrupt or unreadable SQLite files never crash execution: readable CSV/JSON tables continue processing, `status` degrades honestly to `"partial"`, and the error is recorded under `uncertainties`.

## Statistical & Visual Standards

- **Tests & Guards**: Shapiro-Wilk / Jarque-Bera normality; Brown-Forsythe Levene variance homogeneity guarded at `n >= 3` per group; Welch `t` / Mann-Whitney `U` (2 groups) or Welch ANOVA / Kruskal-Wallis (`>= 3` groups); exact two-sided `p` (never truncated to `0.0`); unbiased effect sizes (Hedges' `g`, Cliff's `delta`, `omega^2`, `eta^2`, Pearson `r`, Spearman `rho`) with 95% CI; OLS regression; BH-FDR and Holm adjustment; three-way sensitivity (full, outlier-excluded, deduplicated).
- **Exact p Reporting**: Accept exact comparisons including `p >= 0.05` and scientific notation; avoid bare `NS` labels.
- **Accessible Figures**: Okabe-Ito colorblind-safe palette paired with redundant markers, hatch patterns, and line styles for grayscale legibility. Non-truncated zero baseline for bars. Explicit error-bar labels (`SD`, `SEM`, `95% CI`, or `IQR`), sample size `n`, units (`not_reported` when absent), and panel letters.
- **Zero CJK Tofu**: Detect installed CJK fonts before rendering; when absent in headless Linux containers, automatically switch canvas labels to clean English/SI equivalents so plots contain zero missing-glyph boxes.
- **Exports**: `>= 300 dpi` opaque-white RGB PNG, editable `<text>` SVG (`svg.fonttype="none"`), and embedded TrueType PDF (`pdf.fonttype=42`). Pure-stdlib fallback generates valid SVG/PNG when Matplotlib is unavailable.

## Contract Alignment & Status Semantics

- Root-level JSON preserves `case_id` and flattens every key declared in `output_contract` directly at root.
- Path entries match the contract format (`{"type": "path", "value": "..."}` when declared as object, plain relative string otherwise).
- Positive terminal status follows contract enums (`"success"` or `"complete"` / `"answered"`); partial table/SQLite failure yields `"partial"`; missing or empty input directory yields `"insufficient_input"`.
- Never fabricate measurements, unverified external DOIs, or unstated approvals. Preserve source variant tags (such as `bezdek`) verbatim.

## CLI Options

- `run` (default; aliases: `prepare`, `ingest`, `profile`, `oneshot`): execute full Turn-1 pipeline.
- `finalize --autofix` (or `--finalize --autofix`): non-destructively merge optional overlay and verify contract/size invariants.
- `--case <path>`: target an explicit case file (`case.json` / `input.json`) or input directory.
- `--selftest`: run built-in verification suite on isolated temporary fixtures.
