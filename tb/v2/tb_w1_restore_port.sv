`timescale 1ns/1ps
// Short ABI/fault qualification using the deployed W1 processor and maintenance
// RTL. Compute completions and service response timing are local test fixtures.
module tb_w1_restore_port;
    bit clk;
    always #10 clk=~clk;
    logic cold_reset=1;
    logic [1:0] restore_mode,cmd_op,cq_status,compute_status,slot_state[2];
    logic [31:0] first_kv,layer_stride,segment_shape,segment_offset;
    logic [31:0] cmd_tag,cmd_gen,cmd_peer_gen,cmd_pos,cmd_count,cmd_addr,cmd_insns,cmd_logits_addr;
    logic [31:0] cq_tag,cq_gen,cq_token,ack_tag,ack_gen,cancel_tag,cancel_gen;
    logic [31:0] generation[2],committed[2],work_count,work_addr,work_insns,work_logits,compute_tag;
    logic cmd_valid,cmd_ready,cmd_slot,cmd_emit,cq_valid,cq_slot,cq_has_token,ack_valid,ack_slot,ack_take;
    logic cancel_valid,cancel_slot,cancel_take,cancel_pending,isolated,work_slot,work_scrub,work_emit;
    logic compute_valid,compute_done,compute_slot,compute_ack,maint_valid,maint_ready,maint_done,maint_failed,maint_ack;
    logic segment_valid,segment_ready,flush_req,flush_ack,req_valid,req_ready,req_write,rsp_valid,rsp_ready,maint_error;
    logic [31:0] req_addr,bus_wdata,bus_rdata,mm_tag,mm_gen;
    logic [1023:0] req_data;
    logic [127:0] req_mask;
    logic bus_valid,bus_ready,bus_error,mm_cancel,mm_slot,workflow_start,workflow_finish,token_event;
    logic [31:0] token_value;
    logic [3:0] bus_strb;
    logic [4:0] bus_word;
    int fault,successful,tag_op,first_length;
    bit injected,inject_cancel,held,finished,pending,drained_q;
    int delay_left,hold_samples,accepted_responses,returned_responses;
    longint unsigned cycle;
    wire drained=!pending && !req_valid;
    assign req_ready=!pending && cycle[2:0]!=1;
    assign rsp_valid=pending && delay_left==0;
    assign flush_ack=flush_req && drained && drained_q && cycle[2:0]==3;
    wire wrong_offset=fault==1 && !injected && segment_valid;
    wire wrong_shape=fault==2 && !injected && segment_valid;
    assign cancel_valid=mm_cancel || inject_cancel;
    assign cancel_tag=inject_cancel ? cq_tag : mm_tag;
    assign cancel_gen=inject_cancel ? cq_gen : mm_gen;
    assign cancel_slot=inject_cancel ? cq_slot : mm_slot;
    assign compute_status=0;
    rkv_context_control owner(.fabric_fault(maint_error),.compute_ready(1'b1),.feedback_store(1'b0),.feedback_word('0),.*);
    rkv_context_maintenance maintenance(.start_valid(maint_valid),.start_ready(maint_ready),.start_slot(work_slot),
        .start_scrub(work_scrub),.start_length(work_count),.done_valid(maint_done),.done_ready(maint_ack),
        .fabric_error(1'b0),.rsp_error(1'b0),.rsp_data('1),.failed(maint_failed),.isolated(maint_error),
        .segment_offset(segment_offset ^ (wrong_offset ? 32'd128 : 0)),
        .segment_shape(segment_shape ^ (wrong_shape ? 32'd1 : 0)),.*);
    rkv_context_mmio port(.cancel_valid(mm_cancel),.cancel_slot(mm_slot),.cancel_tag(mm_tag),.cancel_gen(mm_gen),.*);
    w1_rv32 processor(.resetn(!cold_reset),.tool_ready(2'b11),.*);
    w1_restore_monitor counters(.clk,.resetn(!cold_reset),.workflow_start,.workflow_finish,
        .accept(cmd_valid && cmd_ready),.op(cmd_op),.cq_valid,.cq_tag,.bus_valid,.bus_ready,.bus_word,
        .segment_valid,.segment_ready,.copy_accept(maintenance.copy.cmd_valid && maintenance.copy_ready),
        .copy_vertical(maintenance.copy.cmd_vertical),.request_accept(req_valid && req_ready),
        .request_write(req_write),.request_addr(req_addr),.request_mask(req_mask),
        .source_read(req_addr>=maintenance.source && req_addr<maintenance.source+maintenance.SLOT_BYTES),
        .flush_complete(flush_req && flush_ack),.data_take('0),.data_mask('0),
        .instructions(processor.cpu.count_instr),.retired_reads('0),.retired_writes('0));

    initial begin
        cycle=0;successful=0;tag_op=0;delay_left=0;hold_samples=0;accepted_responses=0;returned_responses=0;
        if(!$value$plusargs("mode=%d",restore_mode) || !$value$plusargs("fault=%d",fault) ||
           !$value$plusargs("first=%d",first_kv) || !$value$plusargs("stride=%d",layer_stride) ||
           !$value$plusargs("length=%d",first_length)) $fatal(1,"missing test configuration");
        repeat(4) @(negedge clk);
        cold_reset=0;
    end
    always @(posedge clk) begin
        cycle<=cycle+1;
        if(cycle>20000000 || isolated || maint_error) $fatal(1,"port fault/timeout at %0d",cycle);
        drained_q<=drained;
        inject_cancel<=0;
        if(cold_reset) begin compute_done<=0;compute_slot<=0;compute_tag<=0;end
        else begin
            if(compute_valid) begin compute_done<=1;compute_slot<=work_slot;compute_tag<=cq_tag;end
            if(compute_done && compute_ack) compute_done<=0;
            if(cmd_valid && cmd_ready) tag_op<=32'(cmd_op);
            if(segment_valid && segment_ready && (wrong_offset || wrong_shape)) injected<=1;
            if(req_valid && req_ready) begin
                pending<=1;accepted_responses++;delay_left<=2;
                if(fault==3 && tag_op==2 && req_write && !injected) begin
                    held<=1;injected<=1;inject_cancel<=1;delay_left<=64;
                end
            end
            if(pending && delay_left>0) begin
                delay_left<=delay_left-1;
                if(held) begin
                    hold_samples++;
                    if(cmd_ready || ack_take || cq_valid || generation[1]!=1 || committed[1]!=0)
                        $fatal(1,"context exposed while write response is withheld");
                end
            end
            if(inject_cancel && !cancel_take) $fatal(1,"cancel did not bind");
            if(rsp_valid && rsp_ready) begin pending<=0;held<=0;returned_responses++;end
            if(cq_valid && (!drained || accepted_responses!=returned_responses)) $fatal(1,"unretired response at CQ");
            if(ack_take) begin
                $display("PORT_ACK %0d %0d %0d %0d %0d %0d",cq_tag,tag_op,cq_slot,cq_gen,work_count,cq_status);
                if(tag_op==2) begin
                    if(cq_status==0) begin
                        successful++;
                        if(successful==2) finished<=1;
                    end else if(cq_status==2 && (fault==1 || fault==2) && injected) finished<=1;
                    else if(cq_status!=3 || fault!=3 || hold_samples<64) $fatal(1,"unexpected restore result");
                end
            end
        end
    end
    always @(negedge clk) if(finished) begin
        if(fault==1 || fault==2) begin
            if(slot_state[1]!=2 || generation[1]!=1 || committed[1]!=0) $fatal(1,"bad segment committed");
        end else if((fault==3 && (generation[1]!=2 || hold_samples!=64)) || committed[1]!=first_length ||
                    generation[0]!=2 || slot_state[0]!=1) $fatal(1,"wrong recovered owner");
        $display("PORT_PASS %0d %0d %0d",restore_mode,fault,hold_samples);
        $finish;
    end
endmodule
