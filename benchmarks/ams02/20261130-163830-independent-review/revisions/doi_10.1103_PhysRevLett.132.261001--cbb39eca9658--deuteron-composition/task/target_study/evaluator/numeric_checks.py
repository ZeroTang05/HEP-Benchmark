#!/usr/bin/env python3
"""Executable pioneer reference analysis for the deuteron-composition task.

This script derives the hidden reference values from the public Solver inputs.
It fits the AMS time-averaged deuteron flux Phi_D above 4.5 GV as a weighted
sum of the 4He primary template and the 3He secondary template:

    Phi_D = a * Phi_4He + b * Phi_3He

The fit minimizes chi2 = sum_i (Phi_D(i) - a Phi_4He(i) - b Phi_3He(i))^2 /
sigma_i^2 over the rigidity bins whose midpoint lies above 4.5 GV, weighted by
the published deuteron flux error (statistical and systematic in quadrature).
The hidden reference values for the evaluator are the fitted template scale coefficients a and b.
"""
import csv
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
TASK_ROOT = HERE.parent.parent
DATA = TASK_ROOT / "data"


def read_csv(path):
    with path.open(encoding="utf-8", newline="") as handle:
        rows = [dict(row) for row in csv.DictReader(handle)]
    return [{key.strip(): value.strip() for key, value in row.items()} for row in rows]


def fit(points):
    """Weighted least-squares fit of Phi_D = a * Phi_4He + b * Phi_3He.

    points: list of (Phi_4He, Phi_3He, Phi_D, sigma) over the selected bins,
    weighted by the published deuteron flux error.
    Returns (a, b, chi2, dof, err_a, err_b).
    """
    n = len(points)
    weight = [1.0 / (p[3] ** 2) for p in points]
    S00 = sum(weight[i] * points[i][0] ** 2 for i in range(n))
    S01 = sum(weight[i] * points[i][0] * points[i][1] for i in range(n))
    S11 = sum(weight[i] * points[i][1] ** 2 for i in range(n))
    T0 = sum(weight[i] * points[i][0] * points[i][2] for i in range(n))
    T1 = sum(weight[i] * points[i][1] * points[i][2] for i in range(n))
    det = S00 * S11 - S01 ** 2
    if det == 0.0:
        raise SystemExit("singular normal matrix: templates are proportional")
    a = (T0 * S11 - T1 * S01) / det
    b = (T1 * S00 - T0 * S01) / det
    chi2 = sum(
        weight[i] * (points[i][0] * a + points[i][1] * b - points[i][2]) ** 2
        for i in range(n)
    )
    # Covariance matrix of the solution is the inverse of the Hessian.
    err_a = math.sqrt(S11 / det)
    err_b = math.sqrt(S00 / det)
    return a, b, chi2, n - 2, err_a, err_b


def main():
    d_rows = read_csv(DATA / "003-table-s100.csv")
    he_rows = read_csv(DATA / "005-table-s102.csv")
    if len(d_rows) != 26 or len(he_rows) != 26:
        raise SystemExit("expected 26 rigidity bins in both tables")

    by_bin = {(row["rigidity_min GV"], row["rigidity_max GV"]): row for row in he_rows}

    points = []
    for row in d_rows:
        low = float(row["rigidity_min GV"])
        high = float(row["rigidity_max GV"])
        if high <= 4.5 or (low + high) / 2.0 <= 4.5:
            continue
        helm = by_bin[(row["rigidity_min GV"], row["rigidity_max GV"])]
        points.append(
            (
                float(helm["4He_flux m^-2sr^-1s^-1GV^-1"]),
                float(helm["3He_flux m^-2sr^-1s^-1GV^-1"]),
                float(row["D_flux m^-2sr^-1s^-1GV^-1"]),
                math.sqrt(
                    float(row["D_flux_error_statistical m^-2sr^-1s^-1GV^-1"]) ** 2
                    + float(row["D_flux_error_systematic m^-2sr^-1s^-1GV^-1"]) ** 2
                ),
            )
        )

    a, b, chi2, dof, err_a, err_b = fit(points)
    print(f"bins above 4.5 GV: {len(points)}")
    print(f"degrees of freedom: {dof}")
    print(f"4He template coefficient a = {a:.6f} +/- {err_a:.6f}")
    print(f"3He template coefficient b = {b:.6f} +/- {err_b:.6f}")
    print(f"chi2                 = {chi2:.3f}  chi2/dof = {chi2 / dof:.3f}")

    values = {
        "a": a,
        "b": b,
        "err_a": err_a,
        "err_b": err_b,
        "chi2": round(chi2, 3),
        "chi2_per_dof": round(chi2 / dof, 4),
    }
    print(json.dumps(values, indent=2))

    # Store the reference values for the hidden evaluator together with the
    # tolerance from the paper's reported uncertainty bounds.
    out = {
        "schema_version": "researchfactory.hep_evaluator_reference.v1",
        "values": {
            "a": round(a, 6),
            "b": round(b, 6),
        },
        "metadata": {
            "tolerance_a": 0.005,
            "tolerance_b": 0.05,
            "publication": "PhysRevLett.132.261001",
            "fit_notes": "weighted least-squares of Phi_D above 4.5 GV against the"
            " 4He and 3He flux templates, weighted by the D flux error"
            " (statistical and systematic in quadrature); 18 bins, 16 dof.",
        },
    }
    reference = TASK_ROOT / "target_study" / "evaluator" / "reference.json"
    reference.parent.mkdir(parents=True, exist_ok=True)
    reference.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("reference.json written to", reference)


if __name__ == "__main__":
    main()
