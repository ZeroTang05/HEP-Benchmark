#!/usr/bin/env python3
"""Compute the hidden reference values for the AMS fine time structures task.

Reads the public measurement table ./data/tables-sm-all.csv, computes the RMS
deviation of the 79-point proton flux time series from its bin mean for each
rigidity bin, compares it with the mean statistical error of the bin, and
reports the upper edge of the last bin with amplitude-to-error ratio greater than 2.
"""

import csv
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TASK_ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
DATA_CSV = os.path.join(TASK_ROOT, "data", "tables-sm-all.csv")

THRESHOLD = 2.0


def read_table(path):
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
    rows = [{k.strip(): v.strip() for k, v in r.items()} for r in rows]
    return rows


def group_bins(rows):
    bins = {}
    order = []
    for r in rows:
        lo = float(r["rigidity_min GV"])
        hi = float(r["rigidity_max GV"])
        key = (lo, hi)
        if key not in bins:
            bins[key] = []
            order.append(key)
        bins[key].append(
            (
                float(r["bartels_rotation_number"]),
                float(r["proton_flux m^-2sr^-1s^-1GV^-1"]),
                float(r["proton_flux_error_statistical m^-2sr^-1s^-1GV^-1"]),
            )
        )
    return order, bins


def main():
    rows = read_table(DATA_CSV)
    order, bins = group_bins(rows)

    signiffs = []
    for key in order:
        pts = bins[key]
        fluxes = [p[1] for p in pts]
        stats = [p[2] for p in pts]
        n = len(fluxes)
        mean = sum(fluxes) / n
        mean_stat = sum(stats) / n
        rms = math.sqrt(sum((f - mean) ** 2 for f in fluxes) / n)
        sig = rms / mean_stat if mean_stat > 0 else None
        signiffs.append((key[0], key[1], rms, mean_stat, sig))

    # 最高一个超过约定阈值的分箱上边界即本题的转折点。
    ordered = sorted(signiffs)
    above = [row for row in ordered if row[4] is not None and row[4] > THRESHOLD]
    if not above or above[-1] == ordered[-1]:
        raise ValueError("the specified threshold has no crossing in the measured range")
    reference = {"values": {"ref_vanishing_rigidity_gv": above[-1][1]}}
    print(json.dumps(reference))
    return reference


if __name__ == "__main__":
    main()
