#!/usr/bin/env python3
"""Reproduce the decisive numerical references from the staged AMS-02 flux table.

The values are computed over the public CSV (task/data/flux_table.csv) with
scientific Python so that the numeric checks in evaluator/schema.json are
grounded in executable analysis rather than transcription.

Method (weighted power-law fit in log space):

    log(flux) = a + gamma * log(E)

over the interval [E_start, E_end] with E_end fixed at 500 GeV for positrons
and 700 GeV for electrons. The flux of each bin is weighted by
1/(sigma_stat/flux)^2 with sigma_stat the bin's statistical uncertainty and E
the representative bin energy E_tilde. The power-law hypothesis is acceptable
when the chi-squared of the fit is at or below the 90th
percentile of the chi-squared distribution with (n - 2) degrees of freedom.
E_start is taken from the published bin edges E_low and increased bin by bin
until the first passing interval; the threshold is that E_low.
"""
import csv
import json
import math
from pathlib import Path

from scipy import stats

DATA_PATH = Path(__file__).resolve().parents[2] / "data" / "flux_table.csv"


def read_flux(path):
    with open(path, newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        reader.fieldnames = [header.strip() for header in reader.fieldnames]
        rows = []
        for row in reader:
            for key, value in row.items():
                key = key.strip()
                row[key] = float(value) if value != "" else ""
            rows.append(row)
    return rows


def weighted_log_fit(start, end, flux_col, stat_col):
    """Weighted least squares of log(flux) = a + gamma*log(E) over bins [start, end].

    Returns (gamma, sigma, alpha, chi2, dof, npoints) or None.
    """
    pts = []  # (logE, logflux, weight)
    for row in rows[start : end + 1]:
        if row[flux_col] == "":
            continue
        val = row[flux_col]
        sd = row[stat_col] if row[stat_col] != "" else 0.0
        if sd <= 0:
            continue
        weight = 1.0 / (sd / val) ** 2
        pts.append((math.log(row["E_tilde"]), math.log(val), weight))
    if len(pts) < 3:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    ws = [p[2] for p in pts]
    s = sum(ws)
    s_x = sum(w * x for w, x in zip(ws, xs))
    s_y = sum(w * y for w, y in zip(ws, ys))
    s_xx = sum(w * x * x for w, x in zip(ws, xs))
    s_xy = sum(w * x * y for w, x, y in zip(ws, xs, ys))
    denom = s * s_xx - s_x * s_x
    if abs(denom) < 1e-12:
        return None
    gamma = (s * s_xy - s_x * s_y) / denom
    alpha = (s_y - gamma * s_x) / s
    chi2 = 0.0
    for x, y, w in pts:
        chi2 += w * (y - alpha - gamma * x) ** 2
    sigma = math.sqrt(s / denom)  # error propagation of the flux measurement errors
    return (gamma, sigma, alpha, chi2, len(pts) - 2)


def single_powerlaw_lower_limit(flux_col, stat_col, end_bin):
    """Energy where the single power law over [E_start, E_end] becomes acceptable.

    The reduced chi-squared of the weighted fit is compared with the 90th
    percentile of the chi-squared distribution (chi2.ppf(0.90, dof) / dof).
    The candidate E_start values are the published bin edges E_low.
    """
    for i in range(0, end_bin):
        fit = weighted_log_fit(i, end_bin, flux_col, stat_col)
        if fit is None:
            continue
        gamma, sigma, alpha, chi2, dof = fit
        if dof < 2:
            continue
        chi2_dof = chi2 / dof
        crit = stats.chi2.ppf(0.90, dof) / dof
        if chi2_dof < crit:
            return float(rows[i]["E_low"]), chi2_dof, crit
    return None


rows = read_flux(DATA_PATH)

# Positrons are measured up to 500 GeV, electrons up to 700 GeV.
positron_end_bin = next(i for i, r in enumerate(rows) if r["E_high"] >= 500)
electron_end_bin = next(i for i, r in enumerate(rows) if r["E_high"] >= 700)

# Power-law lower limits (computed from the data with the weighted fit).
positron_limit, positron_chi2, positron_crit = single_powerlaw_lower_limit(
    "flux_e_plus", "stat_e_plus", positron_end_bin
)
electron_limit, electron_chi2, electron_crit = single_powerlaw_lower_limit(
    "flux_e_minus", "stat_e_minus", electron_end_bin
)

results = {
    "positron_threshold": positron_limit,
    "electron_threshold": electron_limit,
    "positron_bins": positron_end_bin - 1,
    "electron_bins": electron_end_bin - 1,
    "positron_chi2_dof": positron_chi2,
    "positron_crit_dof": positron_crit,
    "electron_chi2_dof": electron_chi2,
    "electron_crit_dof": electron_crit,
    "rows": len(rows),
}

print(json.dumps(results, indent=2, sort_keys=True))
