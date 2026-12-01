# Reproducing the results of the UCC 2026 paper

All commands run from the repository root, on a Linux machine with Vitis/Vivado 2025.2, XRT and the AWS F2 HDK (platform `xilinx_aws-vu47p-f2_202420_2`). No F2 instance is needed.

```bash
git clone https://github.com/Roberto-RB/DP-HLS-F2.git
cd DP-HLS-F2
git checkout ucc2026-camera-ready
source /opt/Xilinx/2025.2/Vitis/settings64.sh
pip install jinja2          # if not installed
```

The reference reports of every build and run used in the paper are in `data/reports/` (listed in `data/reports/MANIFEST.csv`). To compare your own results, copy your reports there with the same file names and run:

```bash
python3 scripts/extract_results.py                       # writes data/results.csv
python3 scripts/check_paper.py --results data/results.csv
```

A value matches when the report value, rounded to the decimals printed in the paper, equals the paper value.

---

## 1. Partition control (Section III-B) — minutes

HLS synthesis of the Original kernel and of the control (same interface, buffers in LUTRAM instead of completely partitioned), N_PE = 32, N_B = 4:

```bash
vitis -s scripts/hls/run_hls.py synth_pe32_nb4_original synth_pe32_nb4_control
```

Read the `BRAM_18K` column of the top level (`seq_align_multiple_static`) in the synthesis reports. Paper: **152** (Original, 4 × 38) and **41** (control).

```bash
find hls_runs -path '*/hls/syn/report/csynth.rpt' -not -path '*/impl/*' -exec grep -H '|+ seq_align_multiple_static ' {} \;
```

Each run takes about one minute.

If your `vitis` does not pass arguments to the script, give the runs through the environment:
`HLS_RUNS="synth_pe32_nb4_original synth_pe32_nb4_control" vitis -s scripts/hls/run_hls.py`.
`python3 scripts/hls/run_hls.py --list` lists all runs with their parameters.

## 2. RTL co-simulation tables (Section V-D) — hours

```bash
vitis -s scripts/hls/run_hls.py cosim_pe32_nb1_original cosim_pe32_nb16_original cosim_pe32_nb1_hbm cosim_pe32_nb16_hbm
vitis -s scripts/hls/run_hls.py cosim_pe256_nb1_original cosim_pe256_nb16_original
```

Each run does C simulation, synthesis and co-simulation (xsim). Read the `Verilog` line ("Total Execution Time") of `hls_runs/<run>/<run>/<run>/hls/sim/report/seq_align_multiple_static_cosim.rpt`.

| Run | Part / clock | Paper (cycles) |
|---|---|---|
| `cosim_pe256_nb1_original` | xcvu9p / 6.43 ns | 28,722 |
| `cosim_pe256_nb16_original` (16 replicated blocks) | xcvu47p / 6.35 ns | 311,456 |
| `cosim_pe32_nb1_original` | xcvu47p / 6.35 ns | 8,217 |
| `cosim_pe32_nb16_original` | xcvu47p / 6.35 ns | 79,291 |
| `cosim_pe32_nb1_hbm` | xcvu47p / 6.35 ns | 4,291 |
| `cosim_pe32_nb16_hbm` | xcvu47p / 6.35 ns | 65,697 |

`GCUPS_system` is then computed with the Fmax given in the paper (155.5 MHz for the first row, 157.5 MHz for the others). The HBM runs co-simulate a copy of `src/seq_align_multiple_hbm.cpp` with `depth=` added to its `m_axi` pragmas, as co-simulation requires. Co-simulation uses an ideal memory model: it does not distinguish HBM from DDR4.

## 3. Table I, Table II and the energy table — hours per build

```bash
python3 py-hls/parallel_compile_f2.py --config compile_configs/f2_ucc2026/table1_original.json --compile True --all True --num_workers 1
python3 py-hls/parallel_compile_f2.py --config compile_configs/f2_ucc2026/table1_hbm.json      --compile True --all True --num_workers 1
python3 py-hls/parallel_compile_f2.py --config compile_configs/f2_ucc2026/table2_hbm_nk4.json  --compile True --all True --num_workers 1
python3 py-hls/parallel_compile_f2.py --config compile_configs/f2_ucc2026/energy_hbm_maxq2048.json --compile True --all True --num_workers 1
```

Each configuration builds one directory per point, `builds/<name>/<name>_<MAX_Q>_<MAX_R>_<N_PE>_<N_K>_<N_B>`, with HLS synthesis and `v++ --link` (place and route). To build a single point, reduce the `blocks` list in a copy of the configuration. Observed cost on an `r8a.2xlarge`: about 45 minutes for the N_B = 1 link, up to several hours for larger points; 10–15 GB of memory and 1–6 GB of disk per build. `--compile False` only writes the Makefiles.

Where to read the values:

| Value | File in the build directory |
|---|---|
| Fmax | `v++_seq_align_kernel.link.log`: `AUTO-FREQ-SCALING-04` for the kernel clock `clk_extra_c0_out` (the platform requests 300 MHz and lowers it until timing is met) |
| Failure | `UTLZ-1` error in the same log |
| LUT and BRAM % | `report/link/imp/impl_1_kernel_util_routed.rpt`, row "Used Resources" |

Expected (N_PE = 256, MAX_Q = MAX_R = 1024, N_K = 1):

| N_B | Original Fmax (MHz) | HBM variant Fmax (MHz) |
|---|---|---|
| 1 | 155.5 | 155.1 |
| 2 | 135.0 | — |
| 4 | 118.8 | 157.8 |
| 8 | fails: RAMB18/36 over-utilized | 154.9 |
| 16 | fails: LUT as distributed RAM over-utilized | 157.5 |
| 32 | not built | 147.7 |

Table II: N_K = 4, N_B = 16 → 126.9 MHz. Energy table: MAX_Q = MAX_R = 2048, N_B = 16 → 85.3 MHz.

Re-linking the same `.xo` with the same options reproduced Fmax and slack exactly (`data/reports/ddr0_control/nb1_ctrl`).

### Power

```bash
vivado -mode batch -source scripts/power_report.tcl -tclargs power builds/global_affine_1024_hbm/global_affine_1024_hbm_1024_1024_256_1_16
```

Any number of build directories can follow the output directory. The script runs `report_power` on `link/int/routed.dcp` without switching activity (vector-less). Read "Total On-Chip Power (W)"; the HBM share in the energy table is the "HBM" row of "On-Chip Components" divided by the total.

## 4. C simulation (functional check) — minutes

```bash
mkdir -p build && cd build
cmake .. && make test_csim_global_affine_1024
./test_csim_global_affine_1024
```
