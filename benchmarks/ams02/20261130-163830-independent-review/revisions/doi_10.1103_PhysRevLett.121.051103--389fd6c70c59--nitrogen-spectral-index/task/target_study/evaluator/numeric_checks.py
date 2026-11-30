#!/usr/bin/env python3
"""Reference computation for the nitrogen flux spectral index task.

The hidden reference values are derived from the public official nitrogen-flux
CSV in ``data/nitrogen_flux.csv`` with the two-point logarithmic derivative

    gamma = [log(Phi_high) - log(Phi_low)] / [log(R_high) - log(R_low)]

over the two rigidity intervals declared in this task. The script prints the
values that the evaluator in ``reference.json`` uses to score the solver.
"""
from __future__ import annotations

import csv
import json
from math import log, sqrt
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE.parent.parent / "data"


def read_bin_flows() -> dict[tuple[float, float], float]:
    """Load the official table with stripped header names and return a bin map."""
    path = DATA_DIR / "nitrogen_flux.csv"
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        headers = [header.strip() for header in next(reader)]
        rows = [dict(zip(headers, line)) for line in reader]
    return {
        (float(row["rigidity_min GV"].strip()), float(row["rigidity_max GV"].strip())):
        float(row["nitrogen_flux m^-2sr^-1s^-1GV^-1"].strip())
        for row in rows
    }


def spectral_index(
    flows: dict[tuple[float, float], float],
    low_bin: tuple[float, float],
    high_bin: tuple[float, float],
) -> float:
    """用两个分箱的几何中心作为通量的代表刚度。"""
    low_center = sqrt(low_bin[0] * low_bin[1])
    high_center = sqrt(high_bin[0] * high_bin[1])
    return log(flows[high_bin] / flows[low_bin]) / log(high_center / low_center)


def main() -> None:
    flows = read_bin_flows()
    values = {
        "low": spectral_index(flows, (8.48, 9.26), (60.3, 64.8)),
        "high": spectral_index(flows, (880.0, 1300.0), (1300.0, 3300.0)),
    }
    print(json.dumps(values, indent=2))
    print(f"\nspectral_index_low   = {values['low']:.6f}")
    print(f"spectral_index_high  = {values['high']:.6f}")


if __name__ == "__main__":
    main()
