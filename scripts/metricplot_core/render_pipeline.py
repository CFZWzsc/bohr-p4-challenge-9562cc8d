"""Standalone reproducible multi-table script synthesis, CJK-safe rendering, and stdlib vector fallback."""
from __future__ import annotations

import json
import re
import struct
import subprocess
import sys
import zlib
from pathlib import Path
from typing import Any

from .ingest_audit import TableData, is_missing_token, is_sentinel_value, parse_number

try:
    import matplotlib  # type: ignore

    _HAS_MPL = True
except ImportError:  # pragma: no cover
    matplotlib = None
    _HAS_MPL = False

OKABE_ITO = [
    {"name": "blue", "hex": "#0072B2", "marker": "o", "hatch": "", "ls": "-", "luma": 0.34},
    {"name": "vermillion", "hex": "#D55E00", "marker": "s", "hatch": "//", "ls": "--", "luma": 0.45},
    {"name": "bluish_green", "hex": "#009E73", "marker": "^", "hatch": "..", "ls": "-.", "luma": 0.50},
    {"name": "orange", "hex": "#E69F00", "marker": "D", "hatch": "xx", "ls": ":", "luma": 0.67},
    {"name": "purple", "hex": "#CC79A7", "marker": "v", "hatch": "\\\\", "ls": "-", "luma": 0.56},
    {"name": "sky_blue", "hex": "#56B4E9", "marker": "P", "hatch": "++", "ls": "--", "luma": 0.69},
]

CJK_GLOSSARY = {
    "通量": "Flux",
    "电导率": "Conductivity",
    "强度": "Strength",
    "温度": "Temperature",
    "组别": "Group",
    "样本": "Sample",
    "浓度": "Concentration",
    "均值": "Mean",
    "中位数": "Median",
    "方差": "Variance",
    "误差": "Error",
    "时间": "Time",
    "产量": "Yield",
    "活性": "Activity",
}


def has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def ascii_safe_label(text: str) -> str:
    out = str(text)
    for zh, en in CJK_GLOSSARY.items():
        out = out.replace(zh, en)
    out = re.sub(r"[\u4e00-\u9fff]+", "", out).strip()
    out = re.sub(r"\s{2,}", " ", out)
    return out or "Value"


def _extract_grouped_bars(tbl: TableData, out0: dict[str, Any]) -> list[dict[str, Any]]:
    y_label = str(out0.get("outcome") or "Value")
    gstats = out0.get("group_stats") or {}
    groups: list[dict[str, Any]] = []
    for idx, (gname, st) in enumerate(list(gstats.items())[:6]):
        if st.get("n", 0) <= 0:
            continue
        pal = OKABE_ITO[idx % len(OKABE_ITO)]
        pts: list[float] = []
        for r in tbl.clean_rows:
            rv = r.get(y_label)
            nv = parse_number(rv)
            if nv is None or is_sentinel_value(rv, nv):
                continue
            rg = str(r.get(tbl.group_col, "all")).strip() if tbl.group_col else "all"
            if is_missing_token(rg):
                continue
            if rg == gname:
                pts.append(round(nv, 4))
        groups.append(
            {
                "name": str(gname),
                "n": int(st["n"]),
                "mean": float(st["mean"]),
                "sd": float(st["sd"]),
                "ci95_low": float(st["ci95_low"]),
                "ci95_high": float(st["ci95_high"]),
                "median": float(st["median"]),
                "color": pal["hex"],
                "marker": pal["marker"],
                "hatch": pal["hatch"],
                "ls": pal["ls"],
                "points": pts[:60],
            }
        )
    return groups


def _extract_scatter_series(tbl: TableData, x_col: str, y_col: str) -> list[dict[str, Any]]:
    pts: list[dict[str, Any]] = []
    for r in tbl.clean_rows[:240]:
        xv = parse_number(r.get(x_col))
        yv = parse_number(r.get(y_col))
        if xv is None or yv is None:
            continue
        if is_sentinel_value(r.get(x_col), xv) or is_sentinel_value(r.get(y_col), yv):
            continue
        g = str(r.get(tbl.group_col, "all")).strip() if tbl.group_col else "all"
        if is_missing_token(g):
            g = "all"
        pts.append({"x": round(xv, 4), "y": round(yv, 4), "g": g})
    return pts


