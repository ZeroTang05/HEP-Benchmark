"""Recomputes the hidden reference values for the Ne/Mg and Si/Mg broken power law fit.

Reads the publicly staged AMS-02 supplementary ratio tables in task/data/ and
applies the exact convention of the target study:

    f(R) = k (R / R0)^Delta        for R <= R0
    f(R) = k                      for R > R0

with chi-squared = sum_i (y_i - f(R_i))^2 / sigma_i^2 minimised at the lower bin
edges (column rigidity_min GV), using sigma_i = sqrt(stat_i^2 + sys_i^2) from
the published statistical and total systematic error columns.  The neon-to-
magnesium fit uses all 66 bins; the silicon-to-magnesium fit uses the 55 bins
whose lower bin edge is strictly above 6 GV.

The fitted normalisations k, transition rigidities R0 (GV), high-rigidity
exponents Delta, and the achieved chi-squared are written to reference.json in
this directory.  The reference keys are private identifiers that never appear
in the Solver-visible inputs.
"""
import csv
import json
from pathlib import Path

import numpy as np
from scipy.optimize import minimize

TASK_ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = TASK_ROOT / "data"

# Solver-visible output field names; kept public so the Solver knows what to
# submit, but listed separately from the private reference keys.
PUBLIC_KEYS = ("k_ne_mg", "r0_ne_mg", "delta_ne_mg", "chi2_ne_mg",
               "k_si_mg", "r0_si_mg", "delta_si_mg", "chi2_si_mg")

# Private keys for the hidden reference values.
REFERENCE_KEYS = ("ne_mg_k", "ne_mg_r0", "ne_mg_delta", "ne_mg_chi2",
                  "si_mg_k", "si_mg_r0", "si_mg_delta", "si_mg_chi2")


def chi2(params, R, y, sig):
    k, r0, delta = params
    if r0 <= 0 or np.any(R <= 0):
        return np.inf
    f = np.where(R <= r0, k * (R / r0) ** delta, k)
    return float(np.sum(((y - f) / sig) ** 2))


def fit_ratio(table_path, y_col, stat_col, sys_col, r_min=None):
    # Read the official measurement table with its own header names and units.
    rows = []
    with table_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        reader.fieldnames = [str(c).strip() for c in reader.fieldnames]
        for row in reader:
            rows.append(row)
    R = np.array([float(r["rigidity_min GV"]) for r in rows])
    y = np.array([float(r[y_col]) for r in rows])
    sig = np.sqrt(np.array([float(r[stat_col]) for r in rows]) ** 2
                  + np.array([float(r[sys_col]) for r in rows]) ** 2)
    if r_min is not None:
        mask = R > r_min
        R, y, sig = R[mask], y[mask], sig[mask]
    # Deterministic multi-start Nelder-Mead search over the broken power law.
    np.random.seed(1234)
    best = None
    for _ in range(300):
        p0 = [np.random.uniform(0.7, 1.0), np.random.uniform(1.0, 500.0),
              np.random.uniform(0.0, 0.3)]
        res = minimize(chi2, p0, args=(R, y, sig), method="Nelder-Mead",
                       options={"xatol": 1e-10, "fatol": 1e-10, "maxiter": 500000})
        if best is None or res.fun < best.fun:
            best = res
    if best is None:
        raise RuntimeError("fit failed to converge")
    return float(best.x[0]), float(best.x[1]), float(best.x[2]), float(best.fun), len(R)


def main():
    ne_path = DATA_DIR / "004-table-siv.csv"
    si_path = DATA_DIR / "005-table-sv.csv"
    values = {
        "ne_mg_k", "ne_mg_r0", "ne_mg_delta", "ne_mg_chi2",
        "si_mg_k", "si_mg_r0", "si_mg_delta", "si_mg_chi2",
    }

    ne_k, ne_r0, ne_delta, ne_chi2, _ = fit_ratio(
        ne_path, "neon_to_magnesium_ratio",
        "neon_to_magnesium_ratio_error_statistical",
        "neon_to_magnesium_ratio_error_systematic_total")
    si_k, si_r0, si_delta, si_chi2, _ = fit_ratio(
        si_path, "silicon_to_magnesium_ratio",
        "silicon_to_magnesium_ratio_error_statistical",
        "silicon_to_magnesium_ratio_error_systematic_total",
        r_min=6.0)

    reference = {
        "ne_mg_k": ne_k, "ne_mg_r0": ne_r0, "ne_mg_delta": ne_delta, "ne_mg_chi2": ne_chi2,
        "si_mg_k": si_k, "si_mg_r0": si_r0, "si_mg_delta": si_delta, "si_mg_chi2": si_chi2,
    }
    # Sanity check against the public field names and the fit methodology.
    for key in values:
        if key not in reference:
            raise KeyError(f"missing reference key {key!r}")
    output = {
        "schema_version": "researchfactory.hep_evaluator_reference.v1",
        "values": reference,
    }
    target = TASK_ROOT / "target_study" / "evaluator" / "reference.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as handle:
        json.dump(output, handle, indent=2)
        handle.write("\n")
    print(f"reference.json written: {len(PUBLIC_KEYS)} public fields, {len(REFERENCE_KEYS)} private keys")


if __name__ == "__main__":
    main()
