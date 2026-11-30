#!/usr/bin/env python
"""Reference computation for the AMS-02 electron spectral hardening task.

Reads the public measurement table `task/data/table-2.csv`, filters the bins to
the fit range [20.04, 1400] GeV, and fits the two-region power law

    Phi_e-(E) = C (E/20.04 GeV)^gamma                 for E <= E0,
    Phi_e-(E) = C (E/20.04 GeV)^gamma (E/E0)^Delta_gamma   for E > E0,

by chi-squared minimisation. The single-power-law limit uses the same model
with Delta_gamma fixed to 0.

The per-bin total error combines the released statistical and total systematic
flux errors in quadrature. The released total systematic error contains a fully
correlated 1% component from the energy scale and acceptance; this 1% of the
flux is subtracted in quadrature from the total systematic error before the
combination, following the report's stated procedure for all electron fits.

Run this script from the task root. It prints the fitted values and writes
`target_study/evaluator/reference.json` so that the hidden reference matches
the executable analysis that the Solver must reproduce.
"""
import json
import os

import numpy as np
import pandas as pd
from scipy.optimize import minimize

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))   # .../task/target_study/evaluator
TASK_DIR = os.path.dirname(os.path.dirname(SCRIPT_DIR))  # .../task
DATA_DIR = os.path.join(TASK_DIR, "data")                # .../task/data

FIT_LO = 20.04      # lower edge of the fit range in GeV, solar modulation negligible
FIT_HI = 1400.0     # upper edge of the fit range in GeV
NORM = 20.04        # normalisation energy in the model

CSV_COLUMNS = [
    "energy_min GeV",
    "energy_max GeV",
    "energy_mean GeV",
    "electron_flux m^-2sr^-1s^-1GeV^-1",
    "electron_flux_error_statistical m^-2sr^-1s^-1GeV^-1",
    "electron_flux_error_systematic_total m^-2sr^-1s^-1GeV^-1",
]


def load(path):
    df = pd.read_csv(path, skipinitialspace=True)
    df.columns = [c.strip() for c in df.columns]
    return df


def model(E, C, gamma, E0, dg):
    """Two-region power law, Eq. (6) of the report."""
    out = C * (E / NORM) ** gamma
    above = E > E0
    out[above] *= (E[above] / E0) ** dg
    return out


def fit_two_region(E, flux, err):
    def chi2(params):
        C, gamma, E0, dg = params
        pred = model(E, C, gamma, E0, dg)
        return float(np.sum(((flux - pred) / err) ** 2))

    start = [2.3e-2, -3.28, 42.1, 0.10]
    res = minimize(chi2, start, method="Nelder-Mead",
                   options={"xatol": 1e-10, "fatol": 1e-10, "maxiter": 200000})
    C, gamma, E0, dg = res.x
    chi2_val = chi2(res.x)
    dof = len(E) - 4
    return {"C": C, "gamma": gamma, "E0": E0, "delta_gamma": dg,
            "chi2": chi2_val, "dof": dof}


def fit_single_power_law(E, flux, err):
    def chi2(params):
        C, gamma = params
        pred = C * (E / NORM) ** gamma
        return float(np.sum(((flux - pred) / err) ** 2))

    start = [2.3e-2, -3.28]
    res = minimize(chi2, start, method="Nelder-Mead",
                   options={"xatol": 1e-10, "fatol": 1e-10, "maxiter": 200000})
    C, gamma = res.x
    chi2_val = chi2(res.x)
    dof = len(E) - 2
    return {"C": C, "gamma": gamma, "chi2": chi2_val, "dof": dof}


def main():
    raw = load(os.path.join(DATA_DIR, "table-2.csv"))
    fit = raw[raw["energy_mean GeV"] >= FIT_LO]

    E = fit["energy_mean GeV"].values
    flux = fit["electron_flux m^-2sr^-1s^-1GeV^-1"].values
    stat = fit["electron_flux_error_statistical m^-2sr^-1s^-1GeV^-1"].values
    sys_tot = fit["electron_flux_error_systematic_total m^-2sr^-1s^-1GeV^-1"].values

    # Correlated 1% component is subtracted in quadrature from the total
    # systematic error before combining with the statistical error.
    sys_eff = np.sqrt(np.maximum(sys_tot ** 2 - (0.01 * flux) ** 2, 0.0))
    err = np.sqrt(stat ** 2 + sys_eff ** 2)

    r2 = fit_two_region(E, flux, err)
    r1 = fit_single_power_law(E, flux, err)

    values = {
        "e0": float(r2["E0"]),
        "dgamma": float(r2["delta_gamma"]),
        "delta_chi2": float(r1["chi2"] - r2["chi2"]),
    }

    print(json.dumps(values, indent=2))
    print("two-region chi2 = %.2f / %d dof" % (r2["chi2"], r2["dof"]))
    print("single power law chi2 = %.2f / %d dof" % (r1["chi2"], r1["dof"]))
    print("delta chi2 = %.3f" % values["delta_chi2"])

    out = {"schema_version": "researchfactory.hep_evaluator_reference.v1", "values": values}
    with open(os.path.join(SCRIPT_DIR, "reference.json"), "w") as f:
        json.dump(out, f, indent=2)


if __name__ == "__main__":
    main()
