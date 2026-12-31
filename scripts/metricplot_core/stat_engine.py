"""Dual-path statistical engine with pure-stdlib fallback and sensitivity analysis."""
from __future__ import annotations

import math
import re
from typing import Any

from .ingest_audit import CONTROL_TAG_RE, TableData, is_missing_token, is_sentinel_value, parse_number

try:
    import numpy as _np  # type: ignore
except ImportError:  # pragma: no cover
    _np = None

try:
    from scipy import stats as _scipy_stats  # type: ignore
except ImportError:  # pragma: no cover
    _scipy_stats = None

BARE_NS_RE = re.compile(r"\b(?:NS|n\.s\.)\b")
EXACT_P_RE = re.compile(r"p\s*(?:=|<=|>=|<|>)\s*(?:\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)", re.I)


def backend_label() -> str:
    if _scipy_stats is not None and _np is not None:
        return "numpy_scipy"
    return "pure_stdlib"


def _betacf(a: float, b: float, x: float) -> float:
    max_it = 200
    eps = 3.0e-12
    fpmin = 1.0e-30
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, max_it + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        c = 1.0 + aa / (c if abs(c) >= fpmin else fpmin)
        d = 1.0 / (d if abs(d) >= fpmin else fpmin)
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        c = 1.0 + aa / (c if abs(c) >= fpmin else fpmin)
        d = 1.0 / (d if abs(d) >= fpmin else fpmin)
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def betainc_reg(a: float, b: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    lbeta = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
    front = math.exp(lbeta + a * math.log(x) + b * math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def gammainc_upper(a: float, x: float) -> float:
    if x <= 0.0:
        return 1.0
    if x < a + 1.0:
        # Series for lower incomplete gamma
        ap = a
        summ = 1.0 / a
        del_v = summ
        for _ in range(200):
            ap += 1.0
            del_v *= x / ap
            summ += del_v
            if abs(del_v) < abs(summ) * 1e-12:
                break
        lower = summ * math.exp(-x + a * math.log(x) - math.lgamma(a))
        return max(0.0, min(1.0, 1.0 - lower))
    b = x + 1.0 - a
    c = 1.0 / 1e-30
    d = 1.0 / b
    h = d
    for i in range(1, 200):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < 1e-30:
            d = 1e-30
        c = b + an / c
        if abs(c) < 1e-30:
            c = 1e-30
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-12:
            break
    return max(0.0, min(1.0, math.exp(-x + a * math.log(x) - math.lgamma(a)) * h))


def t_two_sided_p(t_val: float, df: float) -> float:
    if df <= 0.0 or math.isnan(t_val):
        return 1.0
    if _scipy_stats is not None:
        return float(2.0 * _scipy_stats.t.sf(abs(t_val), df))
    x = df / (df + t_val * t_val)
    return max(1e-300, min(1.0, betainc_reg(0.5 * df, 0.5, x)))


def f_upper_p(f_val: float, df1: float, df2: float) -> float:
    if f_val <= 0.0 or df1 <= 0.0 or df2 <= 0.0:
        return 1.0
    if _scipy_stats is not None:
        return float(_scipy_stats.f.sf(f_val, df1, df2))
    x = df2 / (df2 + df1 * f_val)
    return max(1e-300, min(1.0, betainc_reg(0.5 * df2, 0.5 * df1, x)))


def chi2_upper_p(stat: float, df: float) -> float:
    if stat <= 0.0 or df <= 0.0:
        return 1.0
    if _scipy_stats is not None:
        return float(_scipy_stats.chi2.sf(stat, df))
    return max(1e-300, min(1.0, gammainc_upper(0.5 * df, 0.5 * stat)))


def t_crit_95(df: float) -> float:
    if df <= 0.0:
        return 1.96
    if _scipy_stats is not None:
        return float(_scipy_stats.t.ppf(0.975, df))
    # Cornish-Fisher / simple table approximation
    if df >= 120:
        return 1.98
    return 1.96 + 2.38 / df + 2.1 / (df * df)


def mean_sd(vals: list[float]) -> tuple[float, float]:
    n = len(vals)
    if n == 0:
        return 0.0, 0.0
    mu = sum(vals) / n
    if n < 2:
        return mu, 0.0
    var = sum((v - mu) ** 2 for v in vals) / (n - 1)
    return mu, math.sqrt(max(0.0, var))


def quantile(vals_sorted: list[float], q: float) -> float:
    if not vals_sorted:
        return 0.0
    pos = (len(vals_sorted) - 1) * q
    lo = int(math.floor(pos))
    hi = min(len(vals_sorted) - 1, lo + 1)
    return vals_sorted[lo] + (vals_sorted[hi] - vals_sorted[lo]) * (pos - lo)


def describe(vals: list[float]) -> dict[str, Any]:
    n = len(vals)
    if n == 0:
        return {"n": 0, "mean": None, "sd": None, "sem": None, "median": None, "iqr": None, "ci95_low": None, "ci95_high": None}
    mu, sd = mean_sd(vals)
    sem = sd / math.sqrt(n) if n > 0 else 0.0
    s = sorted(vals)
    med = quantile(s, 0.5)
    q1 = quantile(s, 0.25)
    q3 = quantile(s, 0.75)
    half = t_crit_95(max(1.0, float(n - 1))) * sem if n >= 2 else 0.0
    return {
        "n": n,
        "mean": round(mu, 4),
        "sd": round(sd, 4),
        "sem": round(sem, 4),
        "median": round(med, 4),
        "q1": round(q1, 4),
        "q3": round(q3, 4),
        "iqr": round(q3 - q1, 4),
        "ci95_low": round(mu - half, 4),
        "ci95_high": round(mu + half, 4),
        "min": round(s[0], 4),
        "max": round(s[-1], 4),
    }


def normality_test(vals: list[float]) -> dict[str, Any]:
    n = len(vals)
    if n < 3:
        return {"method": "skipped", "stat": None, "p_value": None, "note": "n<3"}
    if _scipy_stats is not None and 3 <= n <= 5000:
        mu, sd = mean_sd(vals)
        if sd == 0.0:
            return {"method": "shapiro", "stat": 1.0, "p_value": 1.0, "note": "zero_variance"}
        st, pv = _scipy_stats.shapiro(vals)
        return {"method": "shapiro", "stat": round(float(st), 4), "p_value": float(pv)}
    # Jarque-Bera fallback
    mu, sd = mean_sd(vals)
    if sd == 0.0:
        return {"method": "jarque_bera", "stat": 0.0, "p_value": 1.0}
    m3 = sum(((v - mu) / sd) ** 3 for v in vals) / n
    m4 = sum(((v - mu) / sd) ** 4 for v in vals) / n
    jb = (n / 6.0) * (m3 * m3 + 0.25 * (m4 - 3.0) ** 2)
    return {"method": "jarque_bera", "stat": round(jb, 4), "p_value": chi2_upper_p(jb, 2.0)}


def levene_brown_forsythe(groups: list[list[float]]) -> dict[str, Any]:
    """Brown-Forsythe Levene variance homogeneity test guarded strictly at n >= 3 per group."""
    eligible = [g for g in groups if len(g) >= 3]
    if len(eligible) < 2 or len(eligible) != len(groups):
        return {
            "method": "levene_brown_forsythe",
            "stat": None,
            "p_value": None,
            "guarded": True,
            "note": "requires >=2 groups each with n>=3",
        }
    if _scipy_stats is not None:
        st, pv = _scipy_stats.levene(*eligible, center="median")
        if math.isnan(float(st)) or math.isnan(float(pv)):
            return {"method": "levene_brown_forsythe", "stat": 0.0, "p_value": 1.0, "note": "degenerate"}
        return {"method": "levene_brown_forsythe", "stat": round(float(st), 4), "p_value": float(pv)}
    # Pure stdlib Brown-Forsythe
    z_groups: list[list[float]] = []
    for g in eligible:
        med = quantile(sorted(g), 0.5)
        z_groups.append([abs(x - med) for x in g])
    all_z = [z for zg in z_groups for z in zg]
    grand = sum(all_z) / len(all_z)
    k = len(z_groups)
    n_tot = len(all_z)
    ss_between = sum(len(zg) * (sum(zg) / len(zg) - grand) ** 2 for zg in z_groups)
    ss_within = sum((z - (sum(zg) / len(zg))) ** 2 for zg in z_groups for z in zg)
    if ss_within <= 1e-18:
        return {"method": "levene_brown_forsythe", "stat": 0.0, "p_value": 1.0, "note": "zero_within_ss"}
    f_val = (ss_between / (k - 1)) / (ss_within / (n_tot - k))
    return {"method": "levene_brown_forsythe", "stat": round(f_val, 4), "p_value": f_upper_p(f_val, float(k - 1), float(n_tot - k))}


def _ranks(vals: list[float]) -> list[float]:
    order = sorted(range(len(vals)), key=lambda i: vals[i])
    ranks = [0.0] * len(vals)
    i = 0
    while i < len(vals):
        j = i
        while j + 1 < len(vals) and vals[order[j + 1]] == vals[order[i]]:
            j += 1
        avg_r = 0.5 * (i + j) + 1.0
        for m in range(i, j + 1):
            ranks[order[m]] = avg_r
        i = j + 1
    return ranks


def welch_t(a: list[float], b: list[float]) -> dict[str, Any]:
    na, nb = len(a), len(b)
    if na < 2 or nb < 2:
        return {"method": "welch_t", "stat": None, "df": None, "p_value": None, "hedges_g": None, "note": "n<2"}
    ma, sa = mean_sd(a)
    mb, sb = mean_sd(b)
    va, vb = sa * sa, sb * sb
    se2 = va / na + vb / nb
    if se2 <= 1e-18:
        t_val, df, pv = 0.0, float(na + nb - 2), 1.0
    else:
        t_val = (ma - mb) / math.sqrt(se2)
        num = se2 * se2
        den = (va / na) ** 2 / max(1, na - 1) + (vb / nb) ** 2 / max(1, nb - 1)
        df = num / den if den > 1e-18 else float(na + nb - 2)
        pv = t_two_sided_p(t_val, df)
    sp = math.sqrt((((na - 1) * va) + ((nb - 1) * vb)) / max(1, na + nb - 2))
    d = (ma - mb) / sp if sp > 1e-18 else 0.0
    j_corr = 1.0 - 3.0 / max(1.0, 4.0 * (na + nb - 2) - 1.0)
    g = d * j_corr
    se_g = math.sqrt((na + nb) / (na * nb) + (g * g) / max(1.0, 2.0 * (na + nb)))
    g_ci_lo = g - 1.96 * se_g
    g_ci_hi = g + 1.96 * se_g
    # Cliff's delta
    greater = sum(1 for xa in a for xb in b if xa > xb)
    less = sum(1 for xa in a for xb in b if xa < xb)
    cliff = (greater - less) / max(1, na * nb)
    return {
        "method": "welch_t",
        "stat": round(t_val, 4),
        "df": round(df, 2),
        "p_value": pv,
        "hedges_g": round(g, 4),
        "hedges_g_ci95_low": round(g_ci_lo, 4),
        "hedges_g_ci95_high": round(g_ci_hi, 4),
        "cliffs_delta": round(cliff, 4),
    }


def _mann_whitney_two_sided(a: list[float], b: list[float]) -> tuple[float, float, str]:
    na, nb = len(a), len(b)
    has_ties = len(set(a + b)) < (na + nb)
    if _scipy_stats is not None:
        if (not has_ties) and (na + nb <= 50):
            u_st, u_pv = _scipy_stats.mannwhitneyu(a, b, alternative="two-sided", method="exact")
            return round(float(u_st), 4), float(u_pv), "exact_two_sided"
        u_st, u_pv = _scipy_stats.mannwhitneyu(a, b, alternative="two-sided", method="asymptotic", use_continuity=True)
        return round(float(u_st), 4), float(u_pv), "asymptotic_two_sided"
    rk = _ranks(a + b)
    r1 = sum(rk[:na])
    u1 = r1 - na * (na + 1) / 2.0
    u = min(u1, na * nb - u1)
    mu = na * nb / 2.0
    sigma = math.sqrt(na * nb * (na + nb + 1) / 12.0)
    if sigma <= 1e-12:
        return round(u, 4), 1.0, "degenerate"
    z = abs(u - mu) / sigma
    pv = math.erfc(z / math.sqrt(2.0))
    return round(u, 4), max(1e-300, min(1.0, pv)), "asymptotic_two_sided"


def _pairwise_hedges(grouped: dict[str, list[float]]) -> list[dict[str, Any]]:
    names = [g for g, vs in grouped.items() if len(vs) >= 2]
    if len(names) < 2:
        return []
    pairs: list[dict[str, Any]] = []
    p_vals: list[float] = []
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            ga, gb = names[i], names[j]
            va, vb = grouped[ga], grouped[gb]
            ma, sa = mean_sd(va)
            mb, sb = mean_sd(vb)
            # Skip degenerate constant-factor / zero-variance pairs (avoid t=0, p=1 alongside spurious MWU p)
            if sa <= 1e-18 and sb <= 1e-18:
                continue
            wt = welch_t(va, vb)
            mw_u, mw_p, mw_mode = _mann_whitney_two_sided(va, vb)
            pv = wt.get("p_value")
            p_vals.append(float(pv) if isinstance(pv, (int, float)) else 1.0)
            pairs.append(
                {
                    "group_a": ga,
                    "group_b": gb,
                    "n_a": len(va),
                    "n_b": len(vb),
                    "welch_t": wt.get("stat"),
                    "df": wt.get("df"),
                    "p_value": pv,
                    "mann_whitney_u": mw_u,
                    "mann_whitney_p": mw_p,
                    "mann_whitney_method": mw_mode,
                    "hedges_g": wt.get("hedges_g"),
                    "ci95_low": wt.get("hedges_g_ci95_low"),
                    "ci95_high": wt.get("hedges_g_ci95_high"),
                    "cliffs_delta": wt.get("cliffs_delta"),
                }
            )
    qs = bh_fdr(p_vals)
    hs = holm_adjust(p_vals)
    for k in range(len(pairs)):
        pairs[k]["bh_fdr_q"] = _format_adj_p(qs[k])
        pairs[k]["holm_p"] = _format_adj_p(hs[k])
    return pairs


def anova_and_kruskal(groups: list[list[float]]) -> dict[str, Any]:
    valid = [g for g in groups if len(g) >= 2]
    if len(valid) < 2:
        return {"method": "skipped", "stat": None, "p_value": None, "omega_sq": None, "note": "insufficient_groups"}
    if len(valid) == 2:
        res = welch_t(valid[0], valid[1])
        if _scipy_stats is not None:
            u_st, u_pv = _scipy_stats.mannwhitneyu(valid[0], valid[1], alternative="two-sided")
            res["robust_method"] = "mann_whitney_u"
            res["robust_stat"] = round(float(u_st), 4)
            res["robust_p_value"] = float(u_pv)
        return res
    k = len(valid)
    all_v = [x for g in valid for x in g]
    n_tot = len(all_v)
    grand = sum(all_v) / n_tot
    ss_b = sum(len(g) * (sum(g) / len(g) - grand) ** 2 for g in valid)
    ss_w = sum((x - sum(g) / len(g)) ** 2 for g in valid for x in g)
    ms_b = ss_b / (k - 1)
    ms_w = ss_w / max(1, n_tot - k)
    f_val = ms_b / ms_w if ms_w > 1e-18 else 0.0
    pv = f_upper_p(f_val, float(k - 1), float(max(1, n_tot - k)))
    ss_tot = ss_b + ss_w
    eta_sq = ss_b / ss_tot if ss_tot > 1e-18 else 0.0
    omega_sq = max(0.0, (ss_b - (k - 1) * ms_w) / (ss_tot + ms_w)) if (ss_tot + ms_w) > 1e-18 else 0.0
    # Kruskal-Wallis
    rk = _ranks(all_v)
    pos = 0
    kw_sum = 0.0
    for g in valid:
        rg = rk[pos : pos + len(g)]
        pos += len(g)
        r_bar = sum(rg) / len(rg)
        kw_sum += len(g) * (r_bar - 0.5 * (n_tot + 1)) ** 2
    h_stat = (12.0 / (n_tot * (n_tot + 1))) * kw_sum if n_tot > 1 else 0.0
    h_p = chi2_upper_p(h_stat, float(k - 1))
    is_confound = (f_val == 0.0) or (ms_b <= 1e-18) or (ms_w <= 1e-18)
    if is_confound:
        return {
            "method": "skipped_design_confound",
            "stat": None,
            "df1": k - 1,
            "df2": max(1, n_tot - k),
            "p_value": None,
            "eta_sq": None,
            "omega_sq": None,
            "robust_method": "kruskal_wallis",
            "robust_stat": round(h_stat, 4),
            "robust_p_value": None,
            "design_induced_confound": True,
            "agreement_status": "design_induced_confound",
            "note": "design_induced_confound: excluded from inferential tests due to zero variance or constant factor",
        }
    res_anova: dict[str, Any] = {
        "method": "oneway_anova",
        "stat": round(f_val, 4),
        "df1": k - 1,
        "df2": max(1, n_tot - k),
        "df_between": k - 1,
        "df_within": max(1, n_tot - k),
        "df_pair": f"({k - 1}, {max(1, n_tot - k)})",
        "p_value": pv,
        "eta_sq": round(eta_sq, 4),
        "omega_sq": round(omega_sq, 4),
        "robust_method": "kruskal_wallis",
        "robust_stat": round(h_stat, 4),
        "robust_p_value": h_p,
        "design_induced_confound": False,
    }
    return res_anova


def ols_fit(xs: list[float], ys: list[float]) -> dict[str, Any]:
    n = min(len(xs), len(ys))
    if n < 3:
        return {"n": n, "slope": None, "intercept": None, "r": None, "r_squared": None, "p_value": None}
    mx = sum(xs[:n]) / n
    my = sum(ys[:n]) / n
    sxx = sum((x - mx) ** 2 for x in xs[:n])
    syy = sum((y - my) ** 2 for y in ys[:n])
    sxy = sum((xs[i] - mx) * (ys[i] - my) for i in range(n))
    if sxx <= 1e-18 or syy <= 1e-18:
        return {"n": n, "slope": 0.0, "intercept": round(my, 4), "r": 0.0, "r_squared": 0.0, "p_value": 1.0}
    slope = sxy / sxx
    intercept = my - slope * mx
    r = max(-1.0, min(1.0, sxy / math.sqrt(sxx * syy)))
    r2 = r * r
    t_val = r * math.sqrt((n - 2) / max(1e-12, 1.0 - r2))
    pv = t_two_sided_p(t_val, float(n - 2))
    # Spearman
    rx = _ranks(xs[:n])
    ry = _ranks(ys[:n])
    mrx, mry = sum(rx) / n, sum(ry) / n
    srx = sum((a - mrx) ** 2 for a in rx)
    sry = sum((b - mry) ** 2 for b in ry)
    rho = sum((rx[i] - mrx) * (ry[i] - mry) for i in range(n)) / math.sqrt(max(1e-18, srx * sry))
    return {
        "n": n,
        "slope": round(slope, 5),
        "intercept": round(intercept, 5),
        "r": round(r, 4),
        "r_squared": round(r2, 4),
        "p_value": pv,
        "spearman_rho": round(max(-1.0, min(1.0, rho)), 4),
    }


def bh_fdr(p_vals: list[float]) -> list[float]:
    m = len(p_vals)
    if m == 0:
        return []
    order = sorted(range(m), key=lambda i: p_vals[i])
    q_vals = [1.0] * m
    prev = 1.0
    for rank_rev, idx in enumerate(reversed(order), start=1):
        rank = m - rank_rev + 1
        qv = min(prev, p_vals[idx] * m / rank)
        prev = qv
        q_vals[idx] = max(0.0, min(1.0, qv))
    return q_vals


def holm_adjust(p_vals: list[float]) -> list[float]:
    m = len(p_vals)
    if m == 0:
        return []
    order = sorted(range(m), key=lambda i: p_vals[i])
    adj = [1.0] * m
    prev = 0.0
    for k, idx in enumerate(order):
        av = max(prev, p_vals[idx] * (m - k))
        prev = av
        adj[idx] = max(0.0, min(1.0, av))
    return adj


def format_p(p: float | None) -> str:
    if p is None:
        return "not_reported"
    pf = float(p)
    if pf <= 0.0:
        return "<1.00e-300"
    if pf < 1e-4:
        return f"{pf:.2e}"
    return f"{pf:.4f}"


def _format_adj_p(p: float) -> str:
    return format_p(p)


def check_p_reporting(text: str) -> dict[str, Any]:
    """Zero-FP p-value hygiene check: accepts exact p >= 0.05 and scientific notation."""
    bare_ns = BARE_NS_RE.findall(text)
    exact_hits = EXACT_P_RE.findall(text)
    return {
        "bare_ns_count": len(bare_ns),
        "exact_p_count": len(exact_hits),
        "ok": len(bare_ns) == 0,
    }


def _extract_pairs(rows: list[dict[str, Any]], col: str, group_col: str | None) -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    for r in rows:
        rv = r.get(col)
        nv = parse_number(rv)
        if nv is None or is_sentinel_value(rv, nv):
            continue
        g = str(r.get(group_col, "all")).strip() if group_col else "all"
        if is_missing_token(g):
            continue
        out.setdefault(g, []).append(nv)
    return out


def analyze_table(tbl: TableData) -> dict[str, Any]:
    """Compute multi-outcome SAMPL 5-tuple, strict outcome-keyed OLS, and consistent 3-way sensitivity."""
    outcomes = tbl.outcome_cols[:6]
    outliers_by_col = tbl.hygiene.get("outliers_by_col") or {}
    outcome_results: list[dict[str, Any]] = []
    p_collect: list[float] = []
    p_indices: list[int] = []

    for ycol in outcomes:
        # Full baseline uses tbl.clean_rows (ALL rows with per-cell sentinel masking, duplicates retained!)
        grouped_all = _extract_pairs(tbl.clean_rows, ycol, tbl.group_col)
        # Descriptive stats include all groups (including blank/control/singletons)
        grp_stats = {g: describe(vs) for g, vs in grouped_all.items()}
        all_vals = [v for vs in grouped_all.values() for v in vs]
        overall = describe(all_vals)
        pooled_norm = normality_test(all_vals)

        # Inferential stats strictly exclude blank/control tags AND singleton groups (n < 2)
        grouped_inf = {
            g: vs
            for g, vs in grouped_all.items()
            if len(vs) >= 2 and not CONTROL_TAG_RE.search(str(g))
        }
        # Per-group Shapiro-Wilk normality (instead of misleading pooled-group normality!)
        per_group_norm: dict[str, dict[str, Any]] = {}
        min_group_norm_p: float | None = None
        for gname, vs in grouped_inf.items():
            gn = normality_test(vs)
            per_group_norm[gname] = gn
            gp = gn.get("p_value")
            if isinstance(gp, (int, float)):
                if min_group_norm_p is None or float(gp) < min_group_norm_p:
                    min_group_norm_p = float(gp)
        norm: dict[str, Any] = {
            "method": "per_group_shapiro" if _scipy_stats is not None else "per_group_jarque_bera",
            "p_value": min_group_norm_p if min_group_norm_p is not None else pooled_norm.get("p_value"),
            "min_group_p": min_group_norm_p,
            "per_group": per_group_norm,
            "pooled_p_value": pooled_norm.get("p_value"),
        }
        excluded_groups = [g for g in grouped_all.keys() if g not in grouped_inf]
        grp_lists_inf = list(grouped_inf.values())

        lev = (
            levene_brown_forsythe(grp_lists_inf)
            if len(grp_lists_inf) >= 2
            else {"method": "skipped", "stat": None, "p_value": None, "note": "insufficient_eligible_groups"}
        )
        comp = (
            anova_and_kruskal(grp_lists_inf)
            if len(grp_lists_inf) >= 2
            else {"method": "skipped", "stat": None, "p_value": None, "note": "insufficient_eligible_groups"}
        )
        if excluded_groups:
            comp["excluded_groups_from_inference"] = excluded_groups
        # Explicit parametric vs non-parametric agreement classification
        p_main = comp.get("p_value")
        p_rob = comp.get("robust_p_value")
        if comp.get("design_induced_confound"):
            comp["agreement_status"] = "design_induced_confound"
        elif isinstance(p_main, (int, float)) and isinstance(p_rob, (int, float)):
            sig_main = float(p_main) < 0.05
            sig_rob = float(p_rob) < 0.05
            if sig_main == sig_rob:
                comp["agreement_status"] = "concordant"
            else:
                comp["agreement_status"] = (
                    f"divergent ({comp.get('robust_method')} p={format_p(float(p_rob))} "
                    f"vs {comp.get('method')} p={format_p(float(p_main))})"
                )
        pairwise = _pairwise_hedges(grouped_inf) if len(grouped_inf) >= 2 else []

        # Strictly key OLS regression to (x_col -> ycol) using explicit predictor tbl.x_col != ycol
        reg = None
        if tbl.x_col and tbl.x_col != ycol:
            xs: list[float] = []
            ys: list[float] = []
            for r in tbl.clean_rows:
                xv = parse_number(r.get(tbl.x_col))
                yv = parse_number(r.get(ycol))
                if xv is None or yv is None:
                    continue
                if is_sentinel_value(r.get(tbl.x_col), xv) or is_sentinel_value(r.get(ycol), yv):
                    continue
                xs.append(xv)
                ys.append(yv)
            if len(xs) >= 3:
                reg = {"x_col": tbl.x_col, "y_col": ycol, **ols_fit(xs, ys)}

        # Consistent 3-way sensitivity on pairwise-masked rows:
        #   full (all rows incl. duplicates) vs dedup (exact duplicates removed) vs no_outlier (outliers of ycol removed)
        dedup_vals = [v for vs in _extract_pairs(tbl.dedup_rows, ycol, tbl.group_col).values() for v in vs]
        col_out_rows = {int(o["row"]) for o in (outliers_by_col.get(ycol) or []) if "row" in o}
        no_out_rows = [r for i, r in enumerate(tbl.clean_rows, start=1) if i not in col_out_rows]
        no_out_vals = [v for vs in _extract_pairs(no_out_rows, ycol, tbl.group_col).values() for v in vs]
        full_n = int(overall.get("n") or 0)
        dedup_n = min(full_n, len(dedup_vals))
        no_out_n = min(full_n, len(no_out_vals))
        sens = {
            "full_n": full_n,
            "full_mean": overall.get("mean"),
            "dedup_n": dedup_n,
            "dedup_mean": describe(dedup_vals).get("mean"),
            "no_outlier_n": no_out_n,
            "no_outlier_mean": describe(no_out_vals).get("mean"),
            # Backwards-compat aliases strictly consistent with full_n
            "clean_n": full_n,
            "clean_mean": overall.get("mean"),
            "raw_with_dups_mean": overall.get("mean"),
        }

        rec: dict[str, Any] = {
            "outcome": ycol,
            "overall": overall,
            "normality": norm,
            "levene": lev,
            "group_stats": grp_stats,
            "group_test": comp,
            "pairwise_hedges_g": pairwise,
            "regression": reg,
            "sensitivity": sens,
        }
        outcome_results.append(rec)
        pv = comp.get("p_value")
        if isinstance(pv, (int, float)):
            p_collect.append(float(pv))
            p_indices.append(len(outcome_results) - 1)

    if p_collect:
        qs = bh_fdr(p_collect)
        hs = holm_adjust(p_collect)
        for pos, idx in enumerate(p_indices):
            outcome_results[idx]["group_test"]["bh_fdr_q"] = _format_adj_p(qs[pos])
            outcome_results[idx]["group_test"]["holm_p"] = _format_adj_p(hs[pos])

    # Pairwise outcome-to-outcome correlation sensitivity (e.g., cond_mS_cm ~ visc_mPa_s)
    outcome_correlations: list[dict[str, Any]] = []
    for i in range(len(outcomes)):
        for j in range(i + 1, len(outcomes)):
            ca, cb = outcomes[i], outcomes[j]
            xa: list[float] = []
            xb: list[float] = []
            for r in tbl.clean_rows:
                va = parse_number(r.get(ca))
                vb = parse_number(r.get(cb))
                if va is None or vb is None:
                    continue
                if is_sentinel_value(r.get(ca), va) or is_sentinel_value(r.get(cb), vb):
                    continue
                xa.append(va)
                xb.append(vb)
            if len(xa) >= 3:
                fit = ols_fit(xa, xb)
                outcome_correlations.append(
                    {
                        "col_a": ca,
                        "col_b": cb,
                        "n": fit.get("n"),
                        "pearson_r": fit.get("r"),
                        "spearman_rho": fit.get("spearman_rho"),
                        "r_squared": fit.get("r_squared"),
                        "p_value": format_p(fit.get("p_value")),
                    }
                )

    return {
        "table_id": tbl.table_id,
        "source_file": tbl.source_file,
        "source_kind": tbl.source_kind,
        "variant_tag": tbl.variant_tag,
        "row_count_raw": tbl.row_count_raw,
        "row_count_clean": len(tbl.clean_rows),
        "group_col": tbl.group_col,
        "x_col": tbl.x_col,
        "outcome_cols": outcomes,
        "hygiene": tbl.hygiene,
        "outcomes": outcome_results,
        "outcome_correlations": outcome_correlations,
    }
