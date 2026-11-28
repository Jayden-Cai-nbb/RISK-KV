// A service request remains the maintenance owner's responsibility until
// rsp_valid && rsp_ready. Native retirement behind that handshake is proved in
// the M1 arbiter/native checks and compared to the backing store at every W1 CQ.
module formal_w1_restore (
    input logic clk,cold_reset,fabric_error,segment_valid,start_valid,start_slot,start_scrub,cancel_pending,
    input logic req_ready,rsp_valid,rsp_error,flush_ack,done_ready,
    input logic [1:0] restore_mode,
    input logic [31:0] first_kv,layer_stride,segment_offset,segment_shape,start_length,
    output logic service_retirement_safe
);
    logic segment_ready,start_ready,done_valid,failed,isolated,flush_req,req_valid,req_write,rsp_ready;
    logic [31:0] req_addr;
    logic [1023:0] req_data;
    logic [127:0] req_mask;
    rkv_context_maintenance dut(.rsp_data('0),.*);
    // Read-only aliases connected to the original registers after flattening.
    wire [2:0] monitor_parent,monitor_copy;
    logic outstanding=0,active=0,fenced=0;
    wire issue=req_valid && req_ready;
    wire response=rsp_valid && rsp_ready;
    always_ff @(posedge clk) begin
        if(cold_reset) begin outstanding<=0;active<=0;fenced<=0;end
        else begin
            if(issue) outstanding<=1;
            if(response) outstanding<=0;
            if(start_ready && start_valid) begin active<=1;fenced<=0;end
            if(flush_req && flush_ack && !fabric_error && !isolated) fenced<=1;
            if(done_valid && done_ready) active<=0;
        end
    end
    always_comb begin
        service_retirement_safe=monitor_parent<=6 && active==(monitor_parent!=0) &&
            // COPY_WAIT exclusively owns a non-idle copy engine.
            ((monitor_parent==2)==(monitor_copy!=0)) && outstanding==rsp_ready;
        if(outstanding && (req_valid || flush_req || done_valid || start_ready)) service_retirement_safe=0;
        if((issue && outstanding) || (response && !outstanding)) service_retirement_safe=0;
        if(done_valid && !failed && !fenced) service_retirement_safe=0;
        if(segment_ready && (cancel_pending || !active)) service_retirement_safe=0;
    end
endmodule
