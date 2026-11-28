// All inputs are symbolic, including cold reset, delayed returns and wrong receipts.
module formal_w1_context #(parameter int unsigned MONITOR_MAX_ROWS=4) (
    input logic clk,cold_reset,drained,fabric_fault,cmd_valid,cmd_slot,cmd_emit,
    input logic [1:0] cmd_op,compute_status,
    input logic [31:0] cmd_tag,cmd_gen,cmd_peer_gen,cmd_pos,cmd_count,cmd_addr,cmd_insns,cmd_logits_addr,
    input logic cancel_valid,cancel_slot,ack_valid,ack_slot,
    input logic [31:0] cancel_tag,cancel_gen,ack_tag,ack_gen,compute_tag,feedback_word,
    input logic compute_ready,compute_done,compute_slot,feedback_store,maint_ready,maint_done,maint_failed,
    output logic retirement_safe,lifecycle_safe,inductive_lifecycle,recovery_reachable,maximum_rows_reachable
);
    logic cmd_ready,cancel_take,cancel_pending,cq_valid,cq_slot,cq_has_token,ack_take,isolated;
    logic [1:0] cq_status,slot_state[2];
    logic [31:0] cq_tag,cq_gen,cq_token,generation[2],committed[2];
    logic work_slot,work_emit,compute_valid,compute_ack,maint_valid,maint_ack,work_scrub;
    logic [31:0] work_count,work_addr,work_insns,work_logits;
    rkv_context_control dut(.*);
    // The formal script exposes these two existing DUT register outputs and connects
    // them read-only before hierarchy/flatten. Neither is a formal assumption.
    wire [2:0] monitor_phase;
    wire [1:0] monitor_op;
    logic past_valid=0,reset_seen=0,p_reset,p_ack,p_drained,p_cq,p_slot,p_scrub,p_cancel,p_accept;
    logic saw_pending_cancel=0,saw_cancel_receipt=0,saw_reclaimed=0;
    logic [31:0] witness_tag,witness_gen;
    logic [1:0] p_status,p_state[2];
    logic [31:0] p_generation[2],p_length[2];
    logic [99:0] q_payload,p_payload;
    assign q_payload={cq_tag,cq_gen,cq_token,cq_slot,cq_has_token,cq_status};
    always_ff @(posedge clk) begin
        past_valid<=1;if(cold_reset) reset_seen<=1;
        p_reset<=cold_reset;p_ack<=ack_take;p_drained<=drained;p_cq<=cq_valid;
        p_slot<=cq_slot;p_status<=cq_status;p_scrub<=work_scrub;p_payload<=q_payload;
        p_cancel<=cancel_pending;p_accept<=cmd_valid && cmd_ready;
        for(int i=0;i<2;i++) begin
            p_state[i]<=slot_state[i];p_generation[i]<=generation[i];p_length[i]<=committed[i];
        end
        if(cold_reset) begin saw_pending_cancel<=0;saw_cancel_receipt<=0;saw_reclaimed<=0;witness_tag<=0;witness_gen<=0;end
        else begin
            if(!saw_pending_cancel && cancel_take && !drained && !cq_slot) begin
                saw_pending_cancel<=1;witness_tag<=cq_tag;witness_gen<=cq_gen;
            end
            if(saw_pending_cancel && ack_take && !cq_slot && cq_status==3 &&
               cq_tag==witness_tag && cq_gen==witness_gen) saw_cancel_receipt<=1;
            if(saw_cancel_receipt && ack_take && !cq_slot && cq_status==0 && work_scrub &&
               slot_state[0]==2 && cq_gen==witness_gen)
                saw_reclaimed<=1;
        end
    end
    assign recovery_reachable=reset_seen && saw_reclaimed && generation[0]==2 && slot_state[0]==1;
    assign maximum_rows_reachable=reset_seen && monitor_phase==2 && monitor_op==1 &&
        slot_state[cq_slot]==1 && cq_status==0 && work_count==MONITOR_MAX_ROWS;
    always_comb begin
        retirement_safe=1;lifecycle_safe=1;
        if(!cold_reset) begin
            // An accepted command clears its result. Delayed issue/retirement cannot
            // carry an older token into a cancelled completion, however long it waits.
            if((monitor_phase==1 || monitor_phase==2) && (cq_status!=0 || cq_has_token)) retirement_safe=0;
            if(cq_valid && cancel_pending && (cq_status<2 || cq_has_token)) retirement_safe=0;
            if(cq_valid && cq_has_token && (cq_status!=0 || monitor_op!=1)) retirement_safe=0;
            if((cmd_ready || ack_take || compute_ack || maint_ack) && (!drained || isolated || fabric_fault))
                retirement_safe=0;
            if(ack_take && (!cq_valid || !ack_valid || ack_tag!=cq_tag || ack_slot!=cq_slot || ack_gen!=cq_gen))
                retirement_safe=0;
            if(cancel_take && (!cancel_valid || cancel_tag!=cq_tag || cancel_slot!=cq_slot || cancel_gen!=cq_gen || cq_valid))
                retirement_safe=0;
        end
        if(past_valid && !p_reset) begin
            if(p_cq && !p_ack && (!cq_valid || q_payload!=p_payload)) retirement_safe=0;
            if(p_cancel && !p_ack && !p_accept && !cancel_pending) retirement_safe=0;
            for(int i=0;i<2;i++) begin
                if(!p_ack || !p_drained || p_slot!=i) begin
                    if(slot_state[i]!=p_state[i] || generation[i]!=p_generation[i] || committed[i]!=p_length[i])
                        retirement_safe=0;
                end else if(p_status==3 || p_status==2) begin
                    if(slot_state[i]!=2 || generation[i]!=p_generation[i] || committed[i]!=p_length[i]) retirement_safe=0;
                end else if(p_status==1) begin
                    if(slot_state[i]!=p_state[i] || generation[i]!=p_generation[i] || committed[i]!=p_length[i])
                        retirement_safe=0;
                end
                if(reset_seen) begin
                    if(p_state[i]==2 && slot_state[i]==1) lifecycle_safe=0;
                    if(slot_state[i]==0 && p_state[i]!=0 && !(p_ack && p_status==0 && p_slot==i && p_scrub && p_drained))
                        lifecycle_safe=0;
                    if(generation[i]!=p_generation[i] && !(p_state[i]==0 && slot_state[i]==1 && committed[i]==0 &&
                        p_generation[i]!=32'hffffffff && generation[i]==p_generation[i]+1 && p_ack && p_slot==i &&
                        p_status==0 && p_drained)) lifecycle_safe=0;
                end
            end
        end
    end
    always_comb begin
        inductive_lifecycle=retirement_safe && lifecycle_safe;
        if(reset_seen) begin
            for(int s=0;s<2;s++)
                if(slot_state[s]>2 || (slot_state[s]==0 && committed[s]!=0)) inductive_lifecycle=0;
            if(monitor_phase>3) inductive_lifecycle=0;
            if(monitor_phase!=0 && cq_status==0) case(monitor_op)
                0: if(monitor_phase!=3 || slot_state[cq_slot]!=0 || generation[cq_slot]==32'hffffffff ||
                      cq_gen!=generation[cq_slot]+1) inductive_lifecycle=0;
                1: if(slot_state[cq_slot]!=1 || cq_gen!=generation[cq_slot] || work_count==0 || work_count>MONITOR_MAX_ROWS)
                       inductive_lifecycle=0;
                2: if(slot_state[cq_slot]!=1 || committed[cq_slot]!=0 || cq_gen!=generation[cq_slot] ||
                      slot_state[!cq_slot]!=1 || work_count==0 || work_count>committed[!cq_slot]) inductive_lifecycle=0;
                3: if(slot_state[cq_slot]==0 || cq_gen!=generation[cq_slot]) inductive_lifecycle=0;
            endcase
        end
    end
