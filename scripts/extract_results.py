#!/usr/bin/env python3
"""Extract the paper's values from the text reports in data/reports into data/results.csv.

Inputs (all text; *.gz is read transparently):
  data/reports/MANIFEST.csv            one row per report directory or file, with its parameters
  <build>/v++_seq_align_kernel.link.log   Fmax (AUTO-FREQ-SCALING-04 on clk_extra_c0_out) or UTLZ-1 failure
  <build>/impl_1_kernel_util_routed.rpt   LUT / BRAM utilization of the kernels (% of the user budget)
  <build>/impl_1_hw_bb_locked_timing_summary_routed.rpt   WNS / TNS
  power/power_*.rpt                     Total On-Chip Power and the HBM component
  cosim_*/cosim.rpt, cosim_*/hls_data.json   cycle count, and the variant checked from the m_axi bundles
  synth_*/csynth.rpt                    RAMB18 (BRAM_18K) of the top level (partition control)

Only the Python standard library is used.
"""
import argparse
import csv
import gzip
import json
import re
import sys
from pathlib import Path

COLS = ["item", "variant", "n_pe", "n_b", "n_k", "max_q", "max_r", "metric", "value", "unit",
        "build_dir", "build_date", "report_file", "paper_item", "note"]


def read(path):
    p = Path(path)
    if not p.exists() and Path(str(p) + ".gz").exists():
        p = Path(str(p) + ".gz")
    if not p.exists():
        return None
    opener = gzip.open if p.suffix == ".gz" else open
    with opener(p, "rt", errors="replace") as f:
        return f.read()


def report_date(text):
    m = re.search(r"\| Date\s+:\s+\w+ (\w+ +\d+ [\d:]+ \d{4})", text or "")
    return m.group(1) if m else ""


def link_rows(m, d):
    rows, warn = [], []
    log = read(d / "v++_seq_align_kernel.link.log")
    if log is None:
        return rows, [f"{m['dir']}: link log missing"]
    f = re.search(r"clk_extra_c0_out has an original frequency equal to [\d.]+ MHz\. "
                  r"The frequency has been automatically changed to ([\d.]+) MHz", log)
    base = {k: m[k] for k in ("variant", "n_pe", "n_b", "n_k", "max_q", "max_r")}
    base.update(item="link", build_dir=m["dir"], build_date="")
    if f:
        fmax = float(f.group(1))
        rows.append(dict(base, metric="fmax", value=f.group(1), unit="MHz", report_file="v++_seq_align_kernel.link.log",
                         note="AUTO-FREQ-SCALING-04"))
        rows.append(dict(base, metric="gcups_peak", value=f"{int(m['n_pe']) * int(m['n_k']) * fmax / 1000:.4f}",
                         unit="GCUPS", report_file="v++_seq_align_kernel.link.log", note="derived: N_PE x N_K x Fmax"))
    else:
        u = re.search(r"UTLZ-1\] Resource utilization: (.+?) over-utilized in Top Level Design.*?requires (\d+) of such "
                      r"cell types but only (\d+) compatible sites", log)
        note = f"UTLZ-1: {u.group(1)} ({u.group(2)} required, {u.group(3)} available)" if u else "implementation failed"
        rows.append(dict(base, metric="status", value="fail", unit="", report_file="v++_seq_align_kernel.link.log", note=note))
    util = read(d / "impl_1_kernel_util_routed.rpt")
    if util:
        r = re.search(r"\|\s+Used Resources\s+\|\s*\d+ \[\s*([\d.]+)%\]\s*\|[^|]*\|[^|]*\|\s*\d+ \[\s*([\d.]+)%\]", util)
        if r:
            for metric, v in (("lut_pct", r.group(1)), ("bram_pct", r.group(2))):
                rows.append(dict(base, metric=metric, value=v, unit="%", build_date=report_date(util),
                                 report_file="impl_1_kernel_util_routed.rpt", note="% of the user budget"))
    tim = read(d / "impl_1_hw_bb_locked_timing_summary_routed.rpt")
    if tim:
        t = re.search(r"Design Timing Summary.*?WNS\(ns\).*?\n\s*-+.*?\n\s*(-?[\d.]+)\s+(-?[\d.]+)", tim, re.S)
        if t:
            rows.append(dict(base, metric="wns_300mhz", value=t.group(1), unit="ns", build_date=report_date(tim),
                             report_file="impl_1_hw_bb_locked_timing_summary_routed.rpt",
                             note="slack against the platform's 300 MHz kernel clock"))
    return rows, warn


