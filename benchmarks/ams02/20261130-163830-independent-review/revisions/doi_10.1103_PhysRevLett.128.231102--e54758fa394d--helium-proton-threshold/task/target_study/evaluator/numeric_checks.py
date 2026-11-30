"""Recompute the helium-to-proton threshold from the public daily table.

This script is the executable scientific reference for the hidden evaluator.
It runs on the public CSV supplied in task/data/helium_daily_flux.csv and
prints the threshold rigidity that the judge uses to score the decisive
deliverable.

Method (matches the paper's Fig. S21/S22 reasoning):
  1. Group each day's 26 rigidity bins by date.
  2. Within a rigidity bin, average the daily helium-to-proton ratio year by
     year, using the available days in each of the 9 calendar years (2011-2019).
  3. Per bin, the multi-year long-term variation amplitude is the year-to-year
     relative spread (max - min) / mean of the yearly means.
  4. The transition rigidity is the lower edge of the first bin whose
     relative spread drops below 0.30%, the operational threshold specified in the task.
"""
import csv
from collections import defaultdict
from pathlib import Path

DATA_PATH = Path("task/data/helium_daily_flux.csv")
SPREAD_THRESHOLD = 0.0030  # 0.30% relative spread


def load_bin_edges(path):
    """Return the rigidity bin edges (low, high) as a dict in GV order."""
    edges = {}
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            low = float(row["rigidity_min GV"])
            high = float(row["rigidity_max GV"])
            edges.setdefault(low, high)
    return edges


def yearly_means(path):
    """Yearly mean of the helium-to-proton ratio per rigidity bin."""
    yearly = defaultdict(lambda: defaultdict(list))
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            year = row["date YYYY-MM-DD"][:4]
            low = float(row["rigidity_min GV"])
            value = float(row["helium_to_proton_ratio"])
            yearly[low][year].append(value)
    means = defaultdict(dict)
    for low in sorted(yearly):
        for year in sorted(yearly[low]):
            values = yearly[low][year]
            means[low][year] = sum(values) / len(values)
    return means


def compute_spread(year_means):
    """Year-to-year relative spread of the yearly mean per bin."""
    spreads = {}
    for low, vals in year_means.items():
        values = list(vals.values())
        if len(values) < 2:
            spreads[low] = None
            continue
        mean = sum(values) / len(values)
        spread = (max(values) - min(values)) / mean
        spreads[low] = spread
    return spreads


def main():
    bin_edges = load_bin_edges(DATA_PATH)
    year_means = yearly_means(DATA_PATH)
    spreads = compute_spread(year_means)

    print(f"bins: {len(bin_edges)}")
    threshold = None
    for low in sorted(bin_edges):
        high = bin_edges[low]
        spread = spreads.get(low)
        display = f"{spread:.4%}" if spread is not None else ""
        print(f"{low:.2f} GV - {high:.2f} GV: spread = {display}")
        if spread is not None and threshold is None and spread < SPREAD_THRESHOLD:
            threshold = low
            threshold_spread = spread

    print(f"\nfirst bin below {SPREAD_THRESHOLD:.3%}: [{threshold:.2f} - "
          f"{bin_edges[threshold]:.2f}] GV with spread {threshold_spread:.4%}")
    print(f"reference threshold_rigidity: {threshold!r}")
    assert threshold is not None, "no bin crosses the 0.30% spread threshold"


if __name__ == "__main__":
    main()
