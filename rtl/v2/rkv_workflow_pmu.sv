// One clock domain, one workflow in flight. Device service excludes host logit readback.
module rkv_workflow_pmu (
    input logic clk,cold_reset,workflow_begin,workflow_end,command_accept,cq_valid,ack_take,
    output logic pmu_valid,
    output logic [63:0] pmu_device_cycles,pmu_with_tools_cycles,pmu_to_consume_cycles,pmu_firmware_cycles
);
    logic [63:0] ticks,start_tick,first_tick,last_cq,last_ack;
    logic active,issued,cq_q;
    always_ff @(posedge clk) begin
        if(cold_reset) begin
            ticks<=0;start_tick<=0;first_tick<=0;last_cq<=0;last_ack<=0;active<=0;issued<=0;cq_q<=0;
            pmu_valid<=0;pmu_device_cycles<=0;pmu_with_tools_cycles<=0;pmu_to_consume_cycles<=0;pmu_firmware_cycles<=0;
        end else begin
            ticks<=ticks+1;cq_q<=cq_valid;
            if(workflow_begin) begin
                active<=1;issued<=command_accept;pmu_valid<=0;start_tick<=ticks;
                if(command_accept) first_tick<=ticks;
            end else if(active && command_accept && !issued) begin issued<=1;first_tick<=ticks;end
            if(active && cq_valid && !cq_q) last_cq<=ticks;
            if(active && ack_take) last_ack<=ticks;
            // FINISH is the firmware marker after its final matching CQ consumption.
            if(active && issued && workflow_end) begin
                pmu_device_cycles<=last_cq-first_tick;pmu_with_tools_cycles<=last_cq-start_tick;
                pmu_to_consume_cycles<=(ack_take ? ticks : last_ack)-first_tick;
                pmu_firmware_cycles<=ticks-start_tick;pmu_valid<=1;active<=0;
            end
        end
    end
endmodule
