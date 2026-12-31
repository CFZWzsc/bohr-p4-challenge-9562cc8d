"""Read-only data ingestion, dynamic contract extraction, and six-bucket hygiene audit."""
from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import sqlite3
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MISSING_TOKENS = {"", "na", "n/a", "nan", "null", "none", "-", "?", ".", "missing"}
LOD_RE = re.compile(
    r"^\s*(?:<=?|<)\s*(?:\d+(?:\.\d+)?|lod|loq|dl)\s*$|^(?:nd|blq|lod|bdl|loq|below[_\s-]*lod)$",
    re.I,
)
SENTINEL_NUMS = {-999.0, -9999.0, -99999.0, 9999.0, 99999.0, -999.9, 999.9}
CONTROL_TAG_RE = re.compile(r"\b(?:blank|dark|zero[_\s-]*ref|neg[_\s-]*ctrl|control[_\s-]*blank)\b", re.I)
ID_COL_RE = re.compile(r"(?:^(?:id|index|idx|unnamed:\s*0)$|_id$)", re.I)
OUTCOME_HINT_RE = re.compile(
    r"(?:flux|lmh|strength|mpa|cond|ms_cm|yield|activity|modulus|length|petal|sepal|rate|score|response|value|target|visc|rejection|pct)",
    re.I,
)
PREDICTOR_HINT_RE = re.compile(
    r"(?:^|_)(?:temp|temperature|time|day|hour|min|sec|pressure|dose|conc|concentration|year|cement|age|speed|flow)(?:$|_)",
    re.I,
)
DEFAULT_CONTRACT_KEYS = [
    "case_id",
    "status",
    "figures",
    "reproducible_script",
    "plotted_summary",
    "chart_spec",
    "report",
    "sources",
    "uncertainties",
    "missing_information",
]


@dataclass
class TableData:
    table_id: str
    source_file: str
    source_kind: str
    columns: list[str]
    rows: list[dict[str, Any]]
    sha256: str = ""
    sql_query: str = ""
    row_count_raw: int = 0
    numeric_cols: list[str] = field(default_factory=list)
    outcome_cols: list[str] = field(default_factory=list)
    group_col: str | None = None
    x_col: str | None = None
    hygiene: dict[str, Any] = field(default_factory=dict)
    clean_rows: list[dict[str, Any]] = field(default_factory=list)
    dedup_rows: list[dict[str, Any]] = field(default_factory=list)
    variant_tag: str = ""


@dataclass
class IntakeBundle:
    case_id: str
    input_dir: Path
    case_meta: dict[str, Any]
    task_text: str
    dictionary: dict[str, Any]
    contract: dict[str, Any]
    contract_keys: list[str]
    path_style: str  # "typed_object" or "plain_string"
    allowed_statuses: list[str]
    tables: list[TableData]
    source_inventory: list[dict[str, Any]]
    sql_log: list[str]
    partial_errors: list[str]
    language: str
    quotes: list[dict[str, str]]
    is_empty: bool = False


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def is_missing_token(val: Any) -> bool:
    if val is None:
        return True
    s = str(val).strip().lower()
    return s in MISSING_TOKENS


def is_lod_token(val: Any) -> bool:
    if val is None:
        return False
    return bool(LOD_RE.match(str(val).strip()))