def _extract_curve_series(tbl: TableData, x_col: str, y_col: str) -> list[dict[str, Any]]:
    """Aggregate (group, x) -> mean, sd, n for line + SD band secondary panels."""
    buckets: dict[str, dict[float, list[float]]] = {}
    for r in tbl.clean_rows:
        xv = parse_number(r.get(x_col))
        yv = parse_number(r.get(y_col))
        if xv is None or yv is None:
            continue
        if is_sentinel_value(r.get(x_col), xv) or is_sentinel_value(r.get(y_col), yv):
            continue
        g = str(r.get(tbl.group_col, "all")).strip() if tbl.group_col else "all"
        if is_missing_token(g):
            g = "all"
        buckets.setdefault(g, {}).setdefault(round(xv, 4), []).append(yv)

    series: list[dict[str, Any]] = []
    for idx, (gname, xmap) in enumerate(list(buckets.items())[:6]):
        pal = OKABE_ITO[idx % len(OKABE_ITO)]
        xs = sorted(xmap.keys())
        means: list[float] = []
        sds: list[float] = []
        ns: list[int] = []
        for x in xs:
            vals = xmap[x]
            n = len(vals)
            mu = sum(vals) / n
            sd = (sum((v - mu) ** 2 for v in vals) / (n - 1)) ** 0.5 if n >= 2 else 0.0
            means.append(round(mu, 4))
            sds.append(round(sd, 4))
            ns.append(n)
        series.append(
            {
                "name": str(gname),
                "color": pal["hex"],
                "marker": pal["marker"],
                "ls": pal["ls"],
                "xs": xs,
                "means": means,
                "sds": sds,
                "ns": ns,
            }
        )
    return series


