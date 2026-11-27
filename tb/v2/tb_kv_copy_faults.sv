`timescale 1ns/1ps
module tb_kv_copy_faults;
    bit clk;
    always #5 clk=~clk;
    logic cold_reset=1, fabric_error=0, cmd_valid=0, cmd_vertical=0, cmd_ready, cq_valid, cq_ready=0, isolated;
    logic [31:0] src_base='h1000, src_limit='h3000, dst_base='h4000, dst_limit='h6000;
    logic [31:0] cmd_src='h1000,cmd_dst='h4000,cmd_bytes=3,cmd_tag=7,cq_tag;
    logic [1:0] cq_status;
    logic clean_req_valid,clean_req_ready=0,clean_req_write,clean_rsp_valid=0,clean_rsp_ready,clean_rsp_error=0;
    logic [31:0] clean_req_addr;
    logic [1023:0] clean_req_data,clean_rsp_data='0;
    logic [127:0] clean_req_mask;
    rkv_kv_copy dut (.*);
    task automatic tick; @(negedge clk); endtask
    task automatic submit;
        cmd_valid=1;cmd_src=src_base;cmd_dst=dst_base;cmd_bytes=3;
        if (!cmd_ready) $fatal(1,"descriptor refused");
        tick();cmd_valid=0;cmd_src='1;cmd_dst=0;cmd_bytes=0;
    endtask
    task automatic request(input bit wr,input int unsigned addr);
        logic [1023:0] held_data;
        logic [127:0] held_mask;
        held_data=clean_req_data;held_mask=clean_req_mask;
        repeat(4) begin
            if (!clean_req_valid || clean_req_write!=wr || clean_req_addr!=addr ||
                held_data!==clean_req_data || held_mask!==clean_req_mask || cq_valid || cmd_ready)
                $fatal(1,"request changed under backpressure");
            tick();
        end
        clean_req_ready=1;tick();clean_req_ready=0;
    endtask
    task automatic respond(input logic [31:0] word,input bit error);
        repeat(3) begin tick(); if (cq_valid || cmd_ready || !clean_rsp_ready) $fatal(1,"retired before response"); end
        clean_rsp_data={32{word}};clean_rsp_error=error;clean_rsp_valid=1;
        tick();clean_rsp_valid=0;clean_rsp_error=0;
    endtask
    task automatic completion(input int status);
        repeat(3) begin
            if (!cq_valid || cq_status!=status || cq_tag!=7 || cmd_ready) $fatal(1,"CQ stability");
            tick();
        end
        cq_ready=1;tick();cq_ready=0;
    endtask
    task automatic until_write;
        submit();
        request(0,src_base);respond(32'h44332211,0);
        request(0,dst_base);respond(32'ha5a5a5a5,0);
        if (clean_req_mask!=128'hf || clean_req_data[31:0]!=32'ha5332211)
            $fatal(1,"trailing byte overwritten");
        request(1,dst_base);
    endtask
    initial begin
        repeat(3) tick();cold_reset=0;tick();
        until_write();respond(0,0);completion(0);
        submit();request(0,src_base);respond(0,1);completion(2);
        if (!isolated || cmd_ready || clean_req_valid) $fatal(1,"failed read reopened engine");
        cold_reset=1;tick();cold_reset=0;tick();
        until_write();
        fabric_error=1;tick();fabric_error=0;
        repeat(16) begin
            tick();
            if (!isolated || cmd_ready || cq_valid || !clean_rsp_ready) $fatal(1,"outstanding write forgotten");
        end
        respond(0,0);completion(2);
        cmd_valid=1;repeat(4) tick();
        if (!isolated || clean_req_valid || cmd_ready) $fatal(1,"late retirement granted reuse");
        $display("KV_COPY_FAULTS_PASS");$finish;
    end
    initial begin #10000; $fatal(1,"KV copy fault test timeout"); end
endmodule