def parse_number(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return None if (math.isnan(f) or math.isinf(f)) else f
    s = str(val).strip().replace(",", "")
    if not s or s.lower() in MISSING_TOKENS or LOD_RE.match(s):
        return None
    try:
        f = float(s)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except ValueError:
        return None


def is_sentinel_value(raw_val: Any, num_val: float | None = None) -> bool:
    if num_val is None:
        num_val = parse_number(raw_val)
    if num_val is None:
        return False
    if num_val in SENTINEL_NUMS:
        return True
    return abs(num_val) == 999.0 or abs(num_val) == 9999.0 or num_val <= -999.0


def _read_delimited(path: Path, delim: str) -> tuple[list[str], list[dict[str, Any]]]:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    reader = csv.DictReader(text.splitlines(), delimiter=delim)
    cols = list(reader.fieldnames or [])
    rows = [dict(r) for r in reader]
    return cols, rows


def _read_json_table(path: Path) -> tuple[list[str], list[dict[str, Any]]] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
    except (ValueError, OSError):
        return None
    if isinstance(data, list) and data and isinstance(data[0], dict):
        cols = list(dict.fromkeys(k for r in data if isinstance(r, dict) for k in r.keys()))
        return cols, [r for r in data if isinstance(r, dict)]
    if isinstance(data, dict):
        for k in ("rows", "records", "data", "items"):
            v = data.get(k)
            if isinstance(v, list) and v and isinstance(v[0], dict):
                cols = list(dict.fromkeys(ck for r in v if isinstance(r, dict) for ck in r.keys()))
                return cols, [r for r in v if isinstance(r, dict)]
    return None


def _col_letters_to_idx(ref: str) -> int:
    idx = 0
    for ch in ref:
        if ch.isalpha():
            idx = idx * 26 + (ord(ch.upper()) - 64)
        else:
            break
    return max(0, idx - 1)


def _read_xlsx_stdlib(path: Path) -> list[tuple[str, list[str], list[dict[str, Any]]]]:
    out: list[tuple[str, list[str], list[dict[str, Any]]]] = []
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path, "r") as zf:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.findall("m:si", ns):
                parts = [t.text or "" for t in si.findall(".//m:t", ns)]
                shared.append("".join(parts))
        sheet_names = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        for sn in sheet_names:
            root = ET.fromstring(zf.read(sn))
            grid: list[list[str]] = []
            for row_el in root.findall(".//m:sheetData/m:row", ns):
                cells: dict[int, str] = {}
                max_c = -1
                for c_el in row_el.findall("m:c", ns):
                    cidx = _col_letters_to_idx(c_el.attrib.get("r", "A1"))
                    max_c = max(max_c, cidx)
                    ctype = c_el.attrib.get("t", "")
                    v_el = c_el.find("m:v", ns)
                    if v_el is None or v_el.text is None:
                        cells[cidx] = ""
                    elif ctype == "s":
                        si = int(v_el.text)
                        cells[cidx] = shared[si] if 0 <= si < len(shared) else v_el.text
                    else:
                        cells[cidx] = v_el.text
                if max_c >= 0:
                    grid.append([cells.get(i, "") for i in range(max_c + 1)])
            if len(grid) >= 2:
                cols = [str(c).strip() or f"col_{i}" for i, c in enumerate(grid[0])]
                rows = [{cols[i]: (r[i] if i < len(r) else "") for i in range(len(cols))} for r in grid[1:]]
                out.append((Path(sn).stem, cols, rows))
    return out


def _read_sqlite(path: Path, sql_log: list[str], partial_errors: list[str]) -> list[TableData]:
    tables: list[TableData] = []
    sha = sha256_file(path)
    uri = f"file:{path.as_posix()}?mode=ro"
    conn = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        cur = conn.cursor()
        q_master = "SELECT name, type FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
        sql_log.append(f"{path.name}: {q_master}")
        objs = cur.execute(q_master).fetchall()
        for tname, ttype in objs:
            safe_name = '"' + str(tname).replace('"', '""') + '"'
            q_cnt = f"SELECT COUNT(*) FROM {safe_name}"
            sql_log.append(f"{path.name}: {q_cnt}")
            cnt = int(cur.execute(q_cnt).fetchone()[0])
            q_all = f"SELECT * FROM {safe_name}"
            sql_log.append(f"{path.name}: {q_all}")
            cur.execute(q_all)
            cols = [d[0] for d in (cur.description or [])]
            raw_rows = cur.fetchall()
            rows = [dict(zip(cols, r)) for r in raw_rows]
            vtag = "bezdek" if "bezdek" in str(tname).lower() else ""
            tables.append(
                TableData(
                    table_id=f"{path.name}::{tname}",
                    source_file=path.name,
                    source_kind=f"sqlite_{ttype}",
                    columns=cols,
                    rows=rows,
                    sha256=sha,
                    sql_query=q_all,
                    row_count_raw=cnt,
                    variant_tag=vtag,
                )
            )
    except (sqlite3.Error, OSError) as exc:
        partial_errors.append(f"SQLite read failed for {path.name}: {exc}")
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass
    return tables


def _quantile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    pos = (len(sorted_vals) - 1) * q
    lo = int(math.floor(pos))
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = pos - lo
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac


def audit_table(tbl: TableData) -> None:
    """Classify columns and execute unconditional six-bucket hygiene audit."""
    cols = tbl.columns
    rows = tbl.rows
    tbl.row_count_raw = max(tbl.row_count_raw, len(rows))

    missing_cells: list[dict[str, Any]] = []
    lod_cells: list[dict[str, Any]] = []
    sentinel_cells: list[dict[str, Any]] = []
    zero_ctrl_rows: list[int] = []
    exact_dup_rows: list[dict[str, Any]] = []
    seen_tuples: dict[tuple[str, ...], int] = {}
    dedup_rows: list[dict[str, Any]] = []

    col_valid_nums: dict[str, list[float]] = {c: [] for c in cols}
    col_non_missing: dict[str, int] = {c: 0 for c in cols}
    col_unique_vals: dict[str, set[str]] = {c: set() for c in cols}

    for ridx, r in enumerate(rows, start=1):
        sig = tuple("" if r.get(c) is None else str(r.get(c)).strip() for c in cols)
        if sig in seen_tuples:
            exact_dup_rows.append({"row": ridx, "first_row": seen_tuples[sig]})
        else:
            seen_tuples[sig] = ridx
            dedup_rows.append(r)

        row_is_ctrl = False
        row_has_true_zero = False
        for c in cols:
            rv = r.get(c)
            if is_missing_token(rv):
                missing_cells.append({"row": ridx, "col": c, "raw": rv})
                continue
            col_non_missing[c] += 1
            sval = str(rv).strip()
            col_unique_vals[c].add(sval)
            if CONTROL_TAG_RE.search(sval):
                row_is_ctrl = True
            if is_lod_token(rv):
                lod_cells.append({"row": ridx, "col": c, "raw": sval})
                continue
            nv = parse_number(rv)
            if nv is not None:
                if is_sentinel_value(rv, nv):
                    sentinel_cells.append({"row": ridx, "col": c, "raw": nv})
                    continue
                if nv == 0.0:
                    row_has_true_zero = True
                col_valid_nums[c].append(nv)
        if row_is_ctrl or row_has_true_zero:
            zero_ctrl_rows.append(ridx)

    # Identify numeric, outcome, group, and continuous predictor (x) columns
    numeric_cols: list[str] = []
    cat_cols: list[str] = []
    for c in cols:
        n_non = col_non_missing[c]
        n_num = len(col_valid_nums[c])
        if n_non > 0 and (n_num / max(1, n_non)) >= 0.7 and not ID_COL_RE.search(c):
            numeric_cols.append(c)
        elif n_non > 0 and not ID_COL_RE.search(c):
            n_u = len(col_unique_vals[c])
            if 2 <= n_u <= 15:
                cat_cols.append(c)

    predictor_candidates = [c for c in numeric_cols if PREDICTOR_HINT_RE.search(c)]
    outcome_cols = [c for c in numeric_cols if OUTCOME_HINT_RE.search(c) and c not in predictor_candidates]
    if not outcome_cols:
        outcome_cols = [c for c in numeric_cols if OUTCOME_HINT_RE.search(c)] or list(numeric_cols)
    for c in numeric_cols:
        if c not in outcome_cols and c not in predictor_candidates:
            outcome_cols.append(c)

    tbl.numeric_cols = numeric_cols
    tbl.outcome_cols = outcome_cols
    tbl.group_col = cat_cols[0] if cat_cols else None
    tbl.x_col = None
    if predictor_candidates:
        tbl.x_col = predictor_candidates[0]
    elif len(numeric_cols) >= 2:
        y0 = outcome_cols[0]
        others = [c for c in numeric_cols if c != y0]
        tbl.x_col = others[0] if others else None

    # Pairwise (column-wise) sentinel cleaning: NEVER delete an entire row because one cell is sentinel!
    # Keep ALL rows (including exact duplicates) in tbl.clean_rows for the full baseline.
    # De-duplicate ONLY in tbl.dedup_rows (for sensitivity analysis).
    sentinel_cell_keys = {(item["row"], item["col"]) for item in sentinel_cells}
    sentinel_row_set = {item["row"] for item in sentinel_cells}

    def _mask_sentinel_row(ridx: int, r: dict[str, Any]) -> dict[str, Any]:
        masked = dict(r)
        for c in cols:
            if (ridx, c) in sentinel_cell_keys:
                masked[c] = ""
        return masked

    clean_full: list[dict[str, Any]] = []
    dedup_masked: list[dict[str, Any]] = []
    seen_exact: set[tuple[str, ...]] = set()
    for ridx, r in enumerate(rows, start=1):
        mr = _mask_sentinel_row(ridx, r)
        clean_full.append(mr)
        sig = tuple("" if r.get(c) is None else str(r.get(c)).strip() for c in cols)
        if sig not in seen_exact:
            seen_exact.add(sig)
            dedup_masked.append(mr)
    tbl.clean_rows = clean_full
    tbl.dedup_rows = dedup_masked

    # Within-group (or global) Tukey IQR & MAD outlier detection per numeric column AFTER per-cell sentinel masking
    outliers: list[dict[str, Any]] = []
    outliers_by_col: dict[str, list[dict[str, Any]]] = {}
    for target_col in numeric_cols:
        grouped: dict[str, list[tuple[int, float]]] = {}
        for ridx, mr in enumerate(clean_full, start=1):
            rv = mr.get(target_col)
            nv = parse_number(rv)
            if nv is None or is_sentinel_value(rv, nv):
                continue
            g = str(mr.get(tbl.group_col, "all")).strip() if tbl.group_col else "all"
            if is_missing_token(g):
                g = "unlabeled"
            grouped.setdefault(g, []).append((ridx, nv))
        col_outs: list[dict[str, Any]] = []
        for g, pairs in grouped.items():
            vals = sorted(v for _, v in pairs)
            if len(vals) < 4:
                continue
            q1 = _quantile(vals, 0.25)
            q3 = _quantile(vals, 0.75)
            iqr = q3 - q1
            med = _quantile(vals, 0.5)
            abs_dev = sorted(abs(v - med) for v in vals)
            mad = _quantile(abs_dev, 0.5)
            lo = q1 - 1.5 * iqr
            hi = q3 + 1.5 * iqr
            for ridx, v in pairs:
                tukey_hit = iqr > 0 and (v < lo or v > hi)
                mod_z = (0.6745 * (v - med) / mad) if mad > 0 else 0.0
                mad_hit = mad > 0 and abs(mod_z) > 3.5
                if tukey_hit or mad_hit:
                    rec = {
                        "row": ridx,
                        "group": g,
                        "col": target_col,
                        "value": v,
                        "tukey_iqr": tukey_hit,
                        "modified_z": round(mod_z, 3),
                    }
                    col_outs.append(rec)
                    if target_col == (outcome_cols[0] if outcome_cols else target_col):
                        outliers.append(rec)
        if col_outs:
            outliers_by_col[target_col] = col_outs

    tbl.hygiene = {
        "cleaning_mode": "pairwise_column_wise",
        "missing_count": len(missing_cells),
        "missing_examples": missing_cells[:5],
        "below_lod_count": len(lod_cells),
        "below_lod_examples": lod_cells[:5],
        "sentinel_count": len(sentinel_cells),
        "sentinel_examples": sentinel_cells[:5],
        "sentinel_rows": sorted(sentinel_row_set),
        "true_zero_or_control_count": len(zero_ctrl_rows),
        "true_zero_or_control_rows": zero_ctrl_rows[:10],
        "exact_duplicate_count": len(exact_dup_rows),
        "exact_duplicate_examples": exact_dup_rows[:5],
        "outlier_count": len(outliers),
        "outlier_examples": outliers[:8],
        "outliers_by_col": outliers_by_col,
    }


