`timescale 1ns/1ps
// Input binding takes place only between drained descriptors. Its first token
// comes from the trace; subsequent inputs are read from the NPU's own output.
module tb_agent_batch;
    import rkv_m1_layout_pkg::*;
    bit clk,clk_f;
    initial forever begin #5 clk_f=0;#5 begin clk=~clk;clk_f=1;end end
    logic cold_reset=1,platform_error=0,cmd_valid=0,cmd_ready,cmd_slot=0,cmd_logits_valid=0,cq_valid,cq_ready=0;
    logic [31:0] cmd_addr,cmd_tag,cmd_insns,cmd_logits_addr=0,cmd_args[8],program_base,program_limit,logits_base;
    logic [31:0] cq_tag,cq_logits_addr;logic cq_slot,cq_logits_valid,isolated;logic [1:0] cq_status;
    logic [1:0] n_cvalid,n_cwe,n_wvalid,n_cready,n_wready,n_rvalid;
    logic [1:0][24:0] n_caddr;logic [1:0][511:0] n_wdata,n_rdata;
    logic [1:0][63:0] n_wmask;logic [1:0][15:0] n_wdone;
    rkv_n0_backend dut(.service_valid(1'b0),.service_write(1'b0),.service_rsp_ready(1'b0),.flush_req(1'b0),
        .service_addr('0),.service_data('0),.service_mask('0),.feedback_addr('0),.service_ready(),.service_rsp_valid(),
        .service_rsp_error(),.flush_ack(),.drained(),.service_rsp_data(),.feedback_store(),.feedback_word(),.*);
    otpu_native_mem #(.WORDS(CFG_DRAM_BYTES/4),.CHASH(1),.PHYS(0)) backing(
        .clk,.rst(cold_reset),.run_rst(dut.npu_reset),.n_cvalid,.n_cready,.n_cwe,.n_caddr,.n_wvalid,.n_wready,.n_wdata,
        .n_wmask,.n_rvalid,.n_rdata,.n_wdone,.dump(1'b0));
    import "DPI-C" function int n0_host_verdict();
    longint unsigned tick=0,pops=0,run=0;
    int spans[4][28][2],starts[4],history[4],row_slot[4],rounds[4];
    int tin,step_addr,tout,n,tagcount;
    logic [3:0] active;
    always @(posedge clk) begin
        tick<=tick+1;
        if(isolated || dut.error || tick>200000000) $fatal(1,"batch backend failed tag=%d",cmd_tag);
        if(!cold_reset && !dut.npu_reset && !dut.halted) begin
            run<=run+1;
            if(dut.npu.compute.mxu_pop) pops<=pops+1;
        end
        for(int c=0;c<2;c++) if(n_cvalid[c] && n_cready[c] && n_cwe[c]) begin
            int unsigned a;
            a=backing.lbeat(32'(n_caddr[c]),c)<<6;
            for(int l=0;l<28;l++) for(int s=0;s<4;s++)
                if(!active[s] && a>=spans[s][l][0] && a<spans[s][l][0]+spans[s][l][1])
                    $fatal(1,"inactive KV write at %h",a);
        end
    end
    task automatic snapshot(input string dir,input int s);
        int f;
        f=$fopen($sformatf("%s/slot-%0d.bin",dir,s),"wb");if(!f) $fatal(1,"KV dump");
        for(int l=0;l<28;l++) for(int w=0;w<spans[s][l][1]/4;w++) $fwrite(f,"%u",backing.rdw(spans[s][l][0]/4+w));
        $fclose(f);
        f=$fopen($sformatf("%s/logits-%0d.bin",dir,s),"wb");if(!f) $fatal(1,"logit dump");
        for(int w=0;w<VOCAB;w++) $fwrite(f,"%u",backing.rdw(logits_base/4+s*VOCAB+w));
        $fclose(f);
    endtask
    initial begin
        int fd,step,step_bits,code,insns,s,t;
        longint unsigned t0,r0,w0,p0,n0;
        string dir;
        if(!$value$plusargs("dir=%s",dir)) $fatal(1,"missing trial dir");
        fd=$fopen({dir,"/descriptors.txt"},"r");
        if($fscanf(fd,"%d %h %h %h %h %h %h",tagcount,program_base,program_limit,logits_base,tin,step_addr,tout)!=7)
            $fatal(1,"batch header");
        for(int i=0;i<4;i++) begin
            if($fscanf(fd,"%h",starts[i])!=1) $fatal(1,"starting input");
            history[i]=starts[i];rounds[i]=0;
            for(int l=0;l<28;l++) if($fscanf(fd,"%h %h",spans[i][l][0],spans[i][l][1])!=2) $fatal(1,"KV spans");
        end
        for(int i=0;i<8;i++) cmd_args[i]=0;
        repeat(6) @(negedge clk);cold_reset=0;
        for(t=1;t<=tagcount;t++) begin
            if($fscanf(fd,"%d %h %h %d %d",step,step_bits,code,insns,n)!=5 || n<1 || n>4) $fatal(1,"descriptor");
            wait(cmd_ready);@(negedge clk);active=0;
            for(int i=0;i<n;i++) begin
                if($fscanf(fd,"%d",s)!=1 || s<0 || s>=4 || active[s] || rounds[s]!=step) $fatal(1,"row");
                row_slot[i]=s;active[s]=1;backing.wrw(tin/4+i,history[s]);
            end
            backing.wrw(step_addr/4,step_bits);backing.wrw(step_addr/4+1,step_bits);
            cmd_addr=code;cmd_insns=insns;cmd_tag=t;cmd_valid=1;
            @(posedge clk);if(!cmd_ready) $fatal(1,"dropped descriptor");
            t0=tick;r0=backing.n_rd[0]+backing.n_rd[1];w0=backing.n_wr[0]+backing.n_wr[1];p0=pops;n0=run;
            @(negedge clk);cmd_valid=0;wait(cq_valid);@(posedge clk);
            if(cq_status!=0 || cq_tag!=t || !dut.drained || dut.memory.write_retired[0]!=backing.n_wr[0] ||
               dut.memory.write_retired[1]!=backing.n_wr[1]) $fatal(1,"invalid batch receipt");
            $display("BATCH_CQ %0d %0d %0d %0d %0d %0d",t,tick-t0,run-n0,pops-p0,
                backing.n_rd[0]+backing.n_rd[1]-r0,backing.n_wr[0]+backing.n_wr[1]-w0);
            for(int i=0;i<n;i++) begin
                s=row_slot[i];t0=history[s];history[s]=backing.rdw(tout/4+i);rounds[s]++;
                $display("BATCH_ROW %0d %0d %0h %0h",t,s,t0,history[s]);snapshot(dir,s);
            end
            $display("BATCH_CHECK %0d",t);$fflush();
            if(n0_host_verdict()!=1) $fatal(1,"ISA/RTL mismatch");
            @(negedge clk);cq_ready=1;@(negedge clk);cq_ready=0;
        end
        $fclose(fd);$display("BATCH_RTL_PASS %0d",tagcount);$finish;
    end
endmodule