endmodule

module formal_w1_arbiter (
    input logic clk,cold_reset,npu_reset,loader_busy,transport_idle,transport_error,mem_wr_idle,mem_rd_idle,
    input logic a_req,a_we,sw_req,b_req,b_we,b_tag,b_par,clean_req_valid,clean_req_write,clean_rsp_ready,
    input logic flush_req,cache_flush_ack,mem_a_rdy,mem_a_rvalid,mem_sw_rdy,mem_b_rdy,mem_b_rvalid,mem_b_rtag,
    input logic [31:0] a_addr,a_wdata,sw_addr,sw_wdata,b_addr,b_wmask,clean_req_addr,
    input logic [3:0] a_be,sw_be,
    input logic [1023:0] b_wdata,clean_req_data,mem_b_rdata,
    input logic [255:0] mem_a_rdata,
    input logic [127:0] clean_req_mask,
    output logic arbiter_safe
);
    logic fabric_idle,clean_req_ready,flush_ack;
    rkv_m1_memory_arbiter dut(.a_rdy(),.a_rvalid(),.a_rdata(),.sw_rdy(),.b_rdy(),.b_rvalid(),.b_rtag(),.b_rdata(),
       .clean_rsp_valid(),.clean_rsp_data(),.clean_rsp_error(),.cache_flush(),.fabric_error(),
       .mem_a_req(),.mem_a_we(),.mem_a_addr(),.mem_a_wdata(),.mem_a_be(),.mem_sw_req(),.mem_sw_addr(),.mem_sw_wdata(),
       .mem_sw_be(),.mem_b_req(),.mem_b_we(),.mem_b_tag(),.mem_b_par(),.mem_b_addr(),.mem_b_wdata(),.mem_b_wmask(),.*);
    wire clear=transport_idle && mem_wr_idle && mem_rd_idle && !transport_error && !a_req && !sw_req &&
               !b_req && !mem_a_rvalid && !mem_b_rvalid;
    assign arbiter_safe=(!(fabric_idle || clean_req_ready || flush_ack) || clear) &&
                         (!flush_ack || (fabric_idle && flush_req && cache_flush_ack));
endmodule

module formal_w1_native (
    input logic clk,cold_reset,platform_error,
    input logic [1:0] cvalid,cready,cwe,wvalid,wready,rvalid,
    input logic [1:0][15:0] wdone,
    output logic native_safe
);
    logic idle,error;
    logic [63:0] read_accepted[2],read_retired[2],write_accepted[2],write_retired[2],data_accepted[2];
    rkv_m1_native_retirement dut(.*);
    always_comb begin
        native_safe=!idle || !(error || platform_error || (|cvalid) || (|wvalid) || (|rvalid));
        for(int i=0;i<2;i++)
            if(idle && (read_accepted[i]!=read_retired[i] || write_accepted[i]!=write_retired[i] ||
                        data_accepted[i]!=write_retired[i])) native_safe=0;
    end
endmodule
