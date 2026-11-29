module formal_page_lease #(parameter int CHECKED=1,P=16)(
    input logic clk,cold_reset,cfg_valid,input logic [1:0] cfg_op,cfg_slot,input logic [31:0] cfg_gen,
    input logic [9:0] cfg_frame,cfg_length,cfg_floor,input logic [6:0] cfg_page,input logic cfg_private,
    input logic [1:0] choose_a,choose_b,input logic [6:0] choose_pa,choose_pb,
    output logic safe,three_readers,output logic cfg_ready,cfg_error,output logic [9:0] cfg_frame_refs
);
    logic [1:0] slot_a,slot_b;
    logic [$clog2(512/P)-1:0] page_a,page_b;
    // Choosing at every cold reset makes the pair arbitrary and stable throughout an incarnation.
    always_ff @(posedge clk)if(cold_reset)begin
        slot_a<=choose_a;slot_b<=choose_b;page_a<=$clog2(512/P)'(choose_pa);page_b<=$clog2(512/P)'(choose_pb);
    end
    assign three_readers=cfg_ready && cfg_frame_refs>=3;
    rkv_paged_reader #(.P(P),.WRITE_CAPABLE(1),.LEASE_CHECK(CHECKED)) dut(
        .clk,.cold_reset,.cfg_valid,.cfg_ready,.cfg_error,.cfg_op,.cfg_slot,.cfg_gen,.cfg_length,.cfg_floor,.cfg_frame,.cfg_page,
        .cfg_private,.cfg_frame_refs,.watch_slot_a(slot_a),.watch_slot_b(slot_b),.watch_page_a(page_a),.watch_page_b(page_b),.watch_safe(safe),
        .mapped(1'b1),.cache_enable(1'b0),.trim_linear(1'b1),.cmd_ready(),.cmd_valid(1'b0),.cmd_slot('0),.cmd_gen('0),
        .cmd_tag('0),.cmd_group('0),.cmd_offset('0),.cmd_write(1'b0),.cmd_wdata('0),.cmd_wstrb('0),.cancel_valid(1'b0),
        .cancel_slot('0),.cancel_gen('0),.cancel_tag('0),.cancel_take(),.rsp_valid(),.rsp_slot(),.rsp_status(),.rsp_gen(),
        .rsp_tag(),.rsp_data(),.ack_valid(1'b0),.ack_slot('0),.ack_gen('0),.ack_tag('0),.ack_take(),.mem_req_valid(),
        .mem_req_ready(1'b0),.mem_req_addr(),.mem_rsp_valid(1'b0),.mem_rsp_error(1'b0),.mem_rsp_data('0),.mem_rsp_ready(),
        .mem_req_write(),.mem_req_wdata(),.mem_req_wstrb(),.probe_slot('0),.probe_group('0),.probe_offset('0),
        .probe_zero(),.probe_one(),.probe_address());
endmodule
