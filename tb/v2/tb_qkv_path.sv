`timescale 1ns/1ps
module tb_qkv_path;
    import rkv_m1_layout_pkg::*;
    bit clk,clk_f;
    initial forever begin #5 clk_f=0;#5 begin clk=~clk;clk_f=1;end end
    logic cold_reset=1,platform_error=0,cmd_valid=0,cq_ready=0,cmd_ready,cq_valid,cq_slot,cq_logits_valid,isolated;
    logic [1:0] cq_status;
    logic [31:0] cmd_addr,cmd_insns,cmd_args[8],program_limit,cq_tag,cq_logits_addr;
    logic [1:0] n_cvalid,n_cready,n_cwe,n_wvalid,n_wready,n_rvalid;
    logic [1:0][24:0] n_caddr;logic [1:0][511:0] n_wdata,n_rdata;
    logic [1:0][63:0] n_wmask;logic [1:0][15:0] n_wdone;
    rkv_n0_backend dut(.clk,.clk_f,.cold_reset,.platform_error,.program_base(cmd_addr),.program_limit,.logits_base(0),
        .cmd_valid,.cmd_slot(1'b0),.cmd_logits_valid(1'b0),.cmd_tag(32'd1),.cmd_addr,.cmd_insns,.cmd_logits_addr(0),
        .cmd_args,.cmd_ready,.cq_valid,.cq_ready,.cq_tag,.cq_slot,.cq_logits_valid,.cq_logits_addr,.cq_status,.isolated,
        .n_cvalid,.n_cready,.n_cwe,.n_wvalid,.n_wready,.n_caddr,.n_wdata,.n_wmask,.n_rvalid,.n_rdata,.n_wdone,
        .service_valid(1'b0),.service_write(1'b0),.service_rsp_ready(1'b0),.flush_req(1'b0),.service_addr(0),
        .service_data('0),.service_mask('0),.feedback_addr(0),.service_ready(),.service_rsp_valid(),.service_rsp_error(),
        .flush_ack(),.drained(),.service_rsp_data(),.feedback_store(),.feedback_word());
    otpu_native_mem #(.WORDS(1<<22),.CHASH(1),.PHYS(0)) backing(.clk,.rst(cold_reset),.run_rst(dut.npu_reset),
        .n_cvalid,.n_cready,.n_cwe,.n_caddr,.n_wvalid,.n_wready,.n_wdata,.n_wmask,.n_rvalid,.n_rdata,.n_wdone,.dump(1'b0));
    int ticks,accepted,active,pops,denied,one_full,peer_empty,peer_no_command,peer_other,operand_wait,scale_wait;
    int occupancy[2][65],max_a[2],max_b[2];
`define ADAPTER dut.memory.adapter
`ifdef RKV_STUDY_ORIGINAL
    wire [31:0] effective_qb=`ADAPTER.QD;
`else
    wire [31:0] effective_qb=`ADAPTER.study_qb;
