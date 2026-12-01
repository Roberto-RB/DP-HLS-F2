#!/usr/bin/env python3
"""Check the numbers reported in the UCC 2026 paper.

1. Internal consistency of data/paper_values.csv (formulas of the paper).
2. Optionally, agreement between the paper and values extracted from the
   build reports (--results data/results.csv, same columns as paper_values.csv;
   the 'item' column is ignored when matching).

Only the Python standard library is used.
Exit status: 0 if every check passes, 1 otherwise.
"""
import argparse
import csv
import sys
from collections import defaultdict
from pathlib import Path

KEY = ("variant", "n_pe", "n_b", "n_k", "max_q", "max_r")


def load(path):
    with open(path, newline="") as f:
        return [r for r in csv.DictReader(f)]


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def close(a, b, rel):
    return abs(a - b) <= rel * max(abs(a), abs(b), 1e-12)


class Report:
    def __init__(self):
        self.ok = self.bad = 0

    def check(self, label, paper, calc, rel, name="calc"):
        good = close(paper, calc, rel)
        self.ok += good
        self.bad += not good
        mark = "ok  " if good else "FAIL"
        diff = (calc - paper) / paper * 100 if paper else float("nan")
        print(f"  [{mark}] {label}: paper={paper:g}  {name}={calc:.6g}  ({diff:+.2f}%)")


def consistency(rows, rep, rel):
    by_cfg = defaultdict(dict)  # (item, key...) -> {metric: value}
    for r in rows:
        v = num(r["value"])
        if v is not None:
            by_cfg[(r["item"],) + tuple(r[k] for k in KEY)][r["metric"]] = v

    print("\n# GCUPS_peak = N_PE x N_K x Fmax(MHz) / 1000")
    for cfg, m in by_cfg.items():
        if "fmax" in m and "gcups_peak" in m:
            n_pe, n_k = float(cfg[2]), float(cfg[4])
            rep.check(f"{cfg[0]} {cfg[1]} N_PE={cfg[2]} N_B={cfg[3]} N_K={cfg[4]}",
                      m["gcups_peak"], n_pe * n_k * m["fmax"] / 1000, rel)

    print("\n# GCUPS/W = GCUPS_peak / power")
    for cfg, m in by_cfg.items():
        if "gcups_per_w" in m and "gcups_peak" in m and "power" in m:
            rep.check(f"{cfg[0]} {cfg[1]} N_B={cfg[3]} N_K={cfg[4]} MAX_Q={cfg[5]}",
                      m["gcups_per_w"], m["gcups_peak"] / m["power"], rel)

    print("\n# GCUPS_system = N_K x N_B x MAX_Q x MAX_R x Fmax / (cycles x 1e9)")
    for cfg, m in by_cfg.items():
        if {"cycles", "fmax_used", "gcups_system"} <= m.keys():
            n_b, n_k, q, r = (float(cfg[i]) for i in (3, 4, 5, 6))
            calc = n_k * n_b * q * r * m["fmax_used"] * 1e6 / (m["cycles"] * 1e9)
            rep.check(f"cosim {cfg[1]} N_PE={cfg[2]} N_B={cfg[3]}", m["gcups_system"], calc, rel)

    print("\n# GPU efficiency ratios = (F2 N_K=4 GCUPS/W) / (GPU GCUPS / GPU W)")
    f2 = next((m for c, m in by_cfg.items()
               if c[0] == "energy" and c[4] == "4" and "gcups_per_w" in m), None)
    for gpu in ("t4", "a10g"):
        g = next((m for c, m in by_cfg.items() if c[0] == "gpu" and c[1] == gpu), None)
        ratio = next((m for c, m in by_cfg.items() if c[0] == "gpu" and c[1] == f"ratio_{gpu}"), None)
        if f2 and g and ratio:
            rep.check(f"F2/{gpu.upper()} GCUPS/W", ratio["gcups_per_w_ratio"],
                      f2["gcups_per_w"] / (g["gcups"] / g["power"]), rel)

    print("\n# Same value reported in two tables")
    seen = defaultdict(set)
    for cfg, m in by_cfg.items():
        for metric, v in m.items():
            seen[cfg[1:] + (metric,)].add((cfg[0], v))
    for k, vals in seen.items():
        if len({v for _, v in vals}) > 1:
            rep.bad += 1
            print(f"  [FAIL] {k}: {sorted(vals)}")


def rounds_to(paper_str, value):
    """True if value, rounded to the decimals printed in the paper, equals the paper value."""
    dec = len(paper_str.split(".")[1]) if "." in paper_str else 0
    return abs(value - float(paper_str)) <= 0.5 * 10 ** (-dec) + 1e-9


def against_results(paper, results, rep, rel):
    print("\n# Paper vs. extracted results (report value rounded to the paper's printed decimals)")
    res = {tuple(r[k] for k in KEY) + (r["metric"],): r for r in results
           if not r.get("paper_item", "").startswith("not in paper")}
    missing = []
    for p in paper:
        k = tuple(p[x] for x in KEY) + (p["metric"],)
        pv = num(p["value"])
        if k not in res:
            if p["metric"] in ("fmax_used", "gcups_system") or p["value"] == "assumed_fail":
                continue  # inputs/outputs of the formulas checked above, or a point that was not built
            missing.append(f"{p['item']} {' '.join(k)}")
            continue
        rv = num(res[k]["value"])
        label = f"{p['item']} {' '.join(k)}"
        if pv is None or rv is None:
            same = p["value"] == res[k]["value"]
            rep.ok += same
            rep.bad += not same
            print(f"  [{'ok  ' if same else 'FAIL'}] {label}: paper={p['value']} results={res[k]['value']}")
        else:
            good = rounds_to(p["value"], rv)
            rep.ok += good
            rep.bad += not good
            print(f"  [{'ok  ' if good else 'FAIL'}] {label}: paper={p['value']}  results={res[k]['value']}")
    print(f"\n  {len(missing)} paper value(s) without a matching row in the results file:")
    for x in missing:
        print("    - " + x)


def main():
    here = Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--paper", default=here / "data" / "paper_values.csv")
    ap.add_argument("--results", help="CSV extracted from the build reports")
    ap.add_argument("--rel", type=float, default=0.01,
                    help="tolerance for the paper's own formulas (default 0.01: the paper rounds inputs)")
    a = ap.parse_args()

    paper = load(a.paper)
    rep = Report()
    consistency(paper, rep, a.rel)
    if a.results:
        against_results(paper, load(a.results), rep, a.rel)
    print(f"\n{rep.ok} passed, {rep.bad} failed")
    sys.exit(1 if rep.bad else 0)


if __name__ == "__main__":
    main()
