`timescale 1ns/1ps
module tb_extent_frame_lease;
    bit clk;always #1 clk=~clk;
    logic cold_reset=1,cfg_valid=0,cfg_ready,cfg_error,cfg_private;
    logic [1:0] cfg_slot,cfg_op;
    logic [31:0] cfg_gen;
    logic [9:0] cfg_length,cfg_frame,cfg_frame_refs;
    logic [6:0] cfg_page;
    rkv_paged_reader #(.P(16),.EXTENTS(1),.WRITE_CAPABLE(1),.LEASE_CHECK(1)) dut(
        .clk,.cold_reset,.cfg_valid,.cfg_ready,.cfg_error,.cfg_private,.cfg_slot,.cfg_op,.cfg_gen,.cfg_length,.cfg_frame,.cfg_page,
        .cfg_frame_refs,.cfg_floor('0),.cmd_valid(1'b0),.mapped(1'b1),.cache_enable(1'b0),.trim_linear(1'b1),.cmd_ready(),
        .cmd_slot('0),.cmd_gen('0),.cmd_tag('0),.cmd_group('0),.cmd_offset('0),.cmd_write(1'b0),.cmd_wdata('0),.cmd_wstrb('0),
        .cancel_valid(1'b0),.cancel_slot('0),.cancel_gen('0),.cancel_tag('0),.cancel_take(),.rsp_valid(),.rsp_slot(),.rsp_status(),
        .rsp_gen(),.rsp_tag(),.rsp_data(),.ack_valid(1'b0),.ack_slot('0),.ack_gen('0),.ack_tag('0),.ack_take(),
        .mem_req_valid(),.mem_req_ready(1'b0),.mem_req_addr(),.mem_rsp_valid(1'b0),.mem_rsp_error(1'b0),.mem_rsp_data('0),
        .mem_rsp_ready(),.mem_req_write(),.mem_req_wdata(),.mem_req_wstrb(),.probe_slot('0),.probe_group('0),.probe_offset('0),
        .probe_zero(),.probe_one(),.probe_address());
    int accepted=0,rejected=0;
    task automatic configure(input int op,s,g,p,f,n,priv,refs,input bit error);
        @(negedge clk);cfg_op=2'(op);cfg_slot=2'(s);cfg_gen=32'(g);cfg_page=7'(p);cfg_frame=10'(f);
        cfg_length=10'(n);cfg_private=1'(priv);cfg_valid=1;
        @(posedge clk);if(!cfg_ready || cfg_error!=error || cfg_frame_refs!=refs)
            $fatal(1,"extent lease frame %d count %d error %d",cfg_frame,cfg_frame_refs,cfg_error);
        if(cfg_error)rejected++;else accepted++;
        @(negedge clk);cfg_valid=0;
    endtask
    initial begin
        repeat(3)@(negedge clk);cold_reset=0;
        configure(0,0,1,0,0,0,0,0,0);
        configure(0,1,1,0,0,0,0,0,0);
        configure(1,0,1,0,9,3,0,0,0);  // read-only frames [9,12)
        configure(1,1,1,0,8,2,1,0,1);  // first frame is free, second is shared
        configure(1,1,1,0,10,2,0,1,0);
        configure(1,1,1,2,12,2,1,0,0); // adjacent exclusive extent
        configure(1,0,1,3,11,2,0,2,1); // crosses into the exclusive extent
        configure(0,1,2,0,10,0,0,2,0); // release both extents of the old generation
        configure(1,0,1,3,12,2,1,0,0);
        configure(1,1,1,0,20,1,1,0,1); // stale generation
        $display("EXTENT_LEASE_PASS %0d %0d",accepted,rejected);$finish;
    end
endmodule
