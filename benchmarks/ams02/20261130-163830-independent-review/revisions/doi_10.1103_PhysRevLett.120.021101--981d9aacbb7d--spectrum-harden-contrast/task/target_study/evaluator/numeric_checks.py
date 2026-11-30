"""Determine the hidden reference values from the public B/C ratio input.

The Solver is handed the same material. It must read the official AMS-02
boron-to-carbon ratio table, fit the logarithm of the ratio against the
logarithm of the rigidity midpoint with a chi2 linear model in the low-rigidity
and high-rigidity intervals, and report the two spectral indices, their change
and the propagated 1 sigma uncertainty. This script reproduces that analysis
identically.
"""
import csv
import json
import math
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent.parent
DATA = BASE / "data"
CSV_PATH = DATA / "bc_ratios.csv"

LOW_MIN = 60.3   # GV, lower bound of the low-rigidity interval
LOW_MAX = 192.0  # GV, upper bound of the low-rigidity interval
HIGH_MIN = 192.0  # GV, lower bound of the high-rigidity interval
HIGH_MAX = 3300.0  # GV, upper bound of the high-rigidity interval


def read_table(path):
    """Read the official measurement table with pandas-style headers."""
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    headers = [column.strip() for column in rows[0]]
    columns = {name: index for index, name in enumerate(headers)}
    measurements = []
    for row in rows[1:]:
        if not row or all(value.strip() == "" for value in row):
            continue
        measurements.append({
            "rigidity_min": float(row[columns["rigidity_min GV"]]),
            "rigidity_max": float(row[columns["rigidity_max GV"]]),
            "ratio": float(row[columns["boron_to_carbon_ratio"]]),
            "stat": float(row[columns["boron_to_carbon_ratio_error_statistical"]]),
            "systematic": float(row[columns["boron_to_carbon_ratio_error_systematic_total"]]),
        })
    return measurements


def fit_interval(measurements, interval_min, interval_max):
    """Fit log(ratio) vs log(rigidity midpoint) by chi2 minimisation.

    The rigidity midpoint is the log-weighted bin centre used by the AMS
    collaboration: R = sqrt(r_min * r_max). Each bin is weighted by the inverse
    variance of the log-ratio error, sqrt(stat**2 + systematic**2) / ratio.
    """
    xs = []
    ys = []
    ws = []
    for measurement in measurements:
        rigidity_min = measurement["rigidity_min"]
        rigidity_max = measurement["rigidity_max"]
        if rigidity_min >= interval_min and rigidity_max <= interval_max:
            midpoint = math.sqrt(rigidity_min * rigidity_max)
            x = math.log(midpoint)
            sigma = math.sqrt(measurement["stat"] ** 2 + measurement["systematic"] ** 2)
            xs.append(x)
            ys.append(math.log(measurement["ratio"]))
            ws.append((measurement["ratio"] / sigma) ** 2)
    sum_w = float(sum(ws))
    sum_wx = float(sum(w * x for w, x in zip(ws, xs)))
    sum_wy = float(sum(w * y for w, y in zip(ws, ys)))
    sum_wxx = float(sum(w * x * x for w, x in zip(ws, xs)))
    sum_wxy = float(sum(w * x * y for w, x, y in zip(ws, xs, ys)))
    slope = (sum_w * sum_wxy - sum_wx * sum_wy) / (sum_w * sum_wxx - sum_wx ** 2)
    intercept = (sum_wy - slope * sum_wx) / sum_w
    mean_x = sum_wx / sum_w
    sxx = float(sum(w * (x - mean_x) ** 2 for w, x in zip(ws, xs)))
    slope_error = math.sqrt(1.0 / sxx)
    chi2 = float(sum(w * (y - intercept - slope * x) ** 2 for w, x, y in zip(ws, xs, ys)))
    return {
        "slope": slope,
        "slope_error": slope_error,
        "chi2_per_dof": chi2 / (len(xs) - 2),
        "n_bins": len(xs),
    }


def main():
    measurements = read_table(CSV_PATH)
    low = [
        measurement
        for measurement in measurements
        if measurement["rigidity_min"] >= LOW_MIN and measurement["rigidity_max"] <= LOW_MAX
    ]
    high = [
        measurement
        for measurement in measurements
        if measurement["rigidity_min"] >= HIGH_MIN and measurement["rigidity_max"] <= HIGH_MAX
    ]
    low_fit = fit_interval(low, LOW_MIN, LOW_MAX)
    high_fit = fit_interval(high, HIGH_MIN, HIGH_MAX)
    delta = high_fit["slope"] - low_fit["slope"]
    delta_error = math.sqrt(low_fit["slope_error"] ** 2 + high_fit["slope_error"] ** 2)

    reference = {
        "slope_low_ref": low_fit["slope"],
        "slope_high_ref": high_fit["slope"],
        "delta_ref": delta,
        "delta_error_ref": delta_error,
        "chi2_low_ref": low_fit["chi2_per_dof"],
        "chi2_high_ref": high_fit["chi2_per_dof"],
    }
    print(json.dumps(reference, indent=2, ensure_ascii=False))
    return reference


if __name__ == "__main__":
    main()
