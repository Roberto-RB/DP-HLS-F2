"""
parallel_compile_f2.py
======================
Build driver for DP-HLS kernels on AWS EC2 F2 (Vitis 2025.2, AWS F2 HDK, Rocky Linux).
Adapted from DP-HLS's py-hls/parallel_compile.py (AWS F1, Vitis 2021.x), with the same
command-line interface.

For each combination of (MAX_Q, MAX_R) x N_PE x N_B x N_K in the JSON configuration, the
script renders templates/Makefile.template into
    <output_path>/<output_name>_<MAX_Q>_<MAX_R>_<N_PE>_<N_K>_<N_B>/Makefile
and, with --compile True, runs `make` there.

Changes with respect to the F1 script
-------------------------------------
  1. aws-fpga is cloned from the `f2` branch.
  2. /opt/xilinx/xrt/setup.sh is sourced before vitis_setup.sh.
  3. PLATFORM=$SHELL_EMU_VERSION (F1 used DEVICE=$AWS_PLATFORM).
  4. The Vitis environment is captured once per worker (bash `export -p`) and `make` runs with
     subprocess.run(), which blocks until the build ends. The F1 script wrote to the stdin of a
     persistent shell and called communicate(), which returned before `make` finished.
  5. vitis_setup.sh on the f2 branch derives AWS_FPGA_REPO_DIR from the working directory, so it
     is sourced with cwd set to the aws-fpga clone.
  6. The design file used as the kernel top level is selectable with "seq_align_src"
     (default: seq_align_multiple.cpp; HBM variant: seq_align_multiple_hbm.cpp).
  7. Relative paths in the configuration are resolved against the repository root.

Usage (from the repository root):
  python3 py-hls/parallel_compile_f2.py \\
      --config compile_configs/f2_ucc2026/table1_hbm.json \\
      --compile True --all True --num_workers 1

Do not use --num_workers > 1 with TARGET=sw_emu or hw_emu.
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import argparse
import shutil
import subprocess
import sys
from multiprocessing import Lock

import jinja2

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    level=logging.INFO,
)

lock = Lock()

AWS_FPGA_REPO    = "https://github.com/aws/aws-fpga.git"
AWS_FPGA_BRANCH  = "f2"
XRT_SETUP_SCRIPT = "/opt/xilinx/xrt/setup.sh"
REPO_ROOT        = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _str_to_bool(value: str) -> bool:
    return str(value).strip().lower() in ("true", "1", "yes", "on")


def _write_log(folder: str, filename: str, content: str) -> None:
    with open(os.path.join(folder, filename), "w") as fh:
        fh.write(content)


def _resolve(path: str, base: str) -> str:
    """Absolute paths are kept; relative paths are taken from `base`."""
    return path if os.path.isabs(path) else os.path.normpath(os.path.join(base, path))


def _check_xrt() -> None:
    if not os.path.isfile(XRT_SETUP_SCRIPT):
        logging.warning(
            "XRT not found at '%s'. Ignore this if XRT is already on PATH; "
            "otherwise install it (sudo dnf install xrt).",
            XRT_SETUP_SCRIPT,
        )
    else:
        logging.info("XRT found: %s", XRT_SETUP_SCRIPT)


def _clone_aws_fpga(output_folder: str) -> str:
    """Shallow clone of aws-fpga (branch f2); reused if already present."""
    aws_fpga_root = os.path.join(output_folder, "aws-fpga")
    if os.path.isdir(aws_fpga_root):
        logging.info("[clone] aws-fpga already present, reusing it.")
        return aws_fpga_root

    logging.info("[clone] Cloning %s (branch=%s) ...", AWS_FPGA_REPO, AWS_FPGA_BRANCH)
    result = subprocess.run(
        ["git", "clone", "--branch", AWS_FPGA_BRANCH, "--depth", "1",
         AWS_FPGA_REPO, "aws-fpga"],
        cwd=output_folder, capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git clone failed:\n{result.stderr}")

    logging.info("[clone] Done: '%s'.", aws_fpga_root)
    return aws_fpga_root


# ---------------------------------------------------------------------------
# Vitis environment
# ---------------------------------------------------------------------------

def _source_vitis_env(vitis_setup_path: str, output_folder: str) -> dict:
    """
    Source XRT and vitis_setup.sh in a bash subshell and return the resulting
    environment as a dictionary.

    vitis_setup.sh on the f2 branch ignores a predefined AWS_FPGA_REPO_DIR and sets it
    by walking up from the working directory until it finds the aws-fpga repository.
    Run from a build directory inside DP-HLS, it would take DP-HLS as the root and fail
    to find sdk_setup.sh. The script is therefore run with cwd set to the aws-fpga clone.
    """
    aws_fpga_root = os.path.dirname(vitis_setup_path)

    script = f"""#!/bin/bash
