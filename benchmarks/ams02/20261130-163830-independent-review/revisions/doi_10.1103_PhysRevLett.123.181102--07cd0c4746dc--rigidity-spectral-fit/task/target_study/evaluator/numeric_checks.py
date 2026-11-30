#!/usr/bin/env python3
"""Compute the reference values for the evaluator numeric checks.

Reads the official public measurement table Table XXII (task/data/table-smxxii.csv)
arranged under task/data/, fits the single power law C (R / 4 GV)^Delta to the
3He/4He flux ratio above 4 GV, and reports the fit parameters, its
chi-squared and its degrees of freedom.
"""
import os

import numpy as np
import pandas as pd

# evaluator/ -> target_study/ -> task/ -> workspace root
WORK_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DATA_DIR = os.path.join(WORK_DIR, "data")


def fit_power_law(r, c, sigma):
    """Fit log(c) = a + b * log(r/r0) with weights 1/sigma_log^2.

    Returns (slope, constant, chi-squared, degrees_of_freedom, slope_error).
    """
    r0 = 4.0
    x = np.log(r / r0)
    X = np.vstack([np.ones_like(x), x]).T
    sigma_log = sigma / c
    W = np.diag(1.0 / sigma_log**2)
    A = X.T @ W @ X
    b = X.T @ W @ np.log(c)
    params = np.linalg.solve(A, b)
    cov = np.linalg.inv(A)
    pred = params[0] + params[1] * x
    chi2 = float(np.sum(((np.log(c) - pred) ** 2) / sigma_log**2))
    return (
        float(params[1]),
        float(np.exp(params[0])),
        chi2,
        int(len(x) - 2),
        float(np.sqrt(cov[1, 1])),
    )


def main():
    # ---- Table XXII: time-averaged ratio in rigidity bins ----
    df = pd.read_csv(os.path.join(DATA_DIR, "table-smxxii.csv"))
    df.columns = [c.strip() for c in df.columns]
    rmin = pd.to_numeric(df["rigidity_min GV"]).values
    ratio = pd.to_numeric(df["helium3_to_helium4_ratio"]).values
    rstat = pd.to_numeric(df["helium3_to_helium4_ratio_error_statistical"]).values
    rsys = pd.to_numeric(df["helium3_to_helium4_ratio_error_systematic_total"]).values
    sigma = np.sqrt(rstat**2 + rsys**2)

    # Above 4 GV: the 15 bins with rmin 4.02 .. 14.10 GV
    m_above = (rmin >= 4.02) & (rmin <= 15.30) & np.isfinite(ratio)
    delta, c, chi2, dof, dc = fit_power_law(
        rmin[m_above], ratio[m_above], sigma[m_above]
    )
    reduced = chi2 / dof

    values = {
        "fit_delta_above_4gv": round(delta, 4),
        "fit_constant_above_4gv": round(c, 4),
        "fit_degrees_of_fredom_above_4gv": dof,
        "fit_reduced_chi_squared_above_4gv": round(reduced, 4),
    }
    for key, value in values.items():
        print(f"{key} = {value}")


if __name__ == "__main__":
    main()
