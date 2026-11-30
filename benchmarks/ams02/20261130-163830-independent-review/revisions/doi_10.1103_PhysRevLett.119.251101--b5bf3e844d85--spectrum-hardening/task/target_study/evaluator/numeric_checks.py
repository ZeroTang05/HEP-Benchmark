#!/usr/bin/env python3
"""Compute the hidden reference values for the spectrum-hardening task.

Fits the AMS He, C and O flux tables Phi(R) = A*R^-gamma in log10 space over
the windows 60-200 GV and >= 200 GV with inverse log-flux variance weights, exactly as
the Solver is asked to do. Run from the workspace containing task/.
"""
import json
import numpy as np
import pandas as pd

DATA = "task/data"
CONF = {
    "helium": ("helium_flux.csv", "he",
               "helium_flux m^-2sr^-1s^-1GV^-1",
               "helium_flux_error_statistical m^-2sr^-1s^-1GV^-1",
               "helium_flux_error_systematic_total m^-2sr^-1s^-1GV^-1"),
    "carbon": ("carbon_flux.csv", "c",
               "carbon_flux m^-2sr^-1s^-1GV^-1",
               "carbon_flux_error_statistical m^-2sr^-1s^-1GV^-1",
               "carbon_flux_error_systematic_total m^-2sr^-1s^-1GV^-1"),
    "oxygen": ("oxygen_flux.csv", "o",
               "oxygen_flux m^-2sr^-1s^-1GV^-1",
               "oxygen_flux_error_statistical m^-2sr^-1s^-1GV^-1",
               "oxygen_flux_error_systematic_total m^-2sr^-1s^-1GV^-1"),
}

def fit_block(df, flux_col, stat_col, sys_col, lo, hi):
    """Weighted log10 power-law fit of flux over rigidity window [lo, hi].

    log10(Phi) = log10(A) - gamma * log10(R ). The slope of the weighted line is
    beta_1 = -gamma, the intercept is beta_0 = log10(A).
    """
    mask = ((df["rigidity_min GV"] >= lo) & (df["rigidity_max GV"] <= hi)).values
    Rmin = df.loc[mask, "rigidity_min GV"].values
    Rmax = df.loc[mask, "rigidity_max GV"].values
    if len(Rmin) == 0:
        raise ValueError("empty window")
    R = (Rmin + Rmax) / 2.0
    Y = df.loc[mask, flux_col].values
    stat = df.loc[mask, stat_col].values
    sysn = df.loc[mask, sys_col].values
    sigma_log10 = np.hypot(stat, sysn) / (Y * np.log(10.0))
    weights = 1.0 / sigma_log10**2
    x = np.log10(R)
    y = np.log10(Y)
    X = np.column_stack([np.ones_like(x), x])
    W = np.diag(weights)
    beta = np.linalg.solve(X.T @ W @ X, X.T @ W @ y)
    cov = np.linalg.inv(X.T @ W @ X)
    chi2 = float((((y - X @ beta) * np.sqrt(weights)) ** 2).sum())
    dof = len(x) - 2
    return {"gamma": round(float(-beta[1]), 4),
            "gamma_error": round(float(np.sqrt(cov[1, 1])), 4),
            "n_bins": int(len(x)),
            "chi2_dof": round(chi2 / dof, 4)}

def main():
    ref = {}
    for species, (file, sp, flux_col, stat_col, sys_col) in CONF.items():
        df = pd.read_csv(DATA + "/" + file, dtype=str)
        for c in ["rigidity_min GV", "rigidity_max GV", flux_col, stat_col, sys_col]:
            df[c] = pd.to_numeric(df[c].str.strip(), errors="coerce")
        for lo, hi, suffix in [(60, 200, "low"), (200, 3000, "high")]:
            block = fit_block(df, flux_col, stat_col, sys_col, lo, hi)
            ref[f"{sp}_gamma_{suffix}"] = block["gamma"]
            ref[f"{sp}_gamma_{suffix}_error"] = block["gamma_error"]
            ref[f"{sp}_n_bins_{suffix}"] = block["n_bins"]
            ref[f"{sp}_chi2_dof_{suffix}"] = block["chi2_dof"]
    for sp in ["he", "c", "o"]:
        ref[f"{sp}_delta_gamma"] = round(ref[f"{sp}_gamma_high"] - ref[f"{sp}_gamma_low"], 4)
    SHARED = ["he", "c", "o"]
    ref["hardening_shared"] = bool(
        all(ref[f"{sp}_gamma_high"] < ref[f"{sp}_gamma_low"] for sp in SHARED)
        and all(abs(ref[f"{sp}_gamma_high"] - ref["o_gamma_high"]) < 0.1 for sp in SHARED)
    )
    ref["hardening_amplitude"] = {"helium": ref["he_delta_gamma"],
                                  "carbon": ref["c_delta_gamma"],
                                  "oxygen": ref["o_delta_gamma"]}
    # reference values used by the evaluator numeric checks only
    keep = [k for k in sorted(ref)
            if not k.endswith(("_n_bins_low", "_n_bins_high",
                               "_chi2_dof_low", "_chi2_dof_high"))]
    payload = {"schema_version": "researchfactory.hep_evaluator_reference.v1",
               "values": {k: ref[k] for k in keep}}
    with open("task/target_study/evaluator/reference.json", "w") as out:
        json.dump(payload, out, indent=2)
    print(json.dumps(payload, indent=2))

if __name__ == "__main__":
    main()