def power_rows(m, p, fmax_of):
    text = read(p)
    if text is None:
        return [], [f"{m['dir']}: power report missing"]
    tot = float(re.search(r"Total On-Chip Power \(W\)\s+\|\s+([\d.]+)", text).group(1))
    hbm = re.search(r"\n\| HBM\s+\|\s+([\d.]+)", text)
    base = {k: m[k] for k in ("variant", "n_pe", "n_b", "n_k", "max_q", "max_r")}
    base.update(item="power", build_dir=m["dir"], build_date=report_date(text), report_file=Path(m["dir"]).name)
    rows = [dict(base, metric="power", value=f"{tot:.3f}", unit="W", note="report_power, vector-less")]
    if hbm:
        rows.append(dict(base, metric="hbm_power_pct", value=f"{float(hbm.group(1)) / tot * 100:.2f}", unit="%",
                         note="HBM component / total on-chip power"))
    key = tuple(m[k] for k in ("variant", "n_b", "n_k", "max_q"))
    if key in fmax_of:
        g = int(m["n_pe"]) * int(m["n_k"]) * fmax_of[key] / 1000
        rows.append(dict(base, metric="gcups_per_w", value=f"{g / tot:.4f}", unit="GCUPS/W", note="derived: GCUPS_peak / power"))
    return rows, []


def cosim_rows(m, d):
    text = read(d / "cosim.rpt")
    if text is None:
        return [], [f"{m['dir']}: cosim report missing"]
    c = re.search(r"\|\s+Verilog\|\s+(\w+)\|\s+(\d+)\|", text)
    warn = []
    hd = read(d / "hls_data.json")
    if hd:
        bundles = set(re.findall(r'"interface":\s*"([^"]+)"', json.dumps(json.loads(hd).get("Args", {}))))
        found = "hbm" if any("HBM" in b for b in bundles) else "original"
        if found != m["variant"]:
            warn.append(f"{m['dir']}: manifest says {m['variant']}, m_axi bundles say {found}")
    base = {k: m[k] for k in ("variant", "n_pe", "n_b", "n_k", "max_q", "max_r")}
    return [dict(base, item="cosim", metric="cycles", value=c.group(2), unit="cycles", build_dir=m["dir"],
                 build_date=report_date(text), report_file="cosim.rpt", note=f"Verilog {c.group(1)}; {m['note']}".rstrip("; "))], warn


def synth_rows(m, d):
    text = read(d / "csynth.rpt")
    if text is None:
        return [], [f"{m['dir']}: csynth report missing"]
    b = re.search(r"\|\+ seq_align_multiple_static\s+\|(?:[^|]*\|){9}\s*(\d+)", text)
    if not b:
        return [], [f"{m['dir']}: BRAM_18K of the top level not found"]
    base = {k: m[k] for k in ("variant", "n_pe", "n_b", "n_k", "max_q", "max_r")}
    return [dict(base, item="synth", metric="ramb18", value=b.group(1), unit="RAMB18", build_dir=m["dir"],
                 build_date=report_date(text), report_file="csynth.rpt", note=m["note"])], []


def main():
    root = Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--reports", default=root / "data" / "reports", type=Path)
    ap.add_argument("--out", default=root / "data" / "results.csv", type=Path)
    a = ap.parse_args()
    manifest = list(csv.DictReader(open(a.reports / "MANIFEST.csv", newline="")))
    rows, warns = [], []
    for m in (x for x in manifest if x["kind"] == "link"):
        r, w = link_rows(m, a.reports / m["dir"]); rows += r; warns += w
    fmax_of = {tuple(r[k] for k in ("variant", "n_b", "n_k", "max_q")): float(r["value"])
               for r in rows if r["metric"] == "fmax"}
    for m in manifest:
        if m["kind"] == "power":
            r, w = power_rows(m, a.reports / m["dir"], fmax_of); rows += r; warns += w
        elif m["kind"] == "cosim":
            r, w = cosim_rows(m, a.reports / m["dir"]); rows += r; warns += w
        elif m["kind"] == "synth":
            r, w = synth_rows(m, a.reports / m["dir"]); rows += r; warns += w
    pitem = {m["dir"]: m["paper_item"] for m in manifest}
    for r in rows:
        r["paper_item"] = pitem.get(r["build_dir"], "")
    with open(a.out, "w", newline="") as f:
        w = csv.DictWriter(f, COLS); w.writeheader(); w.writerows(rows)
    print(f"{len(rows)} values written to {a.out}")
    for w in warns:
        print("WARNING:", w, file=sys.stderr)


if __name__ == "__main__":
    main()