# XRT first (required on F2)
{"source " + XRT_SETUP_SCRIPT if os.path.isfile(XRT_SETUP_SCRIPT) else "# XRT not found"}

# Clear variables left by earlier sessions that could mislead vitis_setup.sh
unset AWS_FPGA_MGMT_TOOLS_PATH
unset SDACCEL_DIR

# vitis_setup.sh sets AWS_FPGA_REPO_DIR from the working directory (the aws-fpga clone)
source {vitis_setup_path}

# Print the whole environment for Python to capture
export -p
"""

    script_path = os.path.join(output_folder, "_vitis_env.sh")
    with open(script_path, "w") as fh:
        fh.write(script)
    os.chmod(script_path, 0o755)

    result = subprocess.run(
        ["/bin/bash", script_path],
        capture_output=True,
        text=True,
        cwd=aws_fpga_root,
    )

    _write_log(output_folder, "vitis_init_output.log", result.stdout)
    _write_log(output_folder, "vitis_init_error.log",  result.stderr)

    if result.returncode != 0:
        logging.warning(
            "vitis_setup.sh returned %d; see vitis_init_error.log", result.returncode,
        )

    # Parse `export -p` output: declare -x VAR="value"  or  declare -x VAR
    env = os.environ.copy()
    for line in result.stdout.splitlines():
        line = line.strip()
        if line.startswith("declare -x "):
            line = line[len("declare -x "):]
            if "=" in line:
                key, _, val = line.partition("=")
                val = val.strip('"').replace('\\"', '"')
                env[key] = val

    try:
        os.remove(script_path)
    except OSError:
        pass

    return env


# ---------------------------------------------------------------------------
# Build of one configuration (one worker)
# ---------------------------------------------------------------------------

def run_command(cmd: str, output_folder: str) -> str:
    """
      1. Clone aws-fpga (branch f2).
      2. [lock] Source XRT + vitis_setup.sh and capture the environment.
      3. Run `make` with that environment; blocks until the build ends.
      4. Save the logs.
      5. Remove the aws-fpga clone.
    """
    configuration = os.path.basename(output_folder)
    os.makedirs(output_folder, exist_ok=True)

    try:
        aws_fpga_root = _clone_aws_fpga(output_folder)
    except RuntimeError as exc:
        return f"[CLONE ERROR] {configuration}: {exc}"

    vitis_setup_path = os.path.join(aws_fpga_root, "vitis_setup.sh")

    with lock:
        logging.info("[%s] Capturing the Vitis environment ...", configuration)
        vitis_env = _source_vitis_env(vitis_setup_path, output_folder)
        vitis_env["XILINX_XRT"] = "/opt/xilinx/xrt"
        logging.info(
            "[%s] Environment captured.\n"
            "  AWS_FPGA_REPO_DIR = %s\n"
            "  SHELL_EMU_VERSION = %s\n"
            "  XILINX_VITIS      = %s",
            configuration,
            vitis_env.get("AWS_FPGA_REPO_DIR", "NOT SET <- PROBLEM"),
            vitis_env.get("SHELL_EMU_VERSION", "NOT SET <- PROBLEM"),
            vitis_env.get("XILINX_VITIS",      "NOT SET"),
        )

    if "SHELL_EMU_VERSION" not in vitis_env:
        msg = (
            f"[ERROR] vitis_setup.sh did not set SHELL_EMU_VERSION.\n"
            f"See {output_folder}/vitis_init_error.log"
        )
        logging.error(msg)
        return msg

    # shell=True because the command uses $SHELL_EMU_VERSION
    logging.info("[%s] Running make (blocks until it ends):\n  %s", configuration, cmd)

    result = subprocess.run(
        cmd,
        shell=True,
        cwd=output_folder,
        env=vitis_env,
        capture_output=True,
        text=True,
    )

    _write_log(output_folder, "parallel_compile_output.log", result.stdout)
    _write_log(output_folder, "parallel_compile_error.log",  result.stderr)

    if result.returncode != 0:
        logging.error(
            "[%s] make returned %d; see parallel_compile_error.log",
            configuration, result.returncode,
        )
        status = f"[FAILED rc={result.returncode}]"
    else:
        status = "[OK]"
        logging.info("[%s] make finished successfully.", configuration)

    try:
        shutil.rmtree(os.path.join(output_folder, "aws-fpga"))
        logging.info("[%s] aws-fpga clone removed.", configuration)
    except Exception as exc:
        logging.warning("[%s] Could not remove aws-fpga: %s", configuration, exc)

    msg = f"{status} {configuration} in '{output_folder}'"
    logging.info(msg)
    return msg


# ---------------------------------------------------------------------------
# Configuration file
# ---------------------------------------------------------------------------

def read_config_file(config_file_path: str) -> dict | None:
    try:
        with open(config_file_path) as fh:
            return json.load(fh)
    except FileNotFoundError:
        logging.error("Configuration not found: '%s'", config_file_path)
        return None
    except json.JSONDecodeError as exc:
        logging.error("Invalid JSON in '%s': %s", config_file_path, exc)
        return None


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="DP-HLS build driver for AWS F2 / Vitis 2025.2",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--config",      type=str,          required=True)
    parser.add_argument("--compile",     type=_str_to_bool, default=False, metavar="True|False",
                        help="run make (False: only write the Makefiles)")
    parser.add_argument("--num_workers", type=int,          default=1)
    parser.add_argument("--run",         type=_str_to_bool, default=False, metavar="True|False")
    parser.add_argument("--all",         type=_str_to_bool, default=False, metavar="True|False",
                        help="make target 'all' (kernel and host); False builds only the host")
    args = parser.parse_args()

    _check_xrt()

    config = read_config_file(args.config)
    if config is None:
        sys.exit(1)

    logging.info("Configuration:\n%s", json.dumps(config, indent=2))

    run_str          = "run" if args.run else ""
    make_file_target = "all" if args.all else "host"
    build_type       = config["build"]["build_type"]

    problem_sizes_list   = config["size"]["max_problem_size"]
    pe_num_list          = config["size"]["pe_num"]
    block_list           = config["size"]["blocks"]
    compute_units        = config["size"].get("cu", [1])
    output_name          = config["output_name"]
    dp_hls_root          = _resolve(config["design"].get("dp-hls_root", "."), REPO_ROOT)
    output_path          = _resolve(config["output_path"], dp_hls_root)
    params_folder_path   = _resolve(config["design"]["path_params"], dp_hls_root)
    kernel_frontend_path = _resolve(config["design"]["path_frontend"], dp_hls_root)
    host_program         = _resolve(config["design"]["host_program"], dp_hls_root)
    makefile_tpl_path    = os.path.join(dp_hls_root, "templates", "Makefile.template")
    utils_mk_src         = os.path.join(dp_hls_root, "templates", "utils.mk")

    all_build_paths: list[str] = []

    for size in problem_sizes_list:
        mq = size["max_query_length"]
        mr = size["max_reference_length"]
        for pe_num in pe_num_list:
            for block in block_list:
                for cu in compute_units:
                    folder = f"{output_name}_{mq}_{mr}_{pe_num}_{cu}_{block}"
                    bp     = os.path.join(output_path, folder)
                    rp     = os.path.join(bp, "report")
                    os.makedirs(bp, exist_ok=True)
                    os.makedirs(rp, exist_ok=True)

                    tpl_src = open(makefile_tpl_path).read()
                    content = jinja2.Template(tpl_src).render(
                        max_query_length=mq,
                        max_reference_length=mr,
                        pe_num=pe_num,
                        n_blocks=block,
                        params_folder_path=params_folder_path,
                        kernel_frontend_path=kernel_frontend_path,
                        dp_hls_root=dp_hls_root,
                        kernel_name=config["kernel"]["name"],
                        host_path=host_program,
                        report_path=rp,
                        clock_frequency=config["kernel"]["clock_frequency"],
                        number_of_kernels=cu,
                        seq_align_src=config["design"].get("seq_align_src", "seq_align_multiple.cpp"),
                    )
                    with open(os.path.join(bp, "Makefile"), "w") as fh:
                        fh.write(content)
                    shutil.copy(utils_mk_src, os.path.join(bp, "utils.mk"))
                    all_build_paths.append(bp)
                    logging.info("Makefile written: '%s'", bp)

    if not args.compile:
        logging.info("--compile False: Makefiles written, nothing compiled.")
        print(f"\nMakefiles in: {output_path}  ({len(all_build_paths)} configuration(s))")
        return

    logging.info(
        "Starting builds | workers=%d | target=%s | build_type=%s",
        args.num_workers, make_file_target, build_type,
    )

    # F2: PLATFORM=$SHELL_EMU_VERSION, taken from the environment captured by _source_vitis_env
    cmds = [
        f"make {run_str} {make_file_target} TARGET={build_type} PLATFORM=$SHELL_EMU_VERSION"
        for bp in all_build_paths
    ]

    with concurrent.futures.ProcessPoolExecutor(max_workers=args.num_workers) as ex:
        future_map = {
            ex.submit(run_command, cmd, all_build_paths[i]): i
            for i, cmd in enumerate(cmds)
        }
        for future in concurrent.futures.as_completed(future_map):
            try:
                print(future.result())
            except Exception as exc:
                idx = future_map[future]
                logging.error(
                    "Worker %d failed (%s): %s",
                    idx, os.path.basename(all_build_paths[idx]), exc,
                )

    print("\nAll done.")


if __name__ == "__main__":
    main()
