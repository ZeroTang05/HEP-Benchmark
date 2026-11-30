"""Reproduce the hidden reference values from the public AMS ratio tables.

Fits the two-branch power law

    ratio(R) = C (R/86.5 GV)**Delta   for R <= 86.5 GV
    ratio(R) = C (R/86.5 GV)**delta    for R > 86.5 GV

to each of the Ne/O, Mg/O and Si/O flux-ratio tables over the 41 bins whose
lower bin edge (column "rigidity_min GV") is above 20 GV, minimizing

    chi2 = sum_i (y_i - f(R_i))**2 / sigma_i**2

with sigma_i = sqrt(stat_i**2 + sys_i**2). The high-rigidity slope `delta` of
each ratio and the inverse-variance weighted average of the three are printed
to stdout and match the values in reference.json.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import least_squares

BREAK = 86.5


def load_ratio(path: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(y, R, sigma) for the 41 bins whose rigidity_min GV exceeds 20 GV."""
    raw = pd.read_csv(path)
    columns = [str(c).strip() for c in raw.columns]
    raw.columns = columns
    if "neon_to_oxygen_ratio" in columns:
        ratio_col, stat_col, sys_col = (
            "neon_to_oxygen_ratio",
            "neon_to_oxygen_ratio_error_statistical",
            "neon_to_oxygen_ratio_error_systematic_total",
        )
    elif "magnesium_to_oxygen_ratio" in columns:
        ratio_col, stat_col, sys_col = (
            "magnesium_to_oxygen_ratio",
            "magnesium_to_oxygen_ratio_error_statistical",
            "magnesium_to_oxygen_ratio_error_systematic_total",
        )
    else:
        ratio_col, stat_col, sys_col = (
            "silicon_to_oxygen_ratio",
            "silicon_to_oxygen_ratio_error_statistical",
            "silicon_to_oxygen_ratio_error_systematic_total",
        )
    mask = raw["rigidity_min GV"].astype(float) > 20
    r = raw.loc[mask, "rigidity_min GV"].astype(float).values
    y = raw.loc[mask, ratio_col].astype(float).values
    stat = raw.loc[mask, stat_col].astype(float).values
    sysv = raw.loc[mask, sys_col].astype(float).values
    return y, r, np.sqrt(stat ** 2 + sysv ** 2)


def fit_ratio(y: np.ndarray, r: np.ndarray, sig: np.ndarray) -> tuple[float, float]:
    """Fit the two-branch power law; return (C, delta, fitted sigma of delta)."""

    def residual(params: np.ndarray) -> np.ndarray:
        C, Delta, delta = params
        slope = np.where(r <= BREAK, Delta, delta)
        return (y - C * (r / BREAK) ** slope) / sig

    def jac(params: np.ndarray) -> np.ndarray:
        C, Delta, delta = params
        slope = np.where(r <= BREAK, Delta, delta)
        model = C * (r / BREAK) ** slope
        df_dC = (r / BREAK) ** slope
        df_dDelta = np.where(r <= BREAK, C * np.log(r / BREAK) * (r / BREAK) ** Delta, 0.0)
        df_ddelta = np.where(r > BREAK, C * np.log(r / BREAK) * (r / BREAK) ** delta, 0.0)
        return np.column_stack([-df_dC / sig, -df_dDelta / sig, -df_ddelta / sig])

    best_c2 = 1e18
    best = None
    for C0 in np.linspace(0.12, 0.20, 32):
        for D0 in np.linspace(-0.12, 0.02, 32):
            for d0 in np.linspace(-0.20, -0.01, 32):
                res = least_squares(residual, [C0, D0, d0], jac=jac, method="lm",
                                    xtol=1e-14, gtol=1e-12, max_nfev=50000)
                c2 = float(np.sum(res.fun ** 2))
                if c2 < best_c2:
                    best_c2 = c2
                    best = res
    C, Delta, delta = best.x
    J = jac(best.x)
    cov = np.linalg.inv(J.T @ J) * (best_c2 / (len(y) - 3))
    return float(C), float(delta), float(np.sqrt(cov[2, 2]))


def main() -> None:
    base = Path(__file__).resolve()
    # The public data lives next to the evaluator in the hidden package.
    data_dir = base.parents[2] / "data"

    tables = {
        "neon_to_oxygen_ratio": data_dir / "006-table-svi.csv",
        "magnesium_to_oxygen_ratio": data_dir / "007-table-svii.csv",
        "silicon_to_oxygen_ratio": data_dir / "008-table-sviii.csv",
    }
    slopes = {}
    sigmas = {}
    for name, path in tables.items():
        y, r, sig = load_ratio(path)
        _, delta, se = fit_ratio(y, r, sig)
        slopes[name] = delta
        sigmas[name] = se

    weights = {k: 1.0 / (sigmas[k] ** 2) for k in slopes}
    mean = sum(w * s for w, s in zip(weights.values(), slopes.values())) / sum(weights.values())
    mean_sigma = 1.0 / np.sqrt(sum(weights.values()))

    output = {
        "delta_ne_o": slopes["neon_to_oxygen_ratio"],
        "delta_mg_o": slopes["magnesium_to_oxygen_ratio"],
        "delta_si_o": slopes["silicon_to_oxygen_ratio"],
        "mean_delta": mean,
        "sigma_delta_ne_o": sigmas["neon_to_oxygen_ratio"],
        "sigma_delta_mg_o": sigmas["magnesium_to_oxygen_ratio"],
        "sigma_delta_si_o": sigmas["silicon_to_oxygen_ratio"],
        "sigma_mean_delta": mean_sigma,
        "method": (
            "Two-branch power law with break fixed at 86.5 GV and continuous "
            "normalization, weighted least squares with sigma = sqrt(stat^2 + sys^2) "
            "over the 41 bins whose rigidity_min GV exceeds 20 GV."
        ),
    }
    print(json.dumps({k: output[k] for k in ("delta_ne_o", "delta_mg_o", "delta_si_o", "mean_delta",
                                              "sigma_mean_delta")}, indent=2))


if __name__ == "__main__":
    main()
