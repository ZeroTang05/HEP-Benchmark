#!/usr/bin/env python3
"""Hidden reference script: recompute the audit values from the public input tables.

Computes the five numeric values that appear in `reference.json`, using only
the eight published AMS-02 auxiliary tables shipped under task/data/.

The two-branch power law (Eq. (4) of the paper) is fitted to the Ne/O, Mg/O
and Si/O ratios over the 41 bins whose lower rigidity is above 20 GV, with the
break fixed at 86.5 GV. The `total` fits use sigma_i = total error, defined as
the sum in quadrature of the statistical and systematic error columns, matching
the convention the paper states for its figure points; the `stat` fits use the
statistical error column only.
"""
import csv
import math
from pathlib import Path
import numpy as np
from scipy.optimize import curve_fit

DATA = Path(__file__).resolve().parents[2] / "data"

R0 = 86.5

def load(fn):
    with (DATA / fn).open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))

def ikey(rows, substr):
    return next(j for j, c in enumerate(rows[0].keys()) if substr in c)
def ival(r, i):
    return float(r[list(r.keys())[i]])

def model(R, C, Delta, delta):
    return np.where(R <= R0, C * (R / R0) ** Delta, C * (R / R0) ** delta)

def fit_weighted_mean(fn, value_col, sigdef):
    rows = load(fn)
    low = np.array([ival(r, ikey(rows, "rigidity_min")) for r in rows])
    high = np.array([ival(r, ikey(rows, "rigidity_max")) for r in rows])
    y = np.array([ival(r, ikey(rows, value_col)) for r in rows])
    stat = np.array([ival(r, ikey(rows, value_col + "_error_statistical")) for r in rows])
    syst = np.array([ival(r, ikey(rows, value_col + "_error_systematic_total")) for r in rows])
    mask = low > 20.0  # 41 bins with rigidity above 20 GV
    R, y, stat, syst = low[mask], y[mask], stat[mask], syst[mask]
    if sigdef == "tot":
        sig = np.sqrt(stat**2 + syst**2)  # total error: quadrature of stat + systematic
    else:
        sig = stat
    # deterministic initial guess from a coarse grid search
    best = None
    for C0 in [0.02, 0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.2, 1.5, 2.0]:
        for D0 in [-0.5, -0.3, -0.2, -0.1, -0.05, 0.0, 0.05, 0.1, 0.2, 0.3, 0.5]:
            for d0 in [-0.5, -0.3, -0.2, -0.1, -0.05, 0.0, 0.05, 0.1, 0.2, 0.3, 0.5]:
                ch = float(np.sum(((y - model(R, C0, D0, d0)) / sig) ** 2))
                if best is None or ch < best[0]:
                    best = (ch, [C0, D0, d0])
    popt, pcov = curve_fit(model, R, y, sigma=sig, p0=best[1], absolute_sigma=True)
    return popt[2], float(np.sqrt(pcov[2, 2]))

print("=== Reference values recomputed from task/data/ ===")
# 1. quadrature closure
maxdev = 0.0
for fn in ["001-table-si.csv", "002-table-sii.csv", "003-table-siii.csv",
           "004-table-siv.csv", "005-table-sv.csv", "006-table-svi.csv",
           "007-table-svii.csv", "008-table-sviii.csv"]:
    rows = load(fn)
    i_acc = ikey(rows, "error_acceptance")
    i_unf = ikey(rows, "error_unfolding")
    i_scale = ikey(rows, "error_rigidity_scale")
    i_tot = ikey(rows, "error_systematic_total")
    for r in rows:
        a = ival(r, i_acc); u = ival(r, i_unf); s = ival(r, i_scale); t = ival(r, i_tot)
        if t <= 0:
            raise ValueError(f"nonpositive systematic error in {fn}")
        maxdev = max(maxdev, abs(math.sqrt(a*a + u*u + s*s) - t) / t)
print(f"  sys_quad_max = {maxdev:.6g}")

# 2. flux ratio reconstruction
ne = load("001-table-si.csv"); mg = load("002-table-sii.csv"); rat = load("004-table-siv.csv")
maxdev = 0.0
for i in range(66):
    re = ival(ne[i], ikey(ne, "neon_flux ")) / ival(mg[i], ikey(mg, "magnesium_flux "))
    maxdev = max(maxdev, abs(re - ival(rat[i], ikey(rat, "neon_to_magnesium_ratio"))))
print(f"  flux_ratio_max_diff = {maxdev:.6g}")

# 3. slope fits
ratio_tables = [
    ("Ne/O", "006-table-svi.csv", "neon_to_oxygen_ratio"),
    ("Mg/O", "007-table-svii.csv", "magnesium_to_oxygen_ratio"),
    ("Si/O", "008-table-sviii.csv", "silicon_to_oxygen_ratio"),
]
deltas = {}
for name, fn, col in ratio_tables:
    dt, sdt = fit_weighted_mean(fn, col, "tot")
    ds, sds = fit_weighted_mean(fn, col, "stat")
    deltas[name] = (dt, sdt, ds, sds)
    print(f"  {name}: delta_total={dt:+.6f} delta_stat_only={ds:+.6f}")

# inverse-variance weighted means
vals = {n: deltas[n][0] for n in deltas}
sigs = {n: deltas[n][1] for n in deltas}
w = {n: 1.0 / s**2 for n, s in sigs.items()}
delta_tot = sum(w[n] * vals[n] for n in w) / sum(w[n] for n in w)
vals = {n: deltas[n][2] for n in deltas}
sigs = {n: deltas[n][3] for n in deltas}
w = {n: 1.0 / s**2 for n, s in sigs.items()}
delta_st = sum(w[n] * vals[n] for n in w) / sum(w[n] for n in w)
delta_change = delta_st - delta_tot
print(f"  delta_mean_total (tot) = {delta_tot:+.6f}")
print(f"  delta_mean_stat_only (stat) = {delta_st:+.6f}")
print(f"  delta_mean_change = {delta_change:+.6f}")