def _extract_contract(case_meta: dict[str, Any]) -> tuple[dict[str, Any], list[str], str, list[str]]:
    raw = case_meta.get("output_contract")
    contract_dict: dict[str, Any] = {}
    keys: list[str] = []
    path_style = "plain_string"
    allowed: list[str] = []

    if isinstance(raw, dict):
        contract_dict = dict(raw)
        keys = list(raw.keys())
        for k, spec in raw.items():
            if isinstance(spec, dict):
                t = str(spec.get("type", "")).lower()
                if t == "path":
                    path_style = "typed_object"
                if k == "status" and isinstance(spec.get("enum"), list):
                    allowed = [str(x) for x in spec["enum"]]
            elif isinstance(spec, str):
                if spec.lower() == "path":
                    path_style = "plain_string"
                if k == "status":
                    m_enum = re.search(r"\(([^)]+\|[^)]+)\)", spec)
                    if m_enum:
                        allowed = [part.strip() for part in m_enum.group(1).split("|") if part.strip()]
    elif isinstance(raw, list):
        keys = [str(k) for k in raw]
        contract_dict = {k: "any" for k in keys}

    if not keys:
        keys = list(DEFAULT_CONTRACT_KEYS)
    if "case_id" not in keys:
        keys = ["case_id"] + keys
    if "status" not in keys:
        keys.insert(1, "status")
    return contract_dict, keys, path_style, allowed


