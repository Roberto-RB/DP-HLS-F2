#!/usr/bin/env python3
"""HLS synthesis and RTL co-simulation runs of the UCC 2026 paper (Vitis 2025.2 unified CLI).

Run from the repository root with the Vitis Python interpreter:

    source /opt/Xilinx/2025.2/Vitis/settings64.sh
    vitis -s scripts/hls/run_hls.py --list
    vitis -s scripts/hls/run_hls.py cosim_pe32_nb1_hbm [more runs ...]
    HLS_RUNS="cosim_pe32_nb1_hbm synth_pe32_nb4_control" vitis -s scripts/hls/run_hls.py   # same, via environment

Each run writes its Vitis workspace to hls_runs/<run>/ (or --out). The cycle count is the
"Verilog" line of hls_runs/<run>/<run>/<run>/hls/sim/report/seq_align_multiple_static_cosim.rpt;
the partition control reads the BRAM_18K of the top level in .../hls/syn/report/csynth.rpt.
The parameters of each run (part, clock, sources, defines, testbench) are those used for the paper.
"""
import argparse
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
VU47P, VU9P = "xcvu47p-fsvh2892-2-e", "xcvu9p-flgb2104-2-i"
BACKEND = ["src/align.cpp", "src/pe.cpp", "src/traceback.cpp", "src/utils.cpp"]
FE_256 = "compile_configs/global_affine/design"     # upstream Global Affine front end (MAX = 256)
FE_1024 = "kernels/global_affine_1024"               # front end for MAX = 1024, N_PE = 256
ALL_STEPS = ["C_SIMULATION", "SYNTHESIS", "CO_SIMULATION"]


def run(top_src, frontend, tb, part, clock_ns, n_pe, n_b, max_len, steps=ALL_STEPS, hbm_depth=False, paper=""):
    return dict(top_src=top_src, frontend=frontend, tb=tb, part=part, clock=clock_ns, n_pe=n_pe,
                n_b=n_b, max_len=max_len, steps=steps, hbm_depth=hbm_depth, paper=paper)


RUNS = {
    # Co-simulation table, N_PE = 256, MAX_Q = MAX_R = 1024
    "cosim_pe256_nb1_original": run("src/seq_align_multiple.cpp", FE_1024, "testbench/test_csim_global_affine_1024.cpp",
                                    VU9P, "6.43", 256, 1, 1024, paper="28,722 cycles"),
    "cosim_pe256_nb16_original": run("src/seq_align_multiple.cpp", FE_1024, "testbench/test_csim_global_affine_1024.cpp",
                                     VU47P, "6.35", 256, 16, 1024, paper="311,456 cycles"),
    # Co-simulation table, N_PE = 32, MAX_Q = MAX_R = 256, 157.5 MHz
    "cosim_pe32_nb1_original": run("src/seq_align_multiple.cpp", FE_256, "testbench/test_csim_global_affine.cpp",
                                   VU47P, "6.35", 32, 1, 256, paper="8,217 cycles"),
    "cosim_pe32_nb16_original": run("src/seq_align_multiple.cpp", FE_256, "testbench/test_csim_global_affine.cpp",
                                    VU47P, "6.35", 32, 16, 256, paper="79,291 cycles"),
    "cosim_pe32_nb1_hbm": run("src/seq_align_multiple_hbm.cpp", FE_256, "testbench/test_cosim_hbm.cpp",
                              VU47P, "6.35", 32, 1, 256, hbm_depth=True, paper="4,291 cycles"),
    "cosim_pe32_nb16_hbm": run("src/seq_align_multiple_hbm.cpp", FE_256, "testbench/test_cosim_hbm.cpp",
                               VU47P, "6.35", 32, 16, 256, hbm_depth=True, paper="65,697 cycles"),
    # Partition control (Section III-B), HLS synthesis only, N_PE = 32, N_B = 4
    "synth_pe32_nb4_original": run("src/seq_align_multiple.cpp", FE_256, "testbench/test_csim_global_affine.cpp",
                                   VU47P, "6.35", 32, 4, 256, steps=["SYNTHESIS"], paper="152 RAMB18 (4 x 38)"),
    "synth_pe32_nb4_control": run("src/seq_align_multiple_ctrl.cpp", FE_256, "testbench/test_csim_global_affine.cpp",
                                  VU47P, "6.35", 32, 4, 256, steps=["SYNTHESIS"], paper="41 RAMB18"),
}