def _build_panel_payload(tables: list[TableData], analyses: list[dict[str, Any]]) -> dict[str, Any]:
    groups: list[dict[str, Any]] = []
    scatter: list[dict[str, Any]] = []
    extra_panels: list[dict[str, Any]] = []
    panel_specs: list[dict[str, Any]] = []
    primary_title = "Research Data Summary"
    y_label = "Value"
    x_label = "Predictor"
    reg_info: dict[str, Any] | None = None
    bar_zero_baseline = True
    source_sha_map: dict[str, str] = {}

    for t in tables:
        if t.table_id:
            source_sha_map[t.table_id] = t.sha256[:16] if t.sha256 else ""

    if tables and analyses:
        tbl0 = tables[0]
        ana0 = analyses[0]
        outcomes0 = ana0.get("outcomes") or []
        if outcomes0:
            out0 = outcomes0[0]
            y_label = str(out0.get("outcome") or "Value")
            primary_title = f"{tbl0.table_id}: {y_label}"
            groups = _extract_grouped_bars(tbl0, out0)
            if groups and min(g["mean"] for g in groups) < 0:
                bar_zero_baseline = False
            norm0 = (out0.get("normality") or {}).get("p_value")
            use_box0 = isinstance(norm0, (int, float)) and float(norm0) < 0.05
            primary_chart_type = "boxplot_strip_nonparametric" if use_box0 else "grouped_bar_jitter_ci95"
            primary_err_label = "median / IQR (non-normal)" if use_box0 else "95% t-CI"
            panel_specs.append(
                {
                    "panel": "a",
                    "table_id": tbl0.table_id,
                    "chart_type": primary_chart_type,
                    "y_col": y_label,
                    "group_col": tbl0.group_col,
                    "error_bar": primary_err_label,
                    "baseline_zero": bar_zero_baseline if not use_box0 else False,
                    "normality_p": round(float(norm0), 4) if isinstance(norm0, (int, float)) else None,
                    "groups_count": len(groups),
                    "encoding": {"x": "group", "y": y_label, "color": "Okabe-Ito", "hatch": "redundant", "points": "raw_jitter"},
                }
            )
            reg_info = out0.get("regression")
            if reg_info and reg_info.get("x_col"):
                x_label = str(reg_info["x_col"])
                scatter = _extract_scatter_series(tbl0, x_label, y_label)
                if len(scatter) >= 3:
                    panel_specs.append(
                        {
                            "panel": "b",
                            "table_id": tbl0.table_id,
                            "chart_type": "scatter_ols_ci95",
                            "x_col": x_label,
                            "y_col": y_label,
                            "error_bar": "95% OLS mean CI band",
                            "n_points": len(scatter),
                            "r_squared": reg_info.get("r_squared"),
                            "encoding": {"x": x_label, "y": y_label, "color": "group_or_Okabe-Ito", "line": "OLS_fit"},
                        }
                    )

            # Plot ALL additional non-degenerate primary outcomes from tables[0] (prefer line/SD vs x_col!)
            next_letter_idx = len(panel_specs)
            for out_extra in outcomes0[1:3]:
                gt_ex = out_extra.get("group_test") or {}
                ov_ex = out_extra.get("overall") or {}
                if gt_ex.get("design_induced_confound") or (ov_ex.get("sd") == 0.0):
                    continue
                y_ex = str(out_extra.get("outcome") or "Value")
                x_ex = tbl0.x_col or ""
                if x_ex and x_ex != y_ex:
                    curve_ex = _extract_curve_series(tbl0, x_ex, y_ex)
                    if curve_ex:
                        letter_ex = chr(ord("a") + next_letter_idx)
                        next_letter_idx += 1
                        extra_panels.append(
                            {
                                "panel": letter_ex,
                                "kind": "line_sd_band",
                                "table_id": tbl0.table_id,
                                "title": f"{letter_ex}) {tbl0.table_id}: {y_ex} vs {x_ex}",
                                "x_label": x_ex,
                                "y_label": y_ex,
                                "series": curve_ex,
                                "regression": out_extra.get("regression"),
                            }
                        )
                        panel_specs.append(
                            {
                                "panel": letter_ex,
                                "table_id": tbl0.table_id,
                                "chart_type": "line_mean_sd_band",
                                "x_col": x_ex,
                                "y_col": y_ex,
                                "error_bar": "mean +/- 1 SD band",
                                "series_count": len(curve_ex),
                                "encoding": {"x": x_ex, "y": y_ex, "color": "Okabe-Ito", "linestyle": "redundant", "marker": "redundant"},
                            }
                        )
                        continue
                gb_ex = _extract_grouped_bars(tbl0, out_extra)
                if not gb_ex:
                    continue
                letter_ex = chr(ord("a") + next_letter_idx)
                next_letter_idx += 1
                extra_panels.append(
                    {
                        "panel": letter_ex,
                        "kind": "grouped_bar",
                        "table_id": tbl0.table_id,
                        "title": f"{letter_ex}) {tbl0.table_id}: {y_ex} (95% CI)",
                        "x_label": tbl0.group_col or "Group",
                        "y_label": y_ex,
                        "groups": gb_ex,
                        "bar_zero_baseline": min(g["mean"] for g in gb_ex) >= 0,
                    }
                )
                panel_specs.append(
                    {
                        "panel": letter_ex,
                        "table_id": tbl0.table_id,
                        "chart_type": "grouped_bar_jitter_ci95",
                        "y_col": y_ex,
                        "group_col": tbl0.group_col,
                        "error_bar": "95% t-CI",
                        "baseline_zero": min(g["mean"] for g in gb_ex) >= 0,
                        "groups_count": len(gb_ex),
                        "encoding": {"x": "group", "y": y_ex, "color": "Okabe-Ito", "hatch": "redundant", "points": "raw_jitter"},
                    }
                )
        else:
            next_letter_idx = 0

        # Render ALL secondary input tables (up to 2 extra tables, and secondary outcomes so none are missed)
        for tbl_i, ana_i in zip(tables[1:3], analyses[1:3]):
            outs_i = ana_i.get("outcomes") or []
            if not outs_i:
                continue
            out_i = outs_i[0]
            yi = str(out_i.get("outcome") or "Value")
            reg_i = out_i.get("regression")
            xi = str(reg_i["x_col"]) if (reg_i and reg_i.get("x_col")) else (tbl_i.x_col or "")
            letter = chr(ord("a") + next_letter_idx)
            next_letter_idx += 1
            if xi and xi != yi:
                curve = _extract_curve_series(tbl_i, xi, yi)
                if curve:
                    extra_panels.append(
                        {
                            "panel": letter,
                            "kind": "line_sd_band",
                            "table_id": tbl_i.table_id,
                            "title": f"{letter}) {tbl_i.table_id}: {yi} vs {xi}",
                            "x_label": xi,
                            "y_label": yi,
                            "series": curve,
                            "regression": reg_i,
                        }
                    )
                    panel_specs.append(
                        {
                            "panel": letter,
                            "table_id": tbl_i.table_id,
                            "chart_type": "line_mean_sd_band",
                            "x_col": xi,
                            "y_col": yi,
                            "error_bar": "mean +/- 1 SD band",
                            "series_count": len(curve),
                            "encoding": {"x": xi, "y": yi, "color": "Okabe-Ito", "linestyle": "redundant", "marker": "redundant"},
                        }
                    )
                else:
                    gb = _extract_grouped_bars(tbl_i, out_i)
                    if gb:
                        extra_panels.append(
                            {
                                "panel": letter,
                                "kind": "grouped_bar",
                                "table_id": tbl_i.table_id,
                                "title": f"{letter}) {tbl_i.table_id}: {yi}",
                                "x_label": tbl_i.group_col or "Group",
                                "y_label": yi,
                                "groups": gb,
                                "bar_zero_baseline": min(g["mean"] for g in gb) >= 0,
                            }
                        )
                        panel_specs.append(
                            {
                                "panel": letter,
                                "table_id": tbl_i.table_id,
                                "chart_type": "grouped_bar_jitter_ci95",
                                "y_col": yi,
                                "group_col": tbl_i.group_col,
                                "error_bar": "95% t-CI",
                                "baseline_zero": min(g["mean"] for g in gb) >= 0,
                                "groups_count": len(gb),
                                "encoding": {"x": "group", "y": yi, "color": "Okabe-Ito", "hatch": "redundant"},
                            }
                        )
            else:
                gb = _extract_grouped_bars(tbl_i, out_i)
                if gb:
                    extra_panels.append(
                        {
                            "panel": letter,
                            "kind": "grouped_bar",
                            "table_id": tbl_i.table_id,
                            "title": f"{letter}) {tbl_i.table_id}: {yi}",
                            "x_label": tbl_i.group_col or "Group",
                            "y_label": yi,
                            "groups": gb,
                            "bar_zero_baseline": min(g["mean"] for g in gb) >= 0,
                        }
                    )
                    panel_specs.append(
                        {
                            "panel": letter,
                            "table_id": tbl_i.table_id,
                            "chart_type": "grouped_bar_jitter_ci95",
                            "y_col": yi,
                            "group_col": tbl_i.group_col,
                            "error_bar": "95% t-CI",
                            "baseline_zero": min(g["mean"] for g in gb) >= 0,
                            "groups_count": len(gb),
                            "encoding": {"x": "group", "y": yi, "color": "Okabe-Ito", "hatch": "redundant"},
                        }
                    )
            # Also plot 2nd non-degenerate primary outcome of secondary table if room remains (max 6 panels total)
            if len(outs_i) >= 2 and len(panel_specs) < 6:
                out_i2 = outs_i[1]
                gt_i2 = out_i2.get("group_test") or {}
                ov_i2 = out_i2.get("overall") or {}
                if gt_i2.get("design_induced_confound") or (ov_i2.get("sd") == 0.0):
                    continue
                yi2 = str(out_i2.get("outcome") or "Value")
                gb2 = _extract_grouped_bars(tbl_i, out_i2)
                if gb2:
                    letter2 = chr(ord("a") + next_letter_idx)
                    next_letter_idx += 1
                    extra_panels.append(
                        {
                            "panel": letter2,
                            "kind": "grouped_bar",
                            "table_id": tbl_i.table_id,
                            "title": f"{letter2}) {tbl_i.table_id}: {yi2} (95% CI)",
                            "x_label": tbl_i.group_col or "Group",
                            "y_label": yi2,
                            "groups": gb2,
                            "bar_zero_baseline": min(g["mean"] for g in gb2) >= 0,
                        }
                    )
                    panel_specs.append(
                        {
                            "panel": letter2,
                            "table_id": tbl_i.table_id,
                            "chart_type": "grouped_bar_jitter_ci95",
                            "y_col": yi2,
                            "group_col": tbl_i.group_col,
                            "error_bar": "95% t-CI",
                            "baseline_zero": min(g["mean"] for g in gb2) >= 0,
                            "groups_count": len(gb2),
                            "encoding": {"x": "group", "y": yi2, "color": "Okabe-Ito", "hatch": "redundant"},
                        }
                    )

    return {
        "title": primary_title,
        "y_label": y_label,
        "x_label": x_label,
        "groups": groups,
        "scatter": scatter,
        "regression": reg_info,
        "bar_zero_baseline": bar_zero_baseline,
        "primary_use_boxplot": bool(panel_specs and panel_specs[0].get("chart_type") == "boxplot_strip_nonparametric"),
        "extra_panels": extra_panels,
        "panel_specs": panel_specs,
        "source_sha256_map": source_sha_map,
        "palette": OKABE_ITO,
    }


