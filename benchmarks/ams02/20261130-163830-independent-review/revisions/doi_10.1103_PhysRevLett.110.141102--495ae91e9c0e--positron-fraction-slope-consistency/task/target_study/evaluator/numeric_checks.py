"""Reproduce the reference signed slopes for the slope-consistency task.

The numerical checks ``slope_low_energy`` and ``slope_high_energy``
are recomputed from the public table ``task/data/positron_fraction.csv`` with
pandas, and verified against ``evaluator/reference.json``.

The bin pairs are the example bins named in the task method.  The low-energy
decline is taken between the bins 1.97-2.28 GeV and 9.95-10.73 GeV; the
rising range between the bins 20.54-21.76 GeV and 69.00-74.30 GeV.  Because
the table is binned, the representative energy of a bin is its midpoint and
the slope per decade of energy is

    d(fraction) / d(log10 E) = (f2 - f1) / (log10 E2 - log10 E1).

The numeric checks compare the signed slope values in fraction per decade.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import pandas as pd

TASK_ROOT = Path(__file__).resolve().parent.parent.parent

DATA_PATH = TASK_ROOT / "data" / "positron_fraction.csv"
SCHEMA_PATH = TASK_ROOT / "target_study" / "evaluator" / "schema.json"
REFERENCE_PATH = TASK_ROOT / "target_study" / "evaluator" / "reference.json"

# Example bins from the task method: (R_min_1, R_max_1, R_min_2, R_max_2) GeV.
LOW_ENERGY_BINS = (1.97, 2.28, 9.95, 10.73)
HIGH_ENERGY_BINS = (20.54, 21.76, 69.00, 74.30)


def bin_row(edges: tuple[float, float], data: pd.DataFrame) -> pd.Series:
    """Row of the table matching the given bin edges (R_min, R_max) in GeV."""
    rmin, rmax = edges
    mask = (data["R_min"] == rmin) & (data["R_max"] == rmax)
    candidate = data.loc[mask]
    if candidate.empty:
        raise ValueError("bin pair %r is not in the table" % (edges,))
    return candidate.iloc[0]


def slope_per_decade(lower: pd.Series, upper: pd.Series) -> float:
    """Slope of the fraction per decade of energy between two binned rows."""
    energy_lower = (lower["R_min"] + lower["R_max"]) / 2.0
    energy_upper = (upper["R_min"] + upper["R_max"]) / 2.0
    fraction_lower = float(lower["Fraction"])
    fraction_upper = float(upper["Fraction"])
    if energy_lower <= 0 or energy_upper <= 0:
        raise ValueError("bin edges must be positive for a log10 slope")
    delta = math.log10(energy_upper) - math.log10(energy_lower)
    if delta <= 0:
        raise ValueError("the upper bin must lie above the lower bin")
    return (fraction_upper - fraction_lower) / delta


def main() -> int:
    data = pd.read_csv(DATA_PATH, sep=",", skipinitialspace=True)
    if "R_min" not in data.columns or "Fraction" not in data.columns:
        raise ValueError("public table is missing R_min or Fraction")

    results = {
        "slope_low_energy": slope_per_decade(
            bin_row((LOW_ENERGY_BINS[0], LOW_ENERGY_BINS[1]), data),
            bin_row((LOW_ENERGY_BINS[2], LOW_ENERGY_BINS[3]), data)),
        "slope_high_energy": slope_per_decade(
            bin_row((HIGH_ENERGY_BINS[0], HIGH_ENERGY_BINS[1]), data),
            bin_row((HIGH_ENERGY_BINS[2], HIGH_ENERGY_BINS[3]), data)),
    }

    # ---- verify against the reference -------------------------------------------------
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    reference = json.loads(REFERENCE_PATH.read_text(encoding="utf-8"))

    names = [item["name"] for item in schema.get("numeric_checks", [])]
    for name in set(names).difference(reference.get("values", {})):
        print(f"FAIL: evaluator numeric check {name!r} has no reference value", file=sys.stderr)
        return 1
    for name in set(names).difference(results):
        print(f"FAIL: {name!r} was not recomputed", file=sys.stderr)
        return 1
    for name in names:
        expected = reference["values"][name]
        actual = results[name]
        pointer = next(item["json_pointer"] for item in schema["numeric_checks"]
                       if item["name"] == name)
        status = "PASS" if math.isclose(actual, expected, rel_tol=0.0, abs_tol=1e-12) else "FAIL"
        print(f"{status}: {name} (output.json{pointer}): recomputed={actual}, reference={expected}")
        if status == "FAIL":
            return 1
    print("PASS: all reference signed slopes reproduce from the public table")
    return 0


if __name__ == "__main__":
    sys.exit(main())
