"""从实际观测日期复算各刚度分箱的 27 日周期功率。"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.signal import lombscargle

DATA = Path(__file__).resolve().parents[2] / "data" / "helium_daily_flux.csv"
DATE = "date YYYY-MM-DD"
VALUE = "helium_flux m^-2sr^-1s^-1GV^-1"
EDGES = ["rigidity_min GV", "rigidity_max GV"]
FREQUENCIES = np.linspace(1 / 29.5, 1 / 24.5, 128)


def compute_periodicity() -> dict:
    """用实际时间间隔保留观测缺口，按相邻刚度分箱比较功率。"""
    frame = pd.read_csv(DATA, parse_dates=[DATE])
    origin = frame[DATE].min()
    bins = []
    for (low, high), group in frame.groupby(EDGES, sort=True):
        group = group.dropna(subset=[VALUE])
        days = (group[DATE] - origin).dt.days.to_numpy(dtype=float)
        powers = lombscargle(
            days,
            group[VALUE].to_numpy(dtype=float),
            2 * np.pi * FREQUENCIES,
            normalize=True,
            floating_mean=True,
        )
        bins.append({
            "rigidity_low": float(low),
            "rigidity_high": float(high),
            "n_days": len(group),
            "power_27_day": float(np.max(powers)),
        })
    increases = np.diff([entry["power_27_day"] for entry in bins])
    largest = int(np.argmax(increases))
    return {
        "bins": bins,
        "max_adjacent_increase": float(increases[largest]),
        "max_adjacent_pair": [bins[largest]["rigidity_low"], bins[largest + 1]["rigidity_low"]],
    }


if __name__ == "__main__":
    print(json.dumps(compute_periodicity(), indent=2))