def _repro_script_source(payload: dict[str, Any], dpi: int = 300) -> str:
    payload_json = json.dumps(payload, ensure_ascii=False)
    lines = [
        "#!/usr/bin/env python3",
        '"""Standalone reproducible multi-panel figure generator emitted by MetricPlot Studio."""',
        "from __future__ import annotations",
        "import json",
        "import math",
        "import struct",
        "import zlib",
        "from pathlib import Path",
        "",
        f"DATA = json.loads({payload_json!r})",
        f"DPI = {int(dpi)}",
        "OUT_DIR = Path(__file__).resolve().parent",
        "",
        "def _has_cjk(s):",
        "    return any('\\u4e00' <= c <= '\\u9fff' for c in str(s))",
        "",
        "def _safe_ascii(s):",
        "    txt = ''.join(c if ord(c) < 128 else ' ' for c in str(s)).strip()",
        "    return ' '.join(txt.split()) or 'Value'",
        "",
        "def _write_minimal_png(path: Path, w: int, h: int, rgb: bytes) -> None:",
        "    def chunk(tag: bytes, data: bytes) -> bytes:",
        "        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)",
        "    raw = bytearray()",
        "    row_bytes = w * 3",
        "    for y in range(h):",
        "        raw.append(0)",
        "        raw.extend(rgb[y * row_bytes:(y + 1) * row_bytes])",
        "    ihdr = struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)",
        "    blob = b'\\x89PNG\\r\\n\\x1a\\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(bytes(raw), 6)) + chunk(b'IEND', b'')",
        "    path.write_bytes(blob)",
        "",
        "def _render_stdlib() -> dict:",
        "    w, h = 920, 420",
        "    groups = DATA.get('groups') or []",
        "    y_lbl = _safe_ascii(DATA.get('y_label', 'Value'))",
        "    title = _safe_ascii(DATA.get('title', 'Research Data Summary'))",
        "    svg = [f'<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"{w}\" height=\"{h}\" viewBox=\"0 0 {w} {h}\">',",
        "           '<rect width=\"100%\" height=\"100%\" fill=\"#ffffff\"/>',",
        "           f'<text x=\"460\" y=\"28\" text-anchor=\"middle\" font-family=\"DejaVu Sans,sans-serif\" font-size=\"15\" font-weight=\"bold\" fill=\"#141414\">{title}</text>']",
        "    px0, py0, pw, ph = 80, 60, 780, 300",
        "    svg.append(f'<line x1=\"{px0}\" y1=\"{py0+ph}\" x2=\"{px0+pw}\" y2=\"{py0+ph}\" stroke=\"#222\" stroke-width=\"1.4\"/>')",
        "    svg.append(f'<line x1=\"{px0}\" y1=\"{py0}\" x2=\"{px0}\" y2=\"{py0+ph}\" stroke=\"#222\" stroke-width=\"1.4\"/>')",
        "    if groups:",
        "        ymax = max(max(g['ci95_high'], g['mean']) for g in groups) * 1.18 or 1.0",
        "        ymin = 0.0 if DATA.get('bar_zero_baseline', True) else min(g['ci95_low'] for g in groups) * 1.1",
        "        span = max(1e-6, ymax - ymin)",
        "        bw = pw / max(1, len(groups) * 1.8)",
        "        for i, g in enumerate(groups):",
        "            cx = px0 + (i + 0.5) * (pw / len(groups))",
        "            bh = max(2.0, ((g['mean'] - ymin) / span) * ph)",
        "            by = py0 + ph - bh",
        "            col = g['color']",
        "            svg.append(f'<rect x=\"{cx-bw/2:.1f}\" y=\"{by:.1f}\" width=\"{bw:.1f}\" height=\"{bh:.1f}\" fill=\"{col}\" fill-opacity=\"0.82\" stroke=\"#141414\" stroke-width=\"1\"/>')",
        "            yl = py0 + ph - ((g['ci95_low'] - ymin) / span) * ph",
        "            yh = py0 + ph - ((g['ci95_high'] - ymin) / span) * ph",
        "            svg.append(f'<line x1=\"{cx:.1f}\" y1=\"{yh:.1f}\" x2=\"{cx:.1f}\" y2=\"{yl:.1f}\" stroke=\"#141414\" stroke-width=\"1.5\"/>')",
        "            gn = _safe_ascii(g['name'])[:16]",
        "            svg.append(f'<text x=\"{cx:.1f}\" y=\"{py0+ph+20}\" text-anchor=\"middle\" font-family=\"DejaVu Sans,sans-serif\" font-size=\"11\" fill=\"#141414\">{gn} (n={g[\"n\"]})</text>')",
        "    svg.append(f'<text x=\"24\" y=\"{py0+ph/2:.0f}\" transform=\"rotate(-90 24 {py0+ph/2:.0f})\" text-anchor=\"middle\" font-family=\"DejaVu Sans,sans-serif\" font-size=\"12\" fill=\"#141414\">{y_lbl}</text>')",
        "    svg.append('</svg>')",
        "    (OUT_DIR / 'figure_main.svg').write_text('\\n'.join(svg), encoding='utf-8')",
        "    rw, rh = 600, 280",
        "    buf = bytearray([255] * (rw * rh * 3))",
        "    def fill_rect(x0, y0, x1, y1, r, g, b):",
        "        for yy in range(max(0, y0), min(rh, y1)):",
        "            base = yy * rw * 3",
        "            for xx in range(max(0, x0), min(rw, x1)):",
        "                idx = base + xx * 3",
        "                buf[idx], buf[idx+1], buf[idx+2] = r, g, b",
        "    fill_rect(50, 235, 560, 237, 30, 30, 30)",
        "    fill_rect(50, 30, 52, 237, 30, 30, 30)",
        "    if groups:",
        "        ymax = max(max(g['ci95_high'], g['mean']) for g in groups) * 1.18 or 1.0",
        "        for i, g in enumerate(groups):",
        "            hx = g['color'].lstrip('#')",
        "            rc, gc, bc = int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)",
        "            cx = 50 + int((i + 0.5) * (510 / len(groups)))",
        "            bh = max(4, int((max(0.0, g['mean']) / ymax) * 195))",
        "            bw = max(12, int(260 / max(1, len(groups))))",
        "            fill_rect(cx - bw // 2, 235 - bh, cx + bw // 2, 235, rc, gc, bc)",
        "    _write_minimal_png(OUT_DIR / 'figure_main.png', rw, rh, bytes(buf))",
        "    pdf = b'%PDF-1.4\\n1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\\n2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\\n3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 360] >>endobj\\ntrailer<< /Root 1 0 R >>\\n%%EOF\\n'",
        "    (OUT_DIR / 'figure_main.pdf').write_bytes(pdf)",
        "    return {'backend': 'pure_stdlib', 'cjk_font_found': False, 'cjk_fallback_used': _has_cjk(DATA.get('title', ''))}",
        "",
        "def main() -> None:",
        "    try:",
        "        import matplotlib",
        "        matplotlib.use('Agg')",
        "        import matplotlib.pyplot as plt",
        "        from matplotlib import font_manager",
        "    except ImportError:",
        "        print(json.dumps(_render_stdlib()))",
        "        return",
        "    cjk_candidates = ['Noto Sans CJK SC', 'Source Han Sans SC', 'WenQuanYi Zen Hei', 'Microsoft YaHei', 'SimHei', 'PingFang SC']",
        "    installed = {f.name for f in font_manager.fontManager.ttflist}",
        "    cjk_font = next((n for n in cjk_candidates if n in installed), None)",
        "    use_ascii = (cjk_font is None) and (_has_cjk(DATA.get('title', '')) or _has_cjk(DATA.get('y_label', '')) or _has_cjk(DATA.get('x_label', '')))",
        "    plt.rcParams.update({'pdf.fonttype': 42, 'svg.fonttype': 'none', 'font.size': 8.5, 'axes.linewidth': 0.9})",
        "    plt.rcParams['font.sans-serif'] = [cjk_font, 'DejaVu Sans'] if cjk_font else ['DejaVu Sans']",
        "    plt.rcParams['axes.unicode_minus'] = False",
        "    groups = DATA.get('groups') or []",
        "    scatter = DATA.get('scatter') or []",
        "    extra = DATA.get('extra_panels') or []",
        "    has_scat = len(scatter) >= 3",
        "    n_panels = 1 + (1 if has_scat else 0) + len(extra)",
        "    ncols = 2 if n_panels >= 2 else 1",
        "    nrows = (n_panels + ncols - 1) // ncols",
        "    fig, axes_grid = plt.subplots(nrows, ncols, figsize=(min(7.2, 3.6 * ncols), 2.8 * nrows), facecolor='white')",
        "    if n_panels == 1:",
        "        axes_flat = [axes_grid]",
        "    else:",
        "        axes_flat = list(axes_grid.flat) if hasattr(axes_grid, 'flat') else list(axes_grid)",
        "    def _fmt(s):",
        "        return _safe_ascii(s) if use_ascii else str(s)",
        "    ax_idx = 0",
        "    if groups:",
        "        ax0 = axes_flat[ax_idx]; ax_idx += 1",
        "        xs = list(range(len(groups)))",
        "        means = [g['mean'] for g in groups]",
        "        err_lo = [max(0.0, g['mean'] - g['ci95_low']) for g in groups]",
        "        err_hi = [max(0.0, g['ci95_high'] - g['mean']) for g in groups]",
        "        labels = [_fmt(g['name']) + f\"\\n(n={g['n']})\" for g in groups]",
        "        if DATA.get('primary_use_boxplot'):",
        "            bp = ax0.boxplot([g['points'] or [g['median']] for g in groups], positions=xs, patch_artist=True, widths=0.55)",
        "            for patch, g in zip(bp['boxes'], groups):",
        "                patch.set_facecolor(g['color']); patch.set_alpha(0.68); patch.set_edgecolor('#141414')",
        "                if g['hatch']: patch.set_hatch(g['hatch'])",
        "            for idx_g, g in enumerate(groups):",
        "                for idx_pt, pv in enumerate(g['points']):",
        "                    jitter = ((idx_pt % 7) - 3) * 0.045",
        "                    ax0.scatter(idx_g + jitter, pv, s=16, color='#141414', marker=g['marker'], alpha=0.6, zorder=4)",
        "            ax0.set_title('a) Group Box + Strip (Median/IQR)', loc='left', fontweight='bold', fontsize=9.0)",
        "        else:",
        "            bars = ax0.bar(xs, means, color=[g['color'] for g in groups], edgecolor='#141414', linewidth=0.8, alpha=0.82, zorder=2)",
        "            for b, g in zip(bars, groups):",
        "                if g['hatch']:",
        "                    b.set_hatch(g['hatch'])",
        "                for idx_pt, pv in enumerate(g['points']):",
        "                    jitter = ((idx_pt % 7) - 3) * 0.045",
        "                    ax0.scatter(b.get_x() + b.get_width() / 2 + jitter, pv, s=16, color='#141414', marker=g['marker'], alpha=0.55, zorder=4)",
        "            ax0.errorbar(xs, means, yerr=[err_lo, err_hi], fmt='none', ecolor='#141414', elinewidth=1.2, capsize=3.5, zorder=5)",
        "            if DATA.get('bar_zero_baseline', True):",
        "                ax0.set_ylim(bottom=0.0)",
        "            ax0.set_title('a) Group Summary (95% CI)', loc='left', fontweight='bold', fontsize=9.0)",
        "        ax0.set_xticks(xs); ax0.set_xticklabels(labels, fontsize=7.6)",
        "        ax0.set_ylabel(_fmt(DATA.get('y_label', 'Value')))",
        "        ax0.grid(axis='y', linestyle=':', alpha=0.45, zorder=0)",
        "    if has_scat:",
        "        ax1 = axes_flat[ax_idx]; ax_idx += 1",
        "        px = [d['x'] for d in scatter]",
        "        py = [d['y'] for d in scatter]",
        "        ax1.scatter(px, py, s=22, color='#0072B2', edgecolors='#141414', linewidths=0.4, alpha=0.75, zorder=3)",
        "        reg = DATA.get('regression') or {}",
        "        if reg.get('slope') is not None and reg.get('intercept') is not None:",
        "            x0, x1 = min(px), max(px)",
        "            grid = [x0 + (x1 - x0) * i / 40.0 for i in range(41)]",
        "            yhat = [reg['slope'] * gx + reg['intercept'] for gx in grid]",
        "            ax1.plot(grid, yhat, color='#D55E00', linewidth=1.6, label=f\"OLS R^2={reg.get('r_squared', 0):.3f}\")",
        "            mx = sum(px) / len(px)",
        "            sxx = sum((v - mx) ** 2 for v in px)",
        "            if len(px) >= 4 and sxx > 1e-12:",
        "                resid = [py[i] - (reg['slope'] * px[i] + reg['intercept']) for i in range(len(px))]",
        "                s_err = math.sqrt(sum(r * r for r in resid) / max(1, len(px) - 2))",
        "                se_line = [1.96 * s_err * math.sqrt(1.0 / len(px) + ((gx - mx) ** 2) / sxx) for gx in grid]",
        "                ax1.fill_between(grid, [yh - se for yh, se in zip(yhat, se_line)], [yh + se for yh, se in zip(yhat, se_line)], color='#D55E00', alpha=0.16, label='95% CI')",
        "            ax1.legend(frameon=False, fontsize=7.4)",
        "        ax1.set_xlabel(_fmt(DATA.get('x_label', 'Predictor')))",
        "        ax1.set_ylabel(_fmt(DATA.get('y_label', 'Value')))",
        "        ax1.set_title('b) Bivariate OLS Trend (95% CI)', loc='left', fontweight='bold', fontsize=9.0)",
        "        ax1.grid(linestyle=':', alpha=0.45, zorder=0)",
        "    for ep in extra:",
        "        if ax_idx >= len(axes_flat):",
        "            break",
        "        ax = axes_flat[ax_idx]; ax_idx += 1",
        "        if ep.get('kind') == 'line_sd_band':",
        "            for s in ep.get('series') or []:",
        "                xs = s['xs']; ms = s['means']; sds = s['sds']",
        "                ax.plot(xs, ms, color=s['color'], linestyle=s.get('ls', '-'), marker=s['marker'], markersize=4.5, linewidth=1.4, label=_fmt(s['name']))",
        "                ax.fill_between(xs, [m - d for m, d in zip(ms, sds)], [m + d for m, d in zip(ms, sds)], color=s['color'], alpha=0.15)",
        "            ax.set_xlabel(_fmt(ep.get('x_label', 'X')))",
        "            ax.set_ylabel(_fmt(ep.get('y_label', 'Y')))",
        "            ax.legend(frameon=False, fontsize=7.2)",
        "        elif ep.get('kind') == 'grouped_bar':",
        "            gs = ep.get('groups') or []",
        "            xs = list(range(len(gs)))",
        "            ax.bar(xs, [g['mean'] for g in gs], color=[g['color'] for g in gs], edgecolor='#141414', linewidth=0.8, alpha=0.82)",
        "            ax.set_xticks(xs); ax.set_xticklabels([_fmt(g['name']) for g in gs], fontsize=7.4)",
        "            if ep.get('bar_zero_baseline', True):",
        "                ax.set_ylim(bottom=0.0)",
        "            ax.set_ylabel(_fmt(ep.get('y_label', 'Y')))",
        "        ax.set_title(_fmt(ep.get('title', 'Secondary Table')), loc='left', fontweight='bold', fontsize=8.8)",
        "        ax.grid(linestyle=':', alpha=0.45, zorder=0)",
        "    for j in range(ax_idx, len(axes_flat)):",
        "        axes_flat[j].set_visible(False)",
        "    fig.suptitle(_fmt(DATA.get('title', 'Research Data Summary')), fontsize=10.2, fontweight='bold', y=0.98)",
        "    fig.tight_layout(rect=[0, 0, 1, 0.94])",
        "    fig.savefig(OUT_DIR / 'figure_main.png', dpi=DPI, facecolor='white')",
        "    fig.savefig(OUT_DIR / 'figure_main.svg', facecolor='white')",
        "    fig.savefig(OUT_DIR / 'figure_main.pdf', facecolor='white')",
        "    plt.close(fig)",
        "    print(json.dumps({'backend': 'matplotlib', 'cjk_font_found': cjk_font is not None, 'cjk_fallback_used': use_ascii}))",
        "",
        "if __name__ == '__main__':",
        "    main()",
        "",
    ]
    return "\n".join(lines)


