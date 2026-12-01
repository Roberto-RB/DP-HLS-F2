# Vector-less power estimate of routed Vitis builds (energy table of the UCC 2026 paper).
#
#   vivado -mode batch -source scripts/power_report.tcl -tclargs <out_dir> <build_dir> [<build_dir> ...]
#
# For each build directory (e.g. builds/global_affine_1024_hbm/global_affine_1024_hbm_1024_1024_256_1_16)
# the script opens _x.hw.<platform>/link/int/routed.dcp, runs report_power without switching activity,
# and writes <out_dir>/power_<build_name>.rpt. Read "Total On-Chip Power (W)" and the "HBM" row of
# "On-Chip Components".

if {[llength $argv] < 2} {
    puts "usage: vivado -mode batch -source scripts/power_report.tcl -tclargs <out_dir> <build_dir> ..."
    exit 1
}
set out_dir [lindex $argv 0]
file mkdir $out_dir
foreach build [lrange $argv 1 end] {
    set dcp [glob -nocomplain [file join $build _x.hw.*/link/int/routed.dcp]]
    if {[llength $dcp] != 1} {
        puts "WARNING: no single routed.dcp under $build, skipped"
        continue
    }
    set name [file tail [file normalize $build]]
    puts "=== $name ==="
    open_checkpoint [lindex $dcp 0]
    report_power -file [file join $out_dir power_${name}.rpt]
    close_project
}
