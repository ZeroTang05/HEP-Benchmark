"""Compute the hidden numeric reference values from the public AMS-02 ratio tables.

The hidden reference describes the high-rigidity power-law index of the
secondary-to-primary ratios B/C (table-18.csv) and B/O (table-21.csv) in the
rigidity interval [192, 3300] GV that the AMS-02 analysis reports as the
high-rigidity region, together with the difference of the two fitted slopes.

Method: weighted log-linear fit of log(ratio) = a + b * log(R) over the bins
with bin-midpoint R >= 192 GV, with weights w = (ratio / sigma_total)^2, using first-order propagation to log space.
The script recomputes the values from the staged public CSVs and writes them
to reference.json so the reference stays tied to the real data.

A useful cross-check (not part of the reference): because both ratios share
the boron flux, slope(B/C) - slope(B/O) = -slope(C/O), and the C/O primary
ratio is essentially flat in the same interval.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

BASE = Path(__file__).resolve().parents[3]
DATA = BASE / "task" / "data"


def read_csv(path: Path):
    with path.open("r", encoding="utf-8", newline="") as handle:
        lines = handle.read().splitlines()
    header = [h.strip() for h in lines[0].split(",")]
    rows = []
    for line in lines[1:]:
        if not line.strip():
            continue
        values = [v.strip() for v in line.split(",")]
        rows.append(dict(zip(header, values)))
    return rows


def fit_slope(rows: list[dict], ratio_col: str, stat_col: str, syst_col: str,
              rmin: float, rmax: float):
    logxs = []
    logys = []
    weights = []
    for row in rows:
        r_low = float(row["rigidity_min GV"])
        r_high = float(row["rigidity_max GV"])
        mid = (r_low + r_high) / 2.0
        if mid < rmin or mid > rmax:
            continue
        ratio = float(row[ratio_col])
        stat = float(row[stat_col])
        syst = float(row[syst_col])
        err = math.sqrt(stat * stat + syst * syst)
        if ratio <= 0 or err <= 0:
            continue
        logxs.append(math.log(mid))
        logys.append(math.log(ratio))
        weights.append((ratio / err) ** 2)

    n = len(logxs)
    if n < 2:
        raise ValueError(f"too few bins between {rmin} and {rmax} GV: n={n}")

    sx = sum(w * x for w, x in zip(weights, logxs))
    sxx = sum(w * x * x for w, x in zip(weights, logxs))
    sy = sum(w * y for w, y in zip(weights, logys))
    sxy = sum(w * x * y for w, x, y in zip(weights, logxs, logys))
    s0 = sum(weights)

    denom = s0 * sxx - sx * sx
    slope = (s0 * sxy - sx * sy) / denom
    intercept = (sy * sxx - sx * sxy) / denom
    var_slope = s0 / denom
    se = math.sqrt(abs(var_slope))

    return {
        "slope": round(slope, 4),
        "std_error": round(se, 4),
        "n_bins": n,
        "interval": [rmin, rmax],
        "intercept": round(intercept, 4),
    }


def main():
    bc_rows = read_csv(DATA / "table-18.csv")
    bo_rows = read_csv(DATA / "table-21.csv")

    rmin, rmax = 192.0, 3300.0
    bc = fit_slope(
        bc_rows, "boron_to_carbon_ratio", "boron_to_carbon_ratio_error_statistical",
        "boron_to_carbon_ratio_error_systematic_total", rmin, rmax)
    bo = fit_slope(
        bo_rows, "boron_to_oxygen_ratio", "boron_to_oxygen_ratio_error_statistical",
        "boron_to_oxygen_ratio_error_systematic_total", rmin, rmax)

    diff = bc["slope"] - bo["slope"]

    reference = {
        "schema_version": "researchfactory.hep_evaluator_reference.v1",
        "values": {
            "slope_bc_hi": bc["slope"],
            "std_error_bc_hi": bc["std_error"],
            "slope_bo_hi": bo["slope"],
            "std_error_bo_hi": bo["std_error"],
            "slope_diff_hi": round(diff, 4),
            "rmin_hi": rmin,
            "rmax_hi": rmax,
            "n_bins_bc": bc["n_bins"],
            "n_bins_bo": bo["n_bins"],
            "method": "weighted_log_linear_fit_bin_midpoint_combined_error",
        },
    }

    out = DATA.parent / "target_study" / "evaluator" / "reference.json"
    out.write_text(json.dumps(reference, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(reference, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