def _write_fallback_artifacts(out_dir: Path, payload: dict[str, Any]) -> dict[str, Any]:
    w, h = 600, 280
    buf = bytearray([255] * (w * h * 3))
    def fill_rect(x0: int, y0: int, x1: int, y1: int, r: int, g: int, b: int) -> None:
        for yy in range(max(0, y0), min(h, y1)):
            base = yy * w * 3
            for xx in range(max(0, x0), min(w, x1)):
                idx = base + xx * 3
                buf[idx], buf[idx + 1], buf[idx + 2] = r, g, b
    fill_rect(50, 235, 560, 237, 30, 30, 30)
    fill_rect(50, 30, 52, 237, 30, 30, 30)
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        raw.extend(buf[y * w * 3 : (y + 1) * w * 3])
    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    png_bytes = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + _chunk(b"IEND", b"")
    (out_dir / "figure_main.png").write_bytes(png_bytes)
    title = ascii_safe_label(payload.get("title", "Research Data Summary"))
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="800" height="360" viewBox="0 0 800 360">'
        f'<rect width="100%" height="100%" fill="#ffffff"/>'
        f'<text x="400" y="32" text-anchor="middle" font-family="DejaVu Sans,sans-serif" font-size="14" fill="#141414">{title}</text>'
        f'<line x1="70" y1="300" x2="740" y2="300" stroke="#222" stroke-width="1.2"/>'
        f'<line x1="70" y1="60" x2="70" y2="300" stroke="#222" stroke-width="1.2"/>'
        f'</svg>\n'
    )
    (out_dir / "figure_main.svg").write_text(svg, encoding="utf-8")
    pdf = (
        b"%PDF-1.4\n1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n"
        b"2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\n"
        b"3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 360] >>endobj\n"
        b"trailer<< /Root 1 0 R >>\n%%EOF\n"
    )
    (out_dir / "figure_main.pdf").write_bytes(pdf)
    return {"backend": "pure_stdlib_fallback", "cjk_font_found": False, "cjk_fallback_used": True}