`endif
`define SLICE dut.npu.compute
`define MXU dut.npu.compute.u_mxu
`ifdef RKV_SCALE_QUEUE
    int enqueues=0,dequeues=0,scale_peak=0,a_only=0,a_and_b=0,a_stalled=0;
    logic [31:0] scale_pending[$];
    always @(posedge clk)if(!cold_reset)begin
        if(`SLICE.a_req && `SLICE.a_rdy)begin
            logic [31:0] expected;
            if(!scale_pending.size())$fatal(1,"unknown scale request");
            expected=scale_pending.pop_front();
            if(expected!==`SLICE.a_addr)$fatal(1,"scale request reordered");
            dequeues++;
        end
        if(`SLICE.mxu_areq && `SLICE.mxu_agnt)begin scale_pending.push_back(`SLICE.mxu_aaddr);enqueues++;end
        if(`SLICE.scale_level>scale_peak)scale_peak=`SLICE.scale_level;
        if(`SLICE.a_req && !`SLICE.a_rdy)a_stalled++;
        if(!`SLICE.srst && !dut.halted && `MXU.want_iss && `MXU.need_a && !`SLICE.mxu_agnt)begin
            if(`MXU.need_b && !`SLICE.mxu_bgnt)a_and_b++;else a_only++;
        end
    end
`endif
    always @(posedge clk) begin
        ticks++;
        if(isolated || dut.error || ticks>1500000)$fatal(1,"microkernel failed or timed out");
        if(!cold_reset && !`SLICE.srst && !dut.halted)begin
            active++;
            if(`SLICE.mxu_pop)pops++;
            if(`MXU.more && !`SLICE.mxu_pop) begin
                if(!(`MXU.f_av && (`MXU.ck!=0 || `MXU.cg!=0 || 32'(`MXU.f_count)>=32'(`MXU.c_rch))))operand_wait++;
                else if(!(`MXU.c_unit || (`MXU.s_av && (`MXU.ck!=0 || `MXU.cg!=0 ||
                        32'(`MXU.s_count)>=32'(`MXU.c_rch)))))scale_wait++;
            end
            for(int c=0;c<2;c++) begin
                occupancy[c][`ADAPTER.qb_n[c]]++;
                if(`ADAPTER.qa_n[c]>max_a[c])max_a[c]=`ADAPTER.qa_n[c];
                if(`ADAPTER.qb_n[c]>max_b[c])max_b[c]=`ADAPTER.qb_n[c];
            end
            if(`MXU.want_iss && `MXU.need_b && !`SLICE.mxu_bgnt) begin
                denied++;
                for(int c=0;c<2;c++) if(`ADAPTER.qb_n[c]>=effective_qb && `ADAPTER.qb_n[1-c]<effective_qb) begin
                    one_full++;
                    if(`ADAPTER.qb_n[1-c]==0)peer_empty++;
                    if(!n_cvalid[1-c])peer_no_command++;
                    else if(`ADAPTER.src[1-c]!=`ADAPTER.S_B)peer_other++;
                end
            end
        end
    end
    initial begin
        string dir;
        int fd,data_addr,words;
        if(!$value$plusargs("dir=%s",dir))$fatal(1,"missing QKV fixture");
        fd=$fopen({dir,"/program.txt"},"r");
        if($fscanf(fd,"%h %h %d %h %d",cmd_addr,program_limit,cmd_insns,data_addr,words)!=5)$fatal(1,"bad QKV header");
        $fclose(fd);
        for(int i=0;i<8;i++)cmd_args[i]=0;
        repeat(6)@(negedge clk);cold_reset=0;wait(cmd_ready);@(negedge clk);cmd_valid=1;
        @(posedge clk);accepted=ticks;@(negedge clk);cmd_valid=0;wait(cq_valid);@(negedge clk);
        if(!dut.drained || cq_tag!=1 || cq_status!=0 || dut.memory.read_retired[0]!=backing.n_rd[0] ||
           dut.memory.read_retired[1]!=backing.n_rd[1] || dut.memory.write_retired[0]!=backing.n_wr[0] ||
           dut.memory.write_retired[1]!=backing.n_wr[1])$fatal(1,"QKV unsettled memory");
`ifdef RKV_SCALE_QUEUE
        if(scale_pending.size() || `SLICE.scale_level || enqueues!=dequeues)$fatal(1,"unretired scale address");
        $display("QKV_SCALE %0d %0d %0d %0d %0d %0d %0d",`SLICE.scale_slots,scale_peak,enqueues,dequeues,a_only,a_and_b,a_stalled);
`endif
        fd=$fopen({dir,"/result.f32le"},"wb");if(!fd)$fatal(1,"QKV output");
        for(int w=0;w<words;w++)$fwrite(fd,"%u",backing.rdw(data_addr/4+w));$fclose(fd);
        $display("QKV_RESULT %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d",
            ticks-accepted,active,pops,operand_wait,scale_wait,denied,one_full,peer_empty,peer_no_command,peer_other,
            max_a[0],max_a[1],max_b[0],max_b[1],backing.n_rd[0]+backing.n_rd[1],backing.n_wr[0]+backing.n_wr[1]);
        for(int c=0;c<2;c++)begin
            $write("QKV_OCC %0d",c);for(int j=0;j<=64;j++)$write(" %0d",occupancy[c][j]);$display("");
        end
        $finish;
    end
endmodule
