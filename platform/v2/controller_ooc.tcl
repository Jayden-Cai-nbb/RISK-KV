# Standalone controller placement and routing. Run in a new output directory.
if {$argc != 1} {error "expected a V2 controller or reader variant"}
set variant [lindex $argv 0]
set root [file normalize [file join [file dirname [info script]] ../..]]
set part xcvu440-flga2892-1-c
set_param general.maxThreads 2
set args [list -part $part -mode out_of_context]
switch -- $variant {
    dispatch {set top rkv_n0_dispatch}
    flat     {set top rkv_kv_copy; lappend args -generic ENABLE_2D=0}
    strided  {set top rkv_kv_copy; lappend args -generic ENABLE_2D=1}
    page16   {set top rkv_paged_reader; lappend args -generic EXTENTS=0}
    extent16 {set top rkv_paged_reader; lappend args -generic EXTENTS=1}
    pager16  {set top rkv_native_kv_pager; lappend args -generic P=16}
    pager16pipe {set top rkv_native_kv_pager; lappend args -generic REGISTER_MAP=1}
    pager16fast {set top rkv_native_kv_pager; lappend args -generic {REGISTER_MAP=1 FAST_READS=1}}
    pager16lease {set top rkv_native_kv_pager; lappend args -generic {REGISTER_MAP=1 FAST_READS=1 LEASE_CHECK=1}}
    mxu4 - mxu8 {
        set top otpu_mxu
        set f [open mxu-generics.txt r];set generics [string trim [read $f]];close $f
        lappend args -generic $generics
    }
    context4 - context8 {
        set top rkv_context_control
        lappend args -generic MAX_ROWS=[string range $variant 7 end]
    }
    native16 - native32 {
        set top otpu_native_dram
        set depth [string range $variant 6 end]
        lappend args -generic QD=$depth
    }
    default  {error "unknown variant $variant"}
}
if {$top eq "otpu_native_dram" || $top eq "otpu_mxu"} {
    set ram [file join $root vendor openTPU rtl tech generic otpu_tech_ram.sv]
    if {[string match "2019.1*" [version -short]]} {
        # 2019.1 rejects typed string parameters. The untyped literal has
        # the same value and selects the same RAM generate block.
        set fh [open $ram r];set text [read $fh];close $fh
        if {[regsub -all {parameter string STYLE} $text {parameter STYLE} text]!=5} {error "unexpected RAM declarations"}
        set ram [file normalize ram-style-2019.sv]
        set fh [open $ram w];fconfigure $fh -translation lf;puts -nonewline $fh $text;close $fh
    }
    read_verilog -sv $ram
    if {$top eq "otpu_mxu"} {
        foreach f {top/otpu_pkg.sv vpu/otpu_fp.sv vpu/otpu_fpipe.sv tech/generic/otpu_tech_dsp.sv mxu/otpu_mxu.sv} {
            read_verilog -sv [file join $root vendor openTPU rtl $f]
        }
    } else {read_verilog -sv [file join $root vendor openTPU rtl mem otpu_native_dram.sv]}
} elseif {$top eq "rkv_native_kv_pager"} {
    read_verilog -sv [file join $root rtl v2 rkv_paged_reader.sv]
    read_verilog -sv [file join $root rtl v2 rkv_native_kv_pager.sv]
} elseif {$top eq "rkv_paged_reader" && [file exists reader-source.sv]} {
    read_verilog -sv [file normalize reader-source.sv]
} else {
    read_verilog -sv [file join $root rtl v2 ${top}.sv]
}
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
