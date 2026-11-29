set phase [lindex $argv 0]
if {$phase ni {elaborate synthesize route}} {error "unknown service phase"}
set workers [expr {$argc==2 ? [lindex $argv 1] : 2}]
if {$workers ni {1 2}} {error "unsupported service synthesis worker count"}
set_param general.maxThreads $workers
set top rkv_v2_dag_board_service
set f [open sources.list r]
foreach src [split [string trim [read $f]] "\n"] {
    if {[file extension $src] eq ".sv"} {read_verilog -sv $src} else {read_verilog $src}
}
close $f
set x [open service.xdc w]
puts $x {create_clock -name core -period 20.000 [get_ports clk]}
puts $x {create_clock -name fast -period 10.000 [get_ports clk_f]}
puts $x {set_input_delay -clock core 0.0 [get_ports -filter {DIRECTION == IN && NAME != clk && NAME != clk_f}]}
puts $x {set_output_delay -clock core 0.0 [all_outputs]}
close $x
read_xdc service.xdc
set options [list -top $top -part xcvu440-flga2892-1-c -mode out_of_context -generic FIRMWARE=firmware.hex]
if {$phase eq "elaborate"} {
    synth_design -rtl {*}$options
    set h [open hierarchy.txt w]
    foreach module {picorv32 rkv_dag_guard rkv_dag_events rkv_batch_port otpu_slice otpu_mxu otpu_native_dram rkv_workflow_pmu} {
        set found [get_cells -hier -quiet -filter "REF_NAME =~ ${module}*"]
        if {![llength $found]} {error "missing production instance $module"}
        puts $h "$module $found"
    }
    close $h
} else {
    synth_design {*}$options
    if {[llength [get_cells -hier -quiet -filter {IS_BLACKBOX == 1}]]} {error "black box in the complete service"}
    if {$phase eq "route"} {
        report_utilization -file post-synth-utilization.rpt
        report_timing_summary -delay_type min_max -file post-synth-timing.rpt
        write_checkpoint post-synth.dcp
        opt_design
        place_design
        route_design
        report_route_status -file route.rpt
    }
    report_utilization -file utilization.rpt
    report_utilization -hierarchical -file hierarchy.rpt
    report_clock_interaction -file clock-interaction.rpt
    report_timing_summary -delay_type min_max -report_unconstrained -file timing.rpt
    check_timing -verbose -file constraints.rpt
    write_checkpoint service.dcp
}
puts "RKV_DAG_SERVICE_COMPLETED $phase"
