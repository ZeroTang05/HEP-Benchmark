#!/usr/bin/env python3
"""Hidden reference analysis for the exponential-cutoff positron fraction task.

Computes the reference values for the cutoff scale and the fit quality from the
public positron fraction table using the least-squares method declared in the
task: the minimal model f(E) is evaluated at the bin centres, the total error
of each bin is sqrt(stat^2 + syst^2), the fit range is 1 to 500 GeV, and the
free parameters are p1 = C_e+/C_e-, p2 = C_s/C_e-, p3 = gamma_e-, p6 = E_s in
GeV with p4 = gamma_e+ - gamma_e- = +0.56 and p5 = gamma_s - gamma_e- = -0.72
fixed.
"""

import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import least_squares

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
CSV = DATA_DIR / "positron_fraction.csv"

# Fixed parameter definitions from the task description.
P4 = 0.56  # gamma_e+ - gamma_e-
P5 = -0.72  # gamma_s - gamma_e-


def read_fractions():
    df = pd.read_csv(CSV, skipinitialspace=True)
    data = df[df.Energy_low_GeV >= 1.0].copy().reset_index(drop=True)
    e_low = data.Energy_low_GeV.values
    e_high = data.Energy_high_GeV.values
    e_center = 0.5 * (e_low + e_high)
    fraction = data.Fraction.values
    sigma_stat = data.sigma_stat.values
    sigma_syst = data.sigma_syst.values
    sigma_total = np.sqrt(sigma_stat ** 2 + sigma_syst ** 2)
    return e_center, fraction, sigma_total, len(data)


def model(energy, diffuse_norm, source_norm, inverse_cutoff):
    """约去无法从通量比识别的共同幂律因子。"""
    diffuse = diffuse_norm * energy ** (-P4)
    source = source_norm * energy ** (-P5) * np.exp(-energy * inverse_cutoff)
    return (diffuse + source) / (1.0 + diffuse + 2.0 * source)


E, F, S, N = read_fractions()
cutoff = least_squares(
    lambda params: (model(E, *params) - F) / S,
    x0=[0.09, 0.0061, 1.0 / 550.0],
    bounds=([0.001, 1e-6, 0.0], [0.5, 0.1, 1.0]),
)
no_cutoff = least_squares(
    lambda params: (model(E, *params, 0.0) - F) / S,
    x0=[0.09, 0.0061],
    bounds=([0.001, 1e-6], [0.5, 0.1]),
)
if not cutoff.success or not no_cutoff.success:
    raise RuntimeError(f"fit did not converge: {cutoff.message}; {no_cutoff.message}")

chi2 = float(np.sum(cutoff.fun ** 2))
chi2_no_cutoff = float(np.sum(no_cutoff.fun ** 2))
print(f"cutoff chi2={chi2:.6f} ({N-3} dof)")
print(f"no-cutoff chi2={chi2_no_cutoff:.6f} ({N-2} dof)")
values = {
    "ES_inv_TeVinv": round(float(cutoff.x[2]) * 1000, 4),
    "chi2_dof": round(chi2 / (N - 3), 4),
}

# --- optional: verify a Solver's analysis.json against the reference ---
if len(sys.argv) > 1 and sys.argv[1] == "check":
    solver_path = Path(sys.argv[2])
    try:
        actual = json.loads(solver_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": f"cannot read {solver_path.name}: {exc}"}))
        sys.exit(1)
    results = []
    for name, expected in values.items():
        if name not in actual:
            results.append({"check": name, "status": "fail",
                            "message": f"missing key {name!r} in {solver_path.name}"})
            continue
        got = actual[name]
        try:
            got = float(got)
        except (TypeError, ValueError):
            results.append({"check": name, "status": "fail",
                            "message": f"non-numeric {name!r} in {solver_path.name}"})
            continue
        tolerance = 0.20 if name == "ES_inv_TeVinv" else 0.15
        ok = abs(got - expected) <= tolerance
        results.append({"check": name, "status": "pass" if ok else "fail",
                        "message": f"got={got}, expected={expected}, tolerance={tolerance}"})
    print(json.dumps(results))

print(json.dumps(values))
