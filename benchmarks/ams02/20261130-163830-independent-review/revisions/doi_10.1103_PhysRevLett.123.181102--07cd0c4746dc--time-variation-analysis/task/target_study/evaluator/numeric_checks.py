#!/usr/bin/env python3
"""Compute the reference values for the evaluator numeric checks.

Reads the official public measurement table (Tables I-XXI, 21 Bartels rotation
time periods) and computes the mean, standard deviation and coefficient of
variation of the 3He/4He flux ratio across the time periods for the
representative rigidity bins, together with the chi-squared constancy test
value for the same bins.

Reference decisions:
  - The standard deviation is the population standard deviation (ddof=0) of
    the ratio across the 21 periods.
  - The chi-squared test uses the released statistical error only, because the
    released total systematic error includes the ignorable time-independent
    portion of the flux uncertainties.
  - A bin is "time dependent" when the chi-squared exceeds the 95% C.L.
    critical value for 20 degrees of freedom (approximately 31.4).
"""
import json
import os

import numpy as np
import pandas as pd

# evaluator/ -> target_study/ -> task/
WORK_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DATA_DIR = os.path.join(WORK_DIR, "data")

# Representative rigidity bins for the time-constancy test (below and above 4 GV).
REPRESENTATIVE_BINS = [
    (2.15, 2.40, "below_4gv"),
    (2.40, 2.67, "below_4gv"),
    (3.64, 4.02, "below_4gv"),
    (8.48, 9.26, "above_4gv"),
    (9.26, 10.10, "above_4gv"),
    (14.10, 15.30, "above_4gv"),
]

# The decision rules for the chi-squared constancy test with 20 degrees of
# freedom at the 95% confidence level.
CRITICAL_CHI2 = 31.4


def conclusion(chi2):
    """Classify a bin using the 95% C.L. critical value for 20 degrees of freedom."""
    return "time dependent" if chi2 > CRITICAL_CHI2 else "consistent with a constant value"

DECISION_CHECKS = {
    # (name, rigidity bin, statistic)
    "coefficient_of_variation_low": ((2.15, 2.40), "coefficient_of_variation"),
    "coefficient_of_variation_high": ((14.10, 15.30), "coefficient_of_variation"),
    "chi2_constant_low": ((2.15, 2.40), "chi2_constant_fit"),
}


def bin_statistics(ratio, stat_err):
    """Mean, population std, coefficient of variation and chi2 constant test."""
    mean = float(np.mean(ratio))
    std = float(np.std(ratio))
    chi2 = float(np.sum(((ratio - mean) ** 2) / stat_err**2))
    return {
        "mean": mean,
        "std": std,
        "coefficient_of_variation": std / mean,
        "chi2_constant_fit": chi2,
        "conclusion": conclusion(chi2),
    }


def main():
    dt = pd.read_csv(os.path.join(DATA_DIR, "tables-smi-smxxi.csv"))
    dt.columns = [c.strip() for c in dt.columns]
    r_bins = pd.to_numeric(dt["rigidity_min GV"]).values
    ratio = pd.to_numeric(dt["helium3_to_helium4_ratio"]).values
    estat = pd.to_numeric(dt["helium3_to_helium4_ratio_error_statistical"]).values

    # The 21 time periods (Bartels rotations 2426 to 2513).
    assert len(dt["bartels_rotation_start"].unique()) == 21

    table = {"below_4gv": {}, "above_4gv": {}}
    for lo, hi, group in REPRESENTATIVE_BINS:
        mask = r_bins == lo
        stats = bin_statistics(ratio[mask], estat[mask])
        table[group][f"{lo:.2f}-{hi:.2f}"] = {
            "mean": round(stats["mean"], 5),
            "std": round(stats["std"], 5),
            "coefficient_of_variation": round(stats["coefficient_of_variation"], 4),
            "chi2_constant_fit": round(stats["chi2_constant_fit"], 1),
            "conclusion": stats["conclusion"],
        }

    values = {}
    for name, (bin_r, stat) in DECISION_CHECKS.items():
        key = f"{bin_r[0]:.2f}-{bin_r[1]:.2f}"
        stats = table["below_4gv"].get(key, table["above_4gv"].get(key))
        values[name] = round(stats[stat], 1 if stat == "chi2_constant_fit" else 4)

    # Conclusion: each bin is classified with the 95% C.L. critical value.
    def classify(group):
        return "time dependent" if any(
            stats["conclusion"] == "time dependent" for stats in table[group].values()
        ) else "consistent with a constant value"

    result = {
        "time_variation": table,
        "conclusions": {
            "below_4gv": classify("below_4gv"),
            "above_4gv": classify("above_4gv"),
        },
        "limitations": (
            "The chi-squared constancy test treats the 21 ratios in a rigidity bin as "
            "independent samples; this is justified by the uncorrelated statistical errors "
            "of the AMS time-period measurements, while the released ratio systematic error "
            "contains a partially correlated component of the 3He and 4He flux systematics "
            "and a time-dependent component from instrumental effects. The constancy "
            "test conditions on statistical errors and does not propagate that systematic "
            "uncertainty. The limiting factor is "
            "that the released tables provide the total ratio systematic error without the "
            "cross-bin correlation structure of the ratio, so the per-bin tests cannot "
            "account for bin-to-bin correlations in the released uncertainties."
        ),
    }
    print(json.dumps(result, indent=2))
    print(json.dumps(values, indent=2))

    # Self verification: the hidden reference values must agree with the
    # numbers derived by this script from the public tables.
    with open(os.path.join(os.path.dirname(__file__), "reference.json")) as f:
        ref = json.loads(f.read())
    assert ref.get("values") == values, (
        "reference.json values diverge from the script output: "
        f"reference={ref.get('values')} computed={values}"
    )
    print("reference values verified against task/target_study/evaluator/reference.json")


if __name__ == "__main__":
    main()