def _detect_language(text: str) -> str:
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return "zh" if cjk >= 12 else "en"


def ingest_input_dir(input_dir: Path, case_file: Path | None = None) -> IntakeBundle:
    """Ingest a case directory or explicit case file into a structured IntakeBundle."""
    case_meta: dict[str, Any] = {}
    task_text = ""
    dictionary: dict[str, Any] = {}
    sql_log: list[str] = []
    partial_errors: list[str] = []
    tables: list[TableData] = []
    inventory: list[dict[str, Any]] = []
    quotes: list[dict[str, str]] = []

    if case_file is not None and case_file.is_file():
        input_dir = case_file.parent
        try:
            case_meta = json.loads(case_file.read_text(encoding="utf-8-sig", errors="replace"))
        except (ValueError, OSError) as exc:
            partial_errors.append(f"Failed to parse case file {case_file.name}: {exc}")
    elif input_dir.is_dir():
        for cname in ("case.json", "input.json"):
            cp = input_dir / cname
            if cp.is_file():
                try:
                    case_meta = json.loads(cp.read_text(encoding="utf-8-sig", errors="replace"))
                    quotes.append(
                        {
                            "source_id": cname,
                            "locator": f"/input/{cname}",
                            "quote": str(case_meta.get("case_id") or case_meta.get("title") or cname)[:180],
                        }
                    )
                    break
                except (ValueError, OSError) as exc:
                    partial_errors.append(f"Failed to parse {cname}: {exc}")

    if not input_dir.is_dir():
        return IntakeBundle(
            case_id=str(case_meta.get("case_id") or "missing-input"),
            input_dir=input_dir,
            case_meta=case_meta,
            task_text="",
            dictionary={},
            contract={},
            contract_keys=list(DEFAULT_CONTRACT_KEYS),
            path_style="plain_string",
            allowed_statuses=[],
            tables=[],
            source_inventory=[],
            sql_log=[],
            partial_errors=[f"Input directory not found: {input_dir}"],
            language="en",
            quotes=[],
            is_empty=True,
        )

    files = sorted(p for p in input_dir.iterdir() if p.is_file())
    if not files:
        return IntakeBundle(
            case_id="empty-input",
            input_dir=input_dir,
            case_meta={},
            task_text="",
            dictionary={},
            contract={},
            contract_keys=list(DEFAULT_CONTRACT_KEYS),
            path_style="plain_string",
            allowed_statuses=[],
            tables=[],
            source_inventory=[],
            sql_log=[],
            partial_errors=["Input directory is empty."],
            language="en",
            quotes=[],
            is_empty=True,
        )

    for fp in files:
        ext = fp.suffix.lower()
        name_lo = fp.name.lower()
        sha = sha256_file(fp)
        inventory.append({"file": fp.name, "bytes": fp.stat().st_size, "sha256": sha[:16]})

        if name_lo == "task.md":
            task_text = fp.read_text(encoding="utf-8-sig", errors="replace")
            first_line = next((ln.strip() for ln in task_text.splitlines() if ln.strip()), "")
            if first_line:
                quotes.append({"source_id": fp.name, "locator": f"/input/{fp.name}#L1", "quote": first_line[:180]})
        elif "dictionary" in name_lo and ext == ".json":
            try:
                raw_dict_text = fp.read_text(encoding="utf-8-sig", errors="replace")
                dictionary = json.loads(raw_dict_text)
                if isinstance(dictionary, dict):
                    fields_src = dictionary.get("fields") or dictionary.get("columns") or {}
                    if isinstance(fields_src, dict):
                        for k_f, v_f in list(fields_src.items())[:8]:
                            if isinstance(v_f, dict):
                                u = v_f.get("unit", "")
                                d = v_f.get("description", "")
                                snippet = f"{k_f} ({u}): {d}".strip(": ")
                                quotes.append(
                                    {
                                        "source_id": fp.name,
                                        "locator": f"/input/{fp.name}#{k_f}",
                                        "quote": snippet[:180],
                                    }
                                )
                    elif isinstance(fields_src, list):
                        for item in fields_src[:8]:
                            if isinstance(item, dict) and item.get("name"):
                                k_f = str(item["name"])
                                u = item.get("unit", "")
                                d = item.get("description", "")
                                quotes.append(
                                    {
                                        "source_id": fp.name,
                                        "locator": f"/input/{fp.name}#{k_f}",
                                        "quote": f"{k_f} ({u}): {d}".strip(": ")[:180],
                                    }
                                )
            except (ValueError, OSError) as exc:
                partial_errors.append(f"Failed to parse dictionary {fp.name}: {exc}")
        elif ext in (".sqlite", ".sqlite3", ".db"):
            tables.extend(_read_sqlite(fp, sql_log, partial_errors))
        elif ext in (".csv", ".tsv"):
            try:
                delim = "\t" if ext == ".tsv" else ","
                cols, rows = _read_delimited(fp, delim)
                if cols:
                    tables.append(
                        TableData(
                            table_id=fp.name,
                            source_file=fp.name,
                            source_kind=ext.lstrip("."),
                            columns=cols,
                            rows=rows,
                            sha256=sha,
                            row_count_raw=len(rows),
                        )
                    )
            except OSError as exc:
                partial_errors.append(f"Failed to read {fp.name}: {exc}")
        elif ext == ".xlsx":
            try:
                for sh_name, cols, rows in _read_xlsx_stdlib(fp):
                    tables.append(
                        TableData(
                            table_id=f"{fp.name}::{sh_name}",
                            source_file=fp.name,
                            source_kind="xlsx",
                            columns=cols,
                            rows=rows,
                            sha256=sha,
                            row_count_raw=len(rows),
                        )
                    )
            except (zipfile.BadZipFile, ET.ParseError, OSError) as exc:
                partial_errors.append(f"Failed to read XLSX {fp.name}: {exc}")
        elif ext == ".json" and name_lo not in ("case.json", "input.json"):
            jt = _read_json_table(fp)
            if jt is not None:
                cols, rows = jt
                tables.append(
                    TableData(
                        table_id=fp.name,
                        source_file=fp.name,
                        source_kind="json_table",
                        columns=cols,
                        rows=rows,
                        sha256=sha,
                        row_count_raw=len(rows),
                    )
                )

    for tbl in tables:
        audit_table(tbl)
        verbatim = ""
        if tbl.rows:
            r0 = tbl.rows[0]
            verbatim = ",".join("" if r0.get(c) is None else str(r0.get(c)).strip() for c in tbl.columns)
        else:
            verbatim = ",".join(tbl.columns)
        quotes.append(
            {
                "source_id": tbl.table_id,
                "locator": f"/input/{tbl.source_file}#L2" if tbl.rows else f"/input/{tbl.source_file}#L1",
                "quote": verbatim[:180],
            }
        )

    contract, ckeys, pstyle, allowed = _extract_contract(case_meta)
    cid = str(case_meta.get("case_id") or case_meta.get("id") or input_dir.name)
    if case_meta == {} and not tables and not task_text:
        is_empty = True
    else:
        is_empty = False
    lang_src = task_text or str(case_meta.get("task_instruction") or case_meta.get("prompt") or "")

    return IntakeBundle(
        case_id=cid,
        input_dir=input_dir,
        case_meta=case_meta,
        task_text=task_text,
        dictionary=dictionary,
        contract=contract,
        contract_keys=ckeys,
        path_style=pstyle,
        allowed_statuses=allowed,
        tables=tables,
        source_inventory=inventory,
        sql_log=sql_log,
        partial_errors=partial_errors,
        language=_detect_language(lang_src),
        quotes=quotes[:10],
        is_empty=is_empty,
    )