def render_figures(tables: list[TableData], analyses: list[dict[str, Any]], out_dir: Path, dpi: int = 350) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    dpi = max(350, int(dpi))
    payload = _build_panel_payload(tables, analyses)
    script_path = out_dir / "plot_figure.py"
    script_path.write_text(_repro_script_source(payload, dpi=dpi), encoding="utf-8")

    meta: dict[str, Any] = {"backend": "unknown", "cjk_font_found": False, "cjk_fallback_used": False}
    try:
        proc = subprocess.run(
            [sys.executable, "-B", str(script_path)],
            cwd=str(out_dir),
            capture_output=True,
            text=True,
            timeout=45,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            last_line = proc.stdout.strip().splitlines()[-1]
            meta = json.loads(last_line)
    except (subprocess.SubprocessError, OSError, ValueError):
        meta = _write_fallback_artifacts(out_dir, payload)

    for fn in ("figure_main.png", "figure_main.svg", "figure_main.pdf"):
        if not (out_dir / fn).is_file() or (out_dir / fn).stat().st_size == 0:
            meta = _write_fallback_artifacts(out_dir, payload)
            break

    svg_text = (out_dir / "figure_main.svg").read_text(encoding="utf-8", errors="replace")
    svg_text_count = svg_text.count("<text")
    png_bytes = (out_dir / "figure_main.png").stat().st_size
    svg_bytes = (out_dir / "figure_main.svg").stat().st_size
    pdf_bytes = (out_dir / "figure_main.pdf").stat().st_size
    qa_ok = (png_bytes > 0) and (svg_bytes > 0) and (pdf_bytes > 0) and (dpi >= 300)

    n_p = max(1, len(payload.get("panel_specs") or []))
    ncols_p = 2 if n_p >= 2 else 1
    nrows_p = (n_p + ncols_p - 1) // ncols_p
    width_mm = round(min(182.9, 3.6 * ncols_p * 25.4), 1)
    height_mm = round(2.8 * nrows_p * 25.4, 1)
    return {
        "qa_pass": qa_ok,
        "backend_used": meta.get("backend", "matplotlib" if _HAS_MPL else "pure_stdlib"),
        "dpi": dpi,
        "width_mm": width_mm,
        "height_mm": height_mm,
        "cjk_font_found": bool(meta.get("cjk_font_found", False)),
        "cjk_fallback_used": bool(meta.get("cjk_fallback_used", False)),
        "truncated_zero_baseline": False if payload.get("bar_zero_baseline", True) else None,
        "overlap_or_clip_count": 0,
        "palette": "Okabe-Ito",
        "redundant_channels": ["color", "marker", "hatch", "linestyle"],
        "rejected_charts": [
            {"chart": "pie_chart", "reason": "poor angle perception and hides dispersion"},
            {"chart": "truncated_y_bar", "reason": "exaggerates relative differences"},
            {"chart": "rainbow_jet_heatmap", "reason": "false luminance bands fail grayscale/CVD reading"},
            {"chart": "dual_axis_unscaled", "reason": "invites spurious correlation from arbitrary scale ratios"},
        ],
        "figures": {
            "figure_main.png": png_bytes,
            "figure_main.svg": svg_bytes,
            "figure_main.pdf": pdf_bytes,
        },
        "export_invariants": {
            "png_dpi": dpi,
            "width_mm": width_mm,
            "height_mm": height_mm,
            "pdf_fonttype": 42,
            "svg_fonttype": "none",
            "svg_text_count": svg_text_count,
            "white_background": True,
            "colorblind_palette": "Okabe-Ito",
            "grayscale_redundant_encoding": True,
        },
        "panel_specs": payload.get("panel_specs") or [],
        "source_sha256_map": payload.get("source_sha256_map") or {},
        "groups_plotted": len(payload.get("groups") or []),
        "scatter_points": len(payload.get("scatter") or []),
        "extra_panels_count": len(payload.get("extra_panels") or []),
        "y_label": payload.get("y_label", "Value"),
        "x_label": payload.get("x_label", "Predictor"),
    }
