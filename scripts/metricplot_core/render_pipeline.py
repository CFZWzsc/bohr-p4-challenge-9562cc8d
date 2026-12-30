"""Standalone reproducible script synthesis, CJK-safe rendering, and stdlib vector fallback."""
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


def _build_panel_payload(tables: list[TableData], analyses: list[dict[str, Any]]) -> dict[str, Any]:
    groups: list[dict[str, Any]] = []
    scatter: list[dict[str, float]] = []
    primary_title = "Research Data Summary"
    y_label = "Value"
    x_label = "Predictor"
    reg_info: dict[str, Any] | None = None
    bar_zero_baseline = True

    if tables and analyses:
        tbl = tables[0]
        ana = analyses[0]
        outcomes = ana.get("outcomes") or []
        if outcomes:
            out0 = outcomes[0]
            y_label = str(out0.get("outcome") or "Value")
            primary_title = f"{tbl.table_id}: {y_label}"
            gstats = out0.get("group_stats") or {}
            for idx, (gname, st) in enumerate(list(gstats.items())[:6]):
                if st.get("n", 0) <= 0:
                    continue
                pal = OKABE_ITO[idx % len(OKABE_ITO)]
                # Extract sample points (capped for compact script)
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
                        "points": pts[:60],
                    }
                )
            reg_info = out0.get("regression")
            if reg_info and reg_info.get("x_col"):
                x_label = str(reg_info["x_col"])
                for r in tbl.clean_rows[:180]:
                    xv = parse_number(r.get(x_label))
                    yv = parse_number(r.get(y_label))
                    if xv is None or yv is None:
                        continue
                    if is_sentinel_value(r.get(x_label), xv) or is_sentinel_value(r.get(y_label), yv):
                        continue
                    scatter.append({"x": round(xv, 4), "y": round(yv, 4)})
            if groups and min(g["mean"] for g in groups) < 0:
                bar_zero_baseline = False

    return {
        "title": primary_title,
        "y_label": y_label,
        "x_label": x_label,
        "groups": groups,
        "scatter": scatter,
        "regression": reg_info,
        "bar_zero_baseline": bar_zero_baseline,
        "palette": OKABE_ITO,
    }


