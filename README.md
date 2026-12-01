# DP-HLS-F2: Global Affine on AWS EC2 F2 (VU47P, HBM2)

Artifacts for the UCC 2026 paper:

> R. Chura Chambi, C. Boeres and V. E. F. Rebello, "Porting a High-Level Synthesis Dynamic Programming Framework to HBM-Enabled Cloud FPGAs: An Early Study on AWS EC2 F2," in *Proc. UCC 2026*.

This repository is a fork of [DP-HLS](https://github.com/TurakhiaLab/DP-HLS) (Turakhia Lab, MIT License) at commit `e9af2a4`. It adds the port of the **Global Affine** kernel from AWS EC2 F1 (VU9P, DDR4) to AWS EC2 F2 (VU47P, HBM2 + DDR4): an HBM variant of the kernel top level, F2 build scripts, and the configurations and scripts that produce the paper's tables. Everything else is upstream DP-HLS; see the upstream [README](https://github.com/TurakhiaLab/DP-HLS#readme) for the framework itself.

The tag `ucc2026-camera-ready` marks the state that matches the paper.

## What was added

| Path | Content |
|---|---|
| `src/seq_align_multiple_hbm.cpp`, `include/seq_align_multiple_hbm.h` | **HBM variant**: query, reference and traceback buffers on `m_axi` bundles `HBM0`, `HBM1`, `HBM2`, staged on chip in unpartitioned LUTRAM |
| `src/seq_align_multiple_ctrl.cpp` | Synthesis-only **partition control** (Section III-B): upstream top level with the three per-block buffers bound to LUTRAM instead of completely partitioned |
| `src/hosts/host_ocl_global_hbm.cpp` | Host program for the HBM variant |
| `kernels/global_affine_1024/` | Global Affine front end for MAX_Q = MAX_R = 1024 |
| `templates/Makefile.template` | Selectable top-level source (`seq_align_src`); for the HBM variant, one `--connectivity.sp` set per kernel instance (`HBM[6i]`, `HBM[6i+1]`, `HBM[6i+2:6i+5]`) |
| `py-hls/parallel_compile_f2.py` | Build driver for F2 / Vitis 2025.2 (adapted from `py-hls/parallel_compile.py`) |
| `compile_configs/f2_ucc2026/` | Build configurations of Table I, Table II and the energy table |
| `scripts/hls/run_hls.py` | HLS synthesis and RTL co-simulation runs (co-simulation tables, partition control) |
| `scripts/power_report.tcl` | Vector-less `report_power` on routed builds (energy table) |
| `testbench/test_csim_global_affine_1024.cpp`, `testbench/test_cosim_hbm.cpp` | Testbenches for MAX = 1024 and for the HBM variant |
| `data/` | The paper's numbers (`paper_values.csv`), the reference text reports of every build and run used in the paper (`reports/`), and the values extracted from them (`results.csv`) |
| `scripts/extract_results.py`, `scripts/check_paper.py` | Extract values from reports; check them against the paper |
| `docs/REPRODUCING.md` | How to reproduce each table |
| `docs/PRAGMAS.md` | The pragma and connectivity fixes of Section III-A |

`CMakeLists.txt` gains the C-simulation target `test_csim_global_affine_1024` and the Vitis 2025.2 paths.

## Paper results and how they are produced

| Paper item | Configuration or run | Tool |
|---|---|---|
| Table I (Original) and energy table rows "original" | `compile_configs/f2_ucc2026/table1_original.json` (N_B = 1, 2, 4, 8, 16) | `py-hls/parallel_compile_f2.py` |
| Table I (HBM variant) and energy table rows N_B = 8, 16, 32 | `compile_configs/f2_ucc2026/table1_hbm.json` (N_B = 1, 4, 8, 16, 32) | same |
| Table II (N_K = 4) | `compile_configs/f2_ucc2026/table2_hbm_nk4.json` | same |
| Energy table, MAX_Q = 2048 | `compile_configs/f2_ucc2026/energy_hbm_maxq2048.json` | same |
| Energy table (power, HBM share) | routed builds above | `scripts/power_report.tcl` |
| Co-simulation tables | runs `cosim_*` | `scripts/hls/run_hls.py` |
| Partition control (41 vs. 152 RAMB18) | runs `synth_pe32_nb4_*` | `scripts/hls/run_hls.py` |

`python3 scripts/check_paper.py --results data/results.csv` confirms 95 numbers of the paper against the reference reports (Fmax, failures, LUT/BRAM utilization, power, HBM share of power, GCUPS, GCUPS/W, co-simulation cycles, RAMB18).

Metrics: `GCUPS_peak = N_PE × N_K × Fmax / 10^9` (an upper bound from the clock frequency); `GCUPS_system = N_K × N_B × MAX_Q × MAX_R × Fmax / (cycles × 10^9)` (cycles from RTL co-simulation).

## Requirements

- Vitis/Vivado **2025.2** with the AWS F2 HDK and platform `xilinx_aws-vu47p-f2_202420_2` (the paper's builds ran on Rocky Linux 8.10 with Vitis 2025.2 on an AWS `r8a.2xlarge`: 8 vCPU, 64 GiB).
- Python 3 with `jinja2`; CMake and g++ for C simulation.
- An F2 instance is **not** needed: all tables come from HLS synthesis, implementation (`v++ --link`), `report_power` and RTL co-simulation.

## Not included

- **Hardware validation** (Section V-C: N_PE = 32, N_B = 1, DDR4, HDK flow, 200 MHz). The HDK design is not in this repository yet.
- **GPU baseline** (Section V-G).
- **DDR[0] link control** (Section V-A): only its reports are included, in `data/reports/ddr0_control/`, as evidence; the script that re-linked the `.xo` to DDR[0] was not kept.

## Notes on the camera-ready

- Table I, N_B = 16 (Original), "FAIL (BRAM overflow)": the link fails with LUT-as-distributed-RAM over-utilization (699,146 required, 600,536 available). The BRAM failure is the one at N_B = 8 (4,024 RAMB18-equivalent required, 3,288 available in the Custom Logic region).
- Abstract and Section V-A, "fails to synthesize": HLS synthesis succeeds; both failures are DRC `UTLZ-1` errors at implementation.
- Section V-A, DDR[0] control, "differs by only 2–5 MHz": the measured differences are 2.5 MHz (N_B = 1) and 5.7 MHz (N_B = 4).
- Section V-A, "1,052 post place-and-route tiles at N_B = 4 vs. 288": the kernel utilization reports give 1,048 vs. 286 RAMB36 tiles (1,067.5 vs. 305.5 for the whole device).
- Section IV-A, "VU447P": the device is the VU47P.
- Section V-E, "Vitis HLS 2020.2" for the original DP-HLS toolchain: DP-HLS states Vitis 2021.2.
- Section VIII, "Reproduction requires an AWS EC2 F2 instance": only hardware runs do (see Requirements).
- Power values are vector-less `report_power` estimates (confidence level Low), not measurements.
- "Original" means the upstream kernel structure. In Table I it is also linked to HBM[0] (one `m_axi` bundle, `gmem`); its power reports are named `power_ddr4_*.rpt` for historical reasons.

## License

MIT, as DP-HLS: Copyright (c) 2024 Turakhia Lab for the original code (see [LICENSE](LICENSE)); the files listed above are additions or modifications by the paper's authors, released under the same license.
