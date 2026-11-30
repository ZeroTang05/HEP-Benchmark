#!/usr/bin/env python3
"""Compute the reference values for the evaluator numeric checks.

Reads the official public measurement table (Table XXII) arranged under
task/data/, fits the single power law C (R / 4 GV)^delta to the 3He/4He
flux ratio below 4 GV, and computes the slope difference with the
above-4-GV fit from the same table.
"""
import os

import numpy as np
import pandas as pd

# evaluator/ -> target_study/ -> task/ -> workspace root
WORK_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DATA_DIR = os.path.join(WORK_DIR, "data")


def fit_power_law(r, c, sigma):
    """Fit log(c) = a + b * log(r/r0) with weights 1/sigma_log^2.

    Returns (slope, constant, chi2, degrees_of_freedom, slope_error).

    The rigidity array ``r`` is the lower edge of each rigidity bin, so a
    single power law C (R / 4 GV)^p is written log(ratio) = log(C) + p *
    log(R / 4 GV) with R = rmin. The fitted C is the ratio at R = 4 GV.
    """
    x = np.log(r / 4.0)
    X = np.vstack([np.ones_like(x), x]).T
    sigma_log = sigma / c
    W = np.diag(1.0 / sigma_log**2)
    A = X.T @ W @ X
    b = X.T @ W @ np.log(c)
    params = np.linalg.solve(A, b)
    cov = np.linalg.inv(A)
    pred = params[0] + params[1] * x
    chi2 = np.sum(((np.log(c) - pred) ** 2) / sigma_log**2)
    return params[1], float(np.exp(params[0])), float(chi2), int(len(x) - 2), float(np.sqrt(cov[1, 1]))


def main():
    # ---- Table XXII: time-averaged ratio in rigidity bins ----
    df = pd.read_csv(os.path.join(DATA_DIR, "table-smxxii.csv"))
    df.columns = [c.strip() for c in df.columns]
    rmin = pd.to_numeric(df["rigidity_min GV"]).values
    ratio = pd.to_numeric(df["helium3_to_helium4_ratio"]).values
    rstat = pd.to_numeric(df["helium3_to_helium4_ratio_error_statistical"]).values
    rsys = pd.to_numeric(df["helium3_to_helium4_ratio_error_systematic_total"]).values
    sigma = np.sqrt(rstat**2 + rsys**2)

    # Below 4 GV: the 6 bins with rmin 2.15 .. 3.64 GV
    m_below = (rmin >= 2.15) & (rmin < 4.02) & np.isfinite(ratio)
    delta_below, c_below, chi2_below, dof_below, err_below = fit_power_law(
        rmin[m_below], ratio[m_below], sigma[m_below]
    )

    # Above 4 GV: the 15 bins with rmin 4.02 .. 15.30 GV
    m_above = (rmin >= 4.02) & (rmin <= 15.30) & np.isfinite(ratio)
    delta_above, c_above, chi2_above, dof_above, err_above = fit_power_law(
        rmin[m_above], ratio[m_above], sigma[m_above]
    )

    values = {
        "fit_delta_below_4gv": round(float(delta_below), 4),
        "fit_constant_below_4gv": round(float(c_below), 4),
        "fit_chi2_below_4gv": round(float(chi2_below), 2),
        "fit_dof_below_4gv": dof_below,
        "fit_delta_above_4gv": round(float(delta_above), 4),
        "fit_comparison_slope": round(float(delta_above - delta_below), 4),
    }
    for k, v in values.items():
        print(f"{k} = {v}")


if __name__ == "__main__":
    main()