def hbm_cosim_source(src, n_b, max_len, dest):
    """Copy of the HBM top level with depth= on its three m_axi pragmas (needed by co-simulation)."""
    text = open(src).read()
    parts = text.split("offset=slave")
    assert len(parts) == 4, f"expected 3 m_axi pragmas, found {len(parts) - 1}"
    depths = [n_b * max_len, n_b * max_len, n_b * (max_len + max_len)]
    out = parts[0]
    for d, p in zip(depths, parts[1:]):
        out += f"depth={d} offset=slave" + p
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    open(dest, "w").write(out)


def execute(name, r, out_dir):
    import vitis  # available only inside `vitis -s`

    ws = os.path.join(out_dir, name)
    shutil.rmtree(ws, ignore_errors=True)
    os.makedirs(ws, exist_ok=True)
    top = os.path.join(ROOT, r["top_src"])
    if r["hbm_depth"]:
        dest = os.path.join(ws, "_src", os.path.basename(r["top_src"]))
        hbm_cosim_source(top, r["n_b"], r["max_len"], dest)
        top = dest

    fe = os.path.join(ROOT, r["frontend"])
    sources = [top] + [os.path.join(ROOT, s) for s in BACKEND] + [os.path.join(fe, "kernel_global_affine.cpp")]
    flags = " ".join([f"-I{fe}", f"-I{os.path.join(ROOT, 'include')}",
                      f"-DMAX_QUERY_LENGTH={r['max_len']}", f"-DMAX_REFERENCE_LENGTH={r['max_len']}",
                      f"-DPE_NUM={r['n_pe']}", f"-DN_BLOCKS={r['n_b']}", "-DVPP_CLI"])

    client = vitis.create_client(workspace=ws)
    comp = client.create_hls_component(name=name)
    cfg = client.get_config_file(os.path.join(ws, name, "hls_config.cfg"))
    cfg.set_value("", key="part", value=r["part"])
    cfg.add_lines("hls", ["syn.top=seq_align_multiple_static", f"clock={r['clock']}"])
    for s in sources:
        cfg.add_lines("hls", [f"syn.file={s}"])
    cfg.add_lines("hls", [f"tb.file={os.path.join(ROOT, r['tb'])}"])
    cfg.set_value("hls", key="syn.cflags", value=flags)
    cfg.set_value("hls", key="tb.cflags", value=flags)
    for step in r["steps"]:
        print(f"[{name}] {step} ...", flush=True)
        comp.run(step)
    print(f"[{name}] done (paper: {r['paper']})", flush=True)
    vitis.dispose()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", nargs="*", help="run names (see --list); 'all' runs every one")
    ap.add_argument("--list", action="store_true", help="list the runs and exit")
    ap.add_argument("--out", default=os.path.join(ROOT, "hls_runs"), help="output directory")
    a, ignored = ap.parse_known_args()
    names = [n for n in a.runs if n in RUNS or n == "all"]
    ignored += [n for n in a.runs if n not in names]
    if not names and os.environ.get("HLS_RUNS"):
        names = os.environ["HLS_RUNS"].split()
    if ignored:
        print(f"ignoring arguments: {' '.join(ignored)}", flush=True)
    if a.list or not names:
        for n, r in RUNS.items():
            print(f"{n:28s} {r['part']:22s} {r['clock']:>5s} ns  N_PE={r['n_pe']:<3d} N_B={r['n_b']:<2d} "
                  f"MAX={r['max_len']:<4d} {'+'.join(s[:5] for s in r['steps']):18s} paper: {r['paper']}")
        return
    names = list(RUNS) if names == ["all"] else names
    unknown = [n for n in names if n not in RUNS]
    if unknown:
        sys.exit(f"unknown run(s): {', '.join(unknown)}; see --list")
    for n in names:
        execute(n, RUNS[n], a.out)


if __name__ == "__main__":
    main()
