# Standalone controller placement and routing. Run in a new output directory.
if {$argc != 1} {error "expected dispatch, flat or strided"}
set variant [lindex $argv 0]
set root [file normalize [file join [file dirname [info script]] ../..]]
set part xcvu440-flga2892-1-c
set_param general.maxThreads 2
set args [list -part $part -mode out_of_context]
switch -- $variant {
    dispatch {set top rkv_n0_dispatch}
    flat     {set top rkv_kv_copy; lappend args -generic ENABLE_2D=0}
    strided  {set top rkv_kv_copy; lappend args -generic ENABLE_2D=1}
    default  {error "unknown variant $variant"}
}
read_verilog -sv [file join $root rtl v2 ${top}.sv]
read_xdc [file join $root platform v2 core50.xdc]
synth_design -top $top {*}$args
if {[llength [get_cells -hier -quiet -filter {IS_BLACKBOX == 1}]] ||
    [llength [get_cells -hier -quiet -filter {REF_NAME =~ LD*}]]} {error "unexpected black box or latch"}
opt_design
place_design
route_design
report_route_status -file route.rpt
report_utilization -file utilization.rpt
report_timing_summary -delay_type min_max -report_unconstrained -file timing.rpt
check_timing -verbose -file constraints.rpt
set regs [all_registers]
set f [open metrics.tsv w]
puts $f "variant\t$variant"
puts $f "part\t$part"
puts $f "tool\t[version -short]"
puts $f "period_ns\t[get_property PERIOD [get_clocks core]]"
foreach {key type} {setup_ns max hold_ns min} {
    set path [lindex [get_timing_paths -delay_type $type -max_paths 1] 0]
    if {$path eq ""} {error "no timed paths"}
    puts $f "$key\t[get_property SLACK $path]"
    set rpath [lindex [get_timing_paths -delay_type $type -from $regs -to $regs -max_paths 1] 0]
    if {$rpath eq ""} {error "no register paths"}
    puts $f "reg_$key\t[get_property SLACK $rpath]"
}
close $f
write_checkpoint routed.dcp
puts "RKV_CONTROLLER_ROUTED $variant"
