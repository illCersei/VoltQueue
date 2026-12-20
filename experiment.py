"""Повторяемая серия испытаний. Вывод — CSV в стандартный поток."""
import csv
import sys
from planner import Settings, compare, generate

if __name__ == "__main__":
    writer = csv.writer(sys.stdout)
    writer.writerow(["gap", "seed", "sleep", "wait_limit", "active", "base_kwh",
                     "best_kwh", "saving_pct", "base_min", "best_min",
                     "base_wait", "best_wait", "max_wait", "util_pct"])
    for gap in (12, 6, 2, 0):
        for seed in range(42, 72):
            jobs = generate(120, gap, seed)
            for sleep, limit in [(5, 5), (5, 0), (5, 15), (20, 5), (49.8, 5)]:
                result = compare(jobs, Settings(sleep=sleep, wait=limit))
                a, b = result["base"], result["best"]
                writer.writerow([gap, seed, sleep, limit, b["active"], a["energy"],
                                 b["energy"], result["saving"], a["minutes"],
                                 b["minutes"], a["wait"], b["wait"], b["worst"], b["usage"]])