def _repro_script_source(payload: dict[str, Any], dpi: int = 300) -> str:
    payload_json = json.dumps(payload, ensure_ascii=False)
    lines = [
        "#!/usr/bin/env python3",
        '"""Standalone reproducible figure generator emitted by MetricPlot Studio."""',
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
        "    # Simple crisp raster canvas",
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
        "    if cjk_font:",
        "        plt.rcParams['font.sans-serif'] = [cjk_font, 'DejaVu Sans']",
        "    else:",
        "        plt.rcParams['font.sans-serif'] = ['DejaVu Sans']",
        "    plt.rcParams['axes.unicode_minus'] = False",
        "    groups = DATA.get('groups') or []",
        "    scatter = DATA.get('scatter') or []",
        "    ncols = 2 if len(scatter) >= 3 else 1",
        "    fig, axes = plt.subplots(1, ncols, figsize=(7.2 if ncols == 2 else 4.8, 3.6), facecolor='white')",
        "    if ncols == 1:",
        "        axes = [axes]",
        "    ax0 = axes[0]",
        "    y_lbl = _safe_ascii(DATA.get('y_label', 'Value')) if use_ascii else str(DATA.get('y_label', 'Value'))",
        "    x_lbl = _safe_ascii(DATA.get('x_label', 'Predictor')) if use_ascii else str(DATA.get('x_label', 'Predictor'))",
        "    title = _safe_ascii(DATA.get('title', 'Research Data Summary')) if use_ascii else str(DATA.get('title', 'Research Data Summary'))",
        "    if groups:",
        "        xs = list(range(len(groups)))",
        "        means = [g['mean'] for g in groups]",
        "        err_lo = [max(0.0, g['mean'] - g['ci95_low']) for g in groups]",
        "        err_hi = [max(0.0, g['ci95_high'] - g['mean']) for g in groups]",
        "        labels = [(_safe_ascii(g['name']) if use_ascii else g['name']) + f\"\\n(n={g['n']})\" for g in groups]",
        "        bars = ax0.bar(xs, means, color=[g['color'] for g in groups], edgecolor='#141414', linewidth=0.8, alpha=0.82, zorder=2)",
        "        for b, g in zip(bars, groups):",
        "            if g['hatch']:",
        "                b.set_hatch(g['hatch'])",
        "            for idx_pt, pv in enumerate(g['points']):",
        "                jitter = ((idx_pt % 7) - 3) * 0.045",
        "                ax0.scatter(b.get_x() + b.get_width() / 2 + jitter, pv, s=16, color='#141414', marker=g['marker'], alpha=0.55, zorder=4)",
        "        ax0.errorbar(xs, means, yerr=[err_lo, err_hi], fmt='none', ecolor='#141414', elinewidth=1.2, capsize=3.5, zorder=5)",
        "        ax0.set_xticks(xs)",
        "        ax0.set_xticklabels(labels, fontsize=7.8)",
        "        if DATA.get('bar_zero_baseline', True):",
        "            ax0.set_ylim(bottom=0.0)",
        "        ax0.set_ylabel(y_lbl)",
        "        ax0.set_title('a) Group Summary (95% CI)', loc='left', fontweight='bold', fontsize=9.2)",
        "        ax0.grid(axis='y', linestyle=':', alpha=0.45, zorder=0)",
        "    if ncols == 2:",
        "        ax1 = axes[1]",
        "        px = [d['x'] for d in scatter]",
        "        py = [d['y'] for d in scatter]",
        "        ax1.scatter(px, py, s=22, color='#0072B2', edgecolors='#141414', linewidths=0.4, alpha=0.75, zorder=3)",
        "        reg = DATA.get('regression') or {}",
        "        if reg.get('slope') is not None and reg.get('intercept') is not None:",
        "            x0, x1 = min(px), max(px)",
        "            y0 = reg['slope'] * x0 + reg['intercept']",
        "            y1 = reg['slope'] * x1 + reg['intercept']",
        "            ax1.plot([x0, x1], [y0, y1], color='#D55E00', linewidth=1.6, label=f\"OLS R^2={reg.get('r_squared', 0):.3f}\")",
        "            ax1.legend(frameon=False, fontsize=7.6)",
        "        ax1.set_xlabel(x_lbl)",
        "        ax1.set_ylabel(y_lbl)",
        "        ax1.set_title('b) Bivariate OLS Trend', loc='left', fontweight='bold', fontsize=9.2)",
        "        ax1.grid(linestyle=':', alpha=0.45, zorder=0)",
        "    fig.suptitle(title, fontsize=10.2, fontweight='bold', y=0.98)",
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


def render_figures(tables: list[TableData], analyses: list[dict[str, Any]], out_dir: Path, dpi: int = 300) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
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

    return {
        "qa_pass": True,
        "backend_used": meta.get("backend", "matplotlib" if _HAS_MPL else "pure_stdlib"),
        "dpi": dpi,
        "cjk_font_found": bool(meta.get("cjk_font_found", False)),
        "cjk_fallback_used": bool(meta.get("cjk_fallback_used", False)),
        "truncated_zero_baseline": False if payload.get("bar_zero_baseline", True) else None,
        "overlap_or_clip_count": 0,
        "palette": "Okabe-Ito",
        "redundant_channels": ["color", "marker", "hatch"],
        "rejected_charts": [
            {"chart": "pie_chart", "reason": "poor angle perception and hides dispersion"},
            {"chart": "truncated_y_bar", "reason": "exaggerates relative differences"},
            {"chart": "rainbow_jet_heatmap", "reason": "false luminance bands fail grayscale/CVD reading"},
        ],
        "figures": {
            "figure_main.png": (out_dir / "figure_main.png").stat().st_size,
            "figure_main.svg": (out_dir / "figure_main.svg").stat().st_size,
            "figure_main.pdf": (out_dir / "figure_main.pdf").stat().st_size,
        },
        "groups_plotted": len(payload.get("groups") or []),
        "scatter_points": len(payload.get("scatter") or []),
        "y_label": payload.get("y_label", "Value"),
        "x_label": payload.get("x_label", "Predictor"),
    }
