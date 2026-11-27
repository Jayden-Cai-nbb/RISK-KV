`timescale 1ns/1ps
module tb_kv_copy #(parameter bit ENABLE_2D=1);
    bit clk;
    always #10 clk=~clk;
    logic cold_reset=1, platform_error=0, cmd_valid=0, cmd_ready, cmd_vertical, cq_ready=0, cq_valid, isolated;
    logic [1:0] cq_status;
    logic [31:0] src_base, src_limit, dst_base, dst_limit, cmd_tag, cmd_src, cmd_dst, cmd_bytes, cq_tag;
    logic clean_req_valid, clean_req_ready, clean_req_write, clean_rsp_valid, clean_rsp_ready, clean_rsp_error;
    logic [31:0] clean_req_addr;
    logic [127:0] clean_req_mask;
    logic [1023:0] clean_req_data, clean_rsp_data;
    logic fabric_idle, fabric_error, cache_flush, cache_flush_ack, transport_idle, transport_error;
    logic mem_wr_idle, mem_rd_idle, mem_a_req, mem_a_we, mem_a_rdy, mem_a_rvalid, mem_sw_req, mem_sw_rdy;
    logic mem_b_req, mem_b_we, mem_b_tag, mem_b_par, mem_b_rdy, mem_b_rvalid, mem_b_rtag;
    logic [31:0] mem_a_addr,mem_a_wdata,mem_sw_addr,mem_sw_wdata,mem_b_addr,mem_b_wmask;
    logic [3:0] mem_a_be,mem_sw_be;
    logic [255:0] mem_a_rdata;
    logic [1023:0] mem_b_wdata,mem_b_rdata;
    logic [1:0] n_cvalid,n_cready,n_cwe,n_wvalid,n_wready,n_rvalid;
    logic [1:0][24:0] n_caddr;
    logic [1:0][511:0] n_wdata,n_rdata;
    logic [1:0][63:0] n_wmask;
    logic [1:0][15:0] n_wdone;
    bit dump=0;
    bit fw_active=0, measuring=0;
    logic fw_valid,fw_vertical,fw_consume,fw_done;
    logic [31:0] fw_tag,fw_src,fw_dst,fw_bytes,fw_count,fw_mode,fw_matched,fw_saved;
    logic [63:0] fw_instr;
    wire actual_valid=fw_active ? fw_valid : cmd_valid;
    wire actual_consume=fw_active ? fw_consume : cq_ready;
`ifdef RKV_COPY_RV32
    kv_copy_rv32 frontend (.clk,.resetn(fw_active),.cmd_ready,.cq_valid,.cq_status,.cq_tag,.src_base,.dst_base,
                           .mode(fw_mode),.matched(fw_matched),.saved(fw_saved),.head_count(32'd224),
                           .cmd_valid(fw_valid),.cmd_vertical(fw_vertical),.cq_ready(fw_consume),.done(fw_done),
                           .cmd_tag(fw_tag),.cmd_src(fw_src),.cmd_dst(fw_dst),.cmd_bytes(fw_bytes),
                           .finished_count(fw_count),.instructions(fw_instr));
`else
    assign {fw_valid,fw_vertical,fw_consume,fw_done,fw_tag,fw_src,fw_dst,fw_bytes,fw_count,fw_instr}='0;
`endif

    rkv_kv_copy #(.ENABLE_2D(ENABLE_2D)) copy_engine (
        .cmd_valid(actual_valid),.cq_ready(actual_consume),.cmd_tag(fw_active ? fw_tag : cmd_tag),
        .cmd_vertical(fw_active ? fw_vertical : cmd_vertical),.cmd_src(fw_active ? fw_src : cmd_src),
        .cmd_dst(fw_active ? fw_dst : cmd_dst),.cmd_bytes(fw_active ? fw_bytes : cmd_bytes),.*
    );
    rkv_m1_memory_arbiter arbiter (
        .npu_reset(1'b1), .loader_busy(1'b0), .flush_req(1'b0), .flush_ack(),
        .a_req(1'b0), .a_we(1'b0), .a_addr('0), .a_wdata('0), .a_be('0), .a_rdy(), .a_rvalid(), .a_rdata(),
        .sw_req(1'b0), .sw_addr('0), .sw_wdata('0), .sw_be('0), .sw_rdy(),
        .b_req(1'b0), .b_we(1'b0), .b_tag(1'b0), .b_par(1'b0), .b_addr('0), .b_wdata('0), .b_wmask('0),
        .b_rdy(), .b_rvalid(), .b_rtag(), .b_rdata(), .*
    );
    rkv_m1_native_memory memory (.run_flush(1'b0), .*);
    otpu_native_mem #(.WORDS(32*1024*1024/4),.CHASH(1)) backing (.rst(cold_reset),.run_rst(1'b0), .*);
    string directory;
    longint unsigned cycle=0, start_cycle, end_cycle, src_reads=0, dst_reads=0, writes=0, strobed=0, stalls=0;
    int descs, accepted=0, rejects=0;
    int measured_accepts=0, measured_acks=0;
    longint unsigned first_issue=0,last_ack=0,first_instr=0,last_instr=0,starved=0,cq_wait=0;
    bit completed_measurement=0;
    always @(posedge clk) begin
        cycle<=cycle+1;
        if (!cold_reset) begin
            if (!completed_measurement && (fabric_error || isolated)) $fatal(1,"KV_COPY fault at %0d",cycle);
            if (cycle>100000000) $fatal(1,"KV_COPY watchdog tag=%0d",cmd_tag);
            if (actual_valid && cmd_ready) accepted++;
            if (measuring && measured_acks<descs) begin
                if (measured_accepts>0) begin
                    if (cmd_ready && !actual_valid) starved++;
                    if (cq_valid && !actual_consume) cq_wait++;
                end
                if (actual_valid && cmd_ready) begin
                    if (measured_accepts==0) begin first_issue=cycle;first_instr=fw_instr;end
                    measured_accepts++;
                end
                if (cq_valid && actual_consume) begin
                    last_ack=cycle;last_instr=fw_instr;measured_acks++;
                end
            end
            if (clean_req_valid && clean_req_ready) begin
                if (clean_req_addr[6:0]!=0) $fatal(1,"unaligned KV service request");
                if (clean_req_write) writes++;
                else if (clean_req_addr>=src_base && clean_req_addr<src_limit) src_reads++;
                else if (clean_req_addr>=dst_base && clean_req_addr<dst_limit) dst_reads++;
                else $fatal(1,"KV service read outside windows");
            end
            for (int c=0;c<2;c++) begin
                if (n_cvalid[c] && !n_cready[c]) stalls++;
                if (n_wvalid[c] && n_wready[c]) strobed+=$countones(n_wmask[c]);
            end
        end
    end

    task automatic issue(input int unsigned tag,src,dst,n,input bit vertical,input int status);
        while(!cmd_ready) @(negedge clk);
        cmd_tag=tag;cmd_src=src;cmd_dst=dst;cmd_bytes=n;cmd_vertical=vertical;cmd_valid=1;
        @(negedge clk);cmd_valid=0;cmd_src='1;cmd_dst='1;cmd_bytes=0;cmd_tag=0;
        while(!cq_valid) @(negedge clk);
        if (cq_tag!=tag || cq_status!=status || !transport_idle || !fabric_idle)
            $fatal(1,"KV_COPY completion mismatch tag=%0d status=%0d",tag,cq_status);
        if (status!=0) begin
            rejects++; repeat(2) @(negedge clk);
            if (!cq_valid || cq_tag!=tag || cq_status!=status || cmd_ready) $fatal(1,"rejection not held");
        end
        cq_ready=1; @(negedge clk); cq_ready=0;
    endtask
    initial begin
        int fd;
        int unsigned vertical,src,dst,n;
        if (!$value$plusargs("dir=%s",directory)) $fatal(1,"KV_COPY missing input");
        fd=$fopen({directory,"/copy.txt"},"r");
        if (fd==0 || $fscanf(fd,"%d %h %h %h %h",descs,src_base,src_limit,dst_base,dst_limit)!=5 || descs<1)
            $fatal(1,"invalid KV_COPY header");
        repeat(5) @(negedge clk);cold_reset=0;repeat(3) @(negedge clk);
        issue(0,src_base+1,dst_base,128,0,1);
        issue(0,src_base,dst_base,0,0,1);
        issue(0,src_limit-128,dst_base,129,0,1);
        issue(0,src_base,dst_limit-128,1,1,1);
        issue(0,32'hffffff80,dst_base,256,0,1);
        issue(0,src_base,dst_base,257,1,1);
        if (!ENABLE_2D) issue(0,src_base,dst_base,49,1,1);
        if (src_reads!=0 || dst_reads!=0 || writes!=0) $fatal(1,"invalid descriptor touched memory");
        start_cycle=cycle;measuring=1;
        if ($test$plusargs("cpu_feeder")) begin
`ifdef RKV_COPY_RV32
        if (!$value$plusargs("mode=%d",fw_mode) || !$value$plusargs("matched=%d",fw_matched) ||
            !$value$plusargs("saved=%d",fw_saved)) $fatal(1,"missing firmware test arguments");
        fw_active=1;
        begin
            int seen;
            seen=0;
            while (!fw_done) begin
                @(posedge clk);
                if (fw_valid && cmd_ready) begin
                    if ($fscanf(fd,"%d %h %h %d",vertical,src,dst,n)!=4) $fatal(1,"unexpected firmware descriptor");
                    seen++;
                    if (fw_tag!=seen || fw_vertical!=1'(vertical) || fw_src!=src || fw_dst!=dst || fw_bytes!=n)
                        $fatal(1,"firmware descriptor differs at %0d",seen);
                end
                @(negedge clk);
            end
            if (seen!=descs || fw_count!=descs) $fatal(1,"incomplete firmware sequence");
        end
`else
        $fatal(1,"executable lacks the RV32 feeder");
`endif
        end else begin
        for (int i=0;i<descs;i++) begin
            if ($fscanf(fd,"%d %h %h %d",vertical,src,dst,n)!=4) $fatal(1,"truncated descriptor stream");
            issue(i+1,src,dst,n,1'(vertical),0);
        end
        end
        $fclose(fd);
        end_cycle=cycle;measuring=0;
        for (int c=0;c<2;c++) begin
            if (memory.read_accepted[c]!=backing.n_rd[c] || memory.read_retired[c]!=backing.n_rd[c] ||
                memory.write_accepted[c]!=backing.n_wr[c] || memory.data_accepted[c]!=backing.n_wr[c] ||
                memory.write_retired[c]!=backing.n_wr[c]) $fatal(1,"unretired KV copy");
        end
        if (accepted!=descs+rejects || measured_accepts!=descs || measured_acks!=descs)
            $fatal(1,"descriptor count mismatch");
        $display("COPY_FEEDER %0d %0d %0d %0d %0d",fw_active,last_ack-first_issue+1,starved,cq_wait,last_instr-first_instr);
        fw_active=0;
        $display("COPY_METRICS %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d",descs,end_cycle-start_cycle,
                 src_reads,dst_reads,writes,backing.n_rd[0]+backing.n_rd[1],
                 backing.n_wr[0]+backing.n_wr[1],strobed,stalls,rejects);
        dump=1;@(negedge clk);dump=0;
        completed_measurement=1; platform_error=1;
        @(negedge clk);platform_error=0;cmd_valid=1;repeat(4) @(negedge clk);
        if (!isolated || cmd_ready || accepted!=descs+rejects) $fatal(1,"quarantine reopened");
        $display("KV_COPY_RTL_PASS");$finish;
    end
endmodule
