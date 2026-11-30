#!/usr/bin/env python3
"""Compute the low-energy turn-on reference ratio for the solar modulation task.

Reads the public input in the staged package (the published Table I measurement
of Phi(e+ + e-) in task/data/flux_table.csv) and the public fit result of the
previous task in the series, the combined flux over [30.2 GeV, 1 TeV]:
  C = 324.4585147129546  GeV^-1 m^-2 sr^-1 s^-1
  gamma = -3.171932346719646
and writes the ratio of the measured to the extrapolated flux at the bin
centered on 5.24 GeV to the hidden reference.json.
"""
import csv
import json
import math
import os

HERE = os.path.dirname(os.path.abspath(__file__))
TASK_ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
CSV_PATH = os.path.join(TASK_ROOT, "data", "flux_table.csv")

C = 324.4585147129546  # power-law constant from the prior task's fit
GAMMA = -3.171932346719646  # spectral index of the prior task's fit
TARGET_E = 5.24  # bin centre to which the ratio is referred


def read_flux_table():
    rows = []
    with open(CSV_PATH, newline="") as f:
        for r in csv.DictReader(f):
            rows.append({
                "low": float(r["energy_min_GeV"]),
                "high": float(r["energy_max_GeV"]),
                "E": float(r["E_center_GeV"]),
                "flux": float(r["flux_1over_GeV_m2_sr_s"]),
                "stat": float(r["stat_error"]),
                "syst": float(r["syst_error"]),
            })
    return rows


def main():
    rows = read_flux_table()
    # The bin that the ratio diagnostic refers to.
    target_bin = next(r for r in rows if abs(r["E"] - TARGET_E) < 0.1)
    measured = target_bin["flux"]
    predicted = C * (target_bin["E"] ** GAMMA)
    ratio = measured / predicted

    values = {
        "numeric:low_energy_ratio": ratio,
    }
    with open(os.path.join(HERE, "reference.json"), "w") as f:
        json.dump({"schema_version": "researchfactory.hep_evaluator_reference.v1",
                   "values": values}, f, indent=2)
    print(json.dumps(values, indent=2))


if __name__ == "__main__":
    main()
