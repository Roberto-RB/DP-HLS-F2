# Pragma and connectivity configuration (Section III-A)

Two configuration problems appeared when the Global Affine kernel was ported to F2 with Vitis 2025.2. Both are fixed in the files of this repository.

## 1. Cyclic partition together with LUTRAM binding

In the HBM variant (`src/seq_align_multiple_hbm.cpp`) the per-block buffers `querys_b`, `references_b` and `tb_streams_b` were first bound to LUTRAM while keeping a cyclic `array_partition`. The combination required 628,736 RAMS64E1 primitives and overflowed the LUTs of the VU47P.

**Fix.** Remove `array_partition` from these three buffers and keep only the LUTRAM binding. They are filled and drained sequentially through `m_axi`, so they do not need parallel ports. The small per-block arrays keep a complete partition:

```c++
#pragma HLS bind_storage variable = querys_b type = ram_2p impl = lutram
#pragma HLS bind_storage variable = references_b type = ram_2p impl = lutram
#pragma HLS array_partition variable = query_lengths_b type = complete dim = 1
#pragma HLS array_partition variable = reference_lengths_b type = complete dim = 1
#pragma HLS array_partition variable = penalties_b type = complete dim = 1
#pragma HLS array_partition variable = tb_is_b type = complete dim = 1
#pragma HLS array_partition variable = tb_js_b type = complete dim = 1
#pragma HLS bind_storage variable = tb_streams_b type = ram_2p impl = lutram
```

Without the partition along the block dimension, HLS instantiates a single alignment block that processes the N_B pairs one after another (Sections III-B and V-D). The synthesis-only control `src/seq_align_multiple_ctrl.cpp` applies the same change to the upstream kernel, keeping its interface: 41 RAMB18 instead of 152 (4 × 38) at N_PE = 32, N_B = 4 (run `synth_pe32_nb4_*` in `scripts/hls/run_hls.py`).

## 2. `--connectivity.sp` must name kernel arguments

The connectivity options first named the `m_axi` bundles (`HBM0`, `HBM1`, `HBM2`), but `--connectivity.sp` takes the **kernel argument** names, so the buffers were not bound to the intended HBM pseudo-channels. For the HBM variant (`seq_align_src` containing `hbm`), `templates/Makefile.template` generates, for each kernel instance `i` (0 to N_K − 1):

```make
--connectivity.sp seq_align_multiple_static_{i+1}.querys:HBM[6i]
--connectivity.sp seq_align_multiple_static_{i+1}.references:HBM[6i+1]
--connectivity.sp seq_align_multiple_static_{i+1}.tb_streams:HBM[6i+2:6i+5]
```

so each of the N_K kernels uses its own HBM pseudo-channels. For the Original kernel the template emits no `--connectivity.sp`, as in upstream DP-HLS; its single `m_axi` bundle (`gmem`) is mapped by the link to HBM[0].

The upstream kernel top level `src/seq_align_multiple.cpp` is unchanged.
