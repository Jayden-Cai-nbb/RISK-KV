`timescale 1ns/1ps
// Input binding takes place only between drained descriptors. Its first token
// comes from the trace; subsequent inputs are read from the NPU's own output.
module tb_agent_batch #(parameter int WITH_PAGER=0,PAGE_TOKENS=16,REGISTER_MAP=0,FAST_READS=0,LEASE_CHECK=0);
    import rkv_m1_layout_pkg::*;
    bit clk,clk_f;
    initial forever begin #5 clk_f=0;#5 begin clk=~clk;clk_f=1;end end
    logic cold_reset=1,platform_error,cmd_valid=0,cmd_ready,cmd_slot=0,cmd_logits_valid=0,cq_valid,cq_ready=0;
    logic [31:0] cmd_addr,cmd_tag,cmd_insns,cmd_logits_addr=0,cmd_args[8],program_base,program_limit,logits_base;
    logic [31:0] cq_tag,cq_logits_addr;logic cq_slot,cq_logits_valid,isolated;logic [1:0] cq_status;
    logic [1:0] n_cvalid,n_cwe,n_wvalid,n_cready,n_wready,n_rvalid;
    logic [1:0][24:0] n_caddr;logic [1:0][511:0] n_wdata,n_rdata;
    logic [1:0][63:0] n_wmask;logic [1:0][15:0] n_wdone;
    rkv_n0_backend dut(.service_valid(1'b0),.service_write(1'b0),.service_rsp_ready(1'b0),.flush_req(1'b0),
        .service_addr('0),.service_data('0),.service_mask('0),.feedback_addr('0),.service_ready(),.service_rsp_valid(),
        .service_rsp_error(),.flush_ack(),.drained(),.service_rsp_data(),.feedback_store(),.feedback_word(),.*);
    logic [1:0] p_cv,p_cr,p_we,p_wv,p_wr,p_rv;
    logic [1:0][24:0] p_addr;logic [1:0][511:0] p_data,p_rd;logic [1:0][63:0] p_mask;logic [1:0][15:0] p_done;
    otpu_native_mem #(.WORDS(CFG_DRAM_BYTES/4),.CHASH(1),.PHYS(0)) backing(
        .clk,.rst(cold_reset),.run_rst(dut.npu_reset),.n_cvalid(p_cv),.n_cready(p_cr),.n_cwe(p_we),.n_caddr(p_addr),.n_wvalid(p_wv),
        .n_wready(p_wr),.n_wdata(p_data),.n_wmask(p_mask),.n_rvalid(p_rv),.n_rdata(p_rd),.n_wdone(p_done),.dump(1'b0));
    import "DPI-C" function int n0_host_verdict();
    longint unsigned tick=0,pops=0,run=0;
    int spans[4][28][2],starts[4],history[4],row_slot[4],rounds[4];
    int tin,step_addr,tout,n,tagcount;
    logic [3:0] active;
    int page_mode=0,pool_at,pool_size,warm[4],cache_policy=1;
    logic cfg_valid=0,cfg_ready,cfg_error,cfg_private,page_idle;
    logic [1:0] cfg_op,cfg_slot;logic [9:0] cfg_length,cfg_floor,cfg_frame;logic [6:0] cfg_page;
    longint unsigned gather_reads=0,validate_reads=0,scatter_writes=0,scatter_bytes=0,up_reads[2],up_writes[2],direct_pages=0,zero_pages=0;
    if(WITH_PAGER)begin: g_pager
        rkv_native_kv_pager #(.P(PAGE_TOKENS),.REGISTER_MAP(REGISTER_MAP),.FAST_READS(FAST_READS),.LEASE_CHECK(LEASE_CHECK)) pager(.clk,.cold_reset,.cfg_frame_refs(),.mode(2'(page_mode)),.cache_enable(1'(cache_policy)),.active_writers(active),
            .cfg_valid,.cfg_ready,.cfg_error,.cfg_op,.cfg_slot,.cfg_gen(32'd1),.cfg_floor,.cfg_length,.cfg_frame,.cfg_page,.cfg_private,.idle(page_idle),.fault(platform_error),
            .s_cvalid(n_cvalid),.s_cwe(n_cwe),.s_caddr(n_caddr),.s_cready(n_cready),.s_wvalid(n_wvalid),.s_wready(n_wready),
            .s_wdata(n_wdata),.s_wmask(n_wmask),.s_wdone(n_wdone),.s_rdata(n_rdata),.s_rvalid(n_rvalid),
            .m_cvalid(p_cv),.m_cwe(p_we),.m_caddr(p_addr),.m_cready(p_cr),.m_wvalid(p_wv),.m_wready(p_wr),
            .m_wdata(p_data),.m_wmask(p_mask),.m_wdone(p_done),.m_rdata(p_rd),.m_rvalid(p_rv));
        always @(posedge clk)if(pager.req_valid && pager.req_ready)begin
            if(pager.req_write)begin scatter_writes<=scatter_writes+1;scatter_bytes<=scatter_bytes+$countones(pager.req_strobes);end
            else if(pager.is_write[pager.owner])validate_reads<=validate_reads+1;
            else gather_reads<=gather_reads+1;
        end
        always @(posedge clk)begin direct_pages<=direct_pages+64'($countones(pager.direct_read_take));
            zero_pages<=zero_pages+64'($countones(pager.zero_return));end
    end else begin
        assign {p_cv,p_we,p_addr,p_wv,p_data,p_mask}={n_cvalid,n_cwe,n_caddr,n_wvalid,n_wdata,n_wmask};
        assign {n_cready,n_wready,n_rvalid,n_rdata,n_wdone}={p_cr,p_wr,p_rv,p_rd,p_done};
        assign platform_error=0;assign page_idle=1;assign cfg_ready=0;assign cfg_error=0;
    end
    task automatic configure(input int op,s,lo,len,p,f,priv);
        @(negedge clk);cfg_valid=1;cfg_op=2'(op);cfg_slot=2'(s);cfg_floor=10'(lo);cfg_length=10'(len);
        cfg_page=7'(p);cfg_frame=10'(f);cfg_private=1'(priv);
        @(posedge clk);if(!cfg_ready || cfg_error)$fatal(1,"page mapping while NPU outstanding");
        @(negedge clk);cfg_valid=0;
    endtask
    task automatic load_map();
        string dir;int fd,base,stride,slot_bytes,entries,s,p,frame,priv;
        if(!$value$plusargs("mapdir=%s",dir) || !$value$plusargs("page_mode=%d",page_mode))$fatal(1,"missing page input");
        void'($value$plusargs("page_cache=%d",cache_policy));fd=$fopen({dir,"/map.txt"},"r");
        if($fscanf(fd,"%h %h %h %h %h",pool_at,pool_size,base,stride,slot_bytes)!=5 || pool_at!=32'h60000000 ||
           base!=spans[0][0][0] || base!=32'h011ac400 || stride!=spans[0][1][0]-base || stride!=32'h01356000 ||
           slot_bytes!=1081344 || page_mode<0 || page_mode>2)$fatal(1,"unexpected NPU page window");
        for(int i=0;i<4;i++)if($fscanf(fd,"%d",warm[i])!=1)$fatal(1,"warm position");
        for(int i=0;i<4;i++)configure(0,i,warm[i],warm[i],0,0,0);
        if($fscanf(fd,"%d",entries)!=1)$fatal(1,"map entries");
        repeat(entries)begin if($fscanf(fd,"%d %d %d %d",s,p,frame,priv)!=4)$fatal(1,"physical page map");
            configure(1,s,0,1,p,frame,priv);end
        $fclose(fd);
        if(page_mode==2)begin
            for(int i=0;i<4;i++)for(int l=0;l<28;l++)for(int w=0;w<spans[i][l][1]/4;w++)backing.wrw(spans[i][l][0]/4+w,0);
            fd=$fopen({dir,"/frames.bin"},"rb");if($fread(backing.mem_hi,fd,pool_at/4-backing.H,pool_size/4)!=pool_size)$fatal(1,"physical frame image");
            $fclose(fd);
        end
    endtask
    int trace_fd;
    initial begin
        string name;
        if($value$plusargs("kv_writes=%s",name))begin
            trace_fd=$fopen(name,"w");if(!trace_fd)$fatal(1,"cannot open KV write trace");
        end
    end
    for(genvar ch=0;ch<2;ch++)begin: g_write_trace
        int unsigned addresses[$];
        logic [511:0] values[$];
        logic [63:0] masks[$];
        always @(posedge clk)if(trace_fd!=0 && !cold_reset)begin
            int unsigned a,rel,stride,slot_bytes;
            logic [511:0] value;logic [63:0] mask;
            if(n_cvalid[ch] && n_cready[ch] && n_cwe[ch])
                addresses.push_back(backing.lbeat(32'(n_caddr[ch]),ch)<<6);
            if(n_wvalid[ch] && n_wready[ch])begin values.push_back(n_wdata[ch]);masks.push_back(n_wmask[ch]);end
            if(addresses.size() && values.size())begin
                a=addresses.pop_front();value=values.pop_front();mask=masks.pop_front();
                stride=spans[0][1][0]-spans[0][0][0];slot_bytes=spans[0][0][1];rel=a-spans[0][0][0];
                if(a>=spans[0][0][0] && rel/stride<28 && rel%stride<4*slot_bytes)
                    $fdisplay(trace_fd,"%0d %0h %016h %0128h",cmd_tag,a,mask,value);
            end
            if(cq_valid && (addresses.size() || values.size()))$fatal(1,"unmatched native write at CQ");
        end
    end
    always @(posedge clk) begin
        tick<=tick+1;
        if(isolated || dut.error || platform_error || tick>200000000) $fatal(1,"batch backend failed tag=%d",cmd_tag);
        for(int c=0;c<2;c++)if(n_cvalid[c] && n_cready[c])begin
            if(n_cwe[c])up_writes[c]<=up_writes[c]+1;else up_reads[c]<=up_reads[c]+1;
        end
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
        if(page_mode!=2)begin
            f=$fopen($sformatf("%s/slot-%0d.bin",dir,s),"wb");if(!f) $fatal(1,"KV dump");
            for(int l=0;l<28;l++) for(int w=0;w<spans[s][l][1]/4;w++) $fwrite(f,"%u",backing.rdw(spans[s][l][0]/4+w));
            $fclose(f);
        end
        f=$fopen($sformatf("%s/logits-%0d.bin",dir,s),"wb");if(!f) $fatal(1,"logit dump");
        for(int w=0;w<VOCAB;w++) $fwrite(f,"%u",backing.rdw(logits_base/4+s*VOCAB+w));
        $fclose(f);
    endtask
    initial begin
        int fd,step,step_bits,code,insns,s,t;
        longint unsigned t0,r0,w0,p0,n0,pr0,pw0,g0,v0,sw0,sb0,dp0,z0;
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
        if(WITH_PAGER)load_map();
        for(t=1;t<=tagcount;t++) begin
            if($fscanf(fd,"%d %h %h %d %d",step,step_bits,code,insns,n)!=5 || n<1 || n>4) $fatal(1,"descriptor");
            wait(cmd_ready);@(negedge clk);active=0;
            for(int i=0;i<n;i++) begin
                if($fscanf(fd,"%d",s)!=1 || s<0 || s>=4 || active[s] || rounds[s]!=step) $fatal(1,"row");
                row_slot[i]=s;active[s]=1;backing.wrw(tin/4+i,history[s]);
                if(WITH_PAGER)configure(0,s,warm[s]+step,warm[s]+step+1,0,0,0);
            end
            backing.wrw(step_addr/4,step_bits);backing.wrw(step_addr/4+1,step_bits);
            cmd_addr=code;cmd_insns=insns;cmd_tag=t;cmd_valid=1;
            @(posedge clk);if(!cmd_ready) $fatal(1,"dropped descriptor");
            t0=tick;r0=up_reads[0]+up_reads[1];w0=up_writes[0]+up_writes[1];p0=pops;n0=run;
            pr0=backing.n_rd[0]+backing.n_rd[1];pw0=backing.n_wr[0]+backing.n_wr[1];
            g0=gather_reads;v0=validate_reads;sw0=scatter_writes;sb0=scatter_bytes;dp0=direct_pages;z0=zero_pages;
            @(negedge clk);cmd_valid=0;wait(cq_valid);@(posedge clk);
            if(cq_status!=0 || cq_tag!=t || !dut.drained || !page_idle ||
               dut.memory.write_retired[0]!=up_writes[0] || dut.memory.write_retired[1]!=up_writes[1] ||
               dut.memory.read_retired[0]!=up_reads[0] || dut.memory.read_retired[1]!=up_reads[1]) $fatal(1,"invalid batch receipt");
            $display("BATCH_CQ %0d %0d %0d %0d %0d %0d",t,tick-t0,run-n0,pops-p0,
                up_reads[0]+up_reads[1]-r0,up_writes[0]+up_writes[1]-w0);
            if(WITH_PAGER)begin
                $display("BATCH_PHYSICAL %0d %0d %0d %0d %0d %0d %0d",t,backing.n_rd[0]+backing.n_rd[1]-pr0,
                    backing.n_wr[0]+backing.n_wr[1]-pw0,gather_reads-g0,validate_reads-v0,scatter_writes-sw0,scatter_bytes-sb0);
                if(FAST_READS)$display("BATCH_FAST %0d %0d %0d",t,direct_pages-dp0,zero_pages-z0);
                if(page_mode==2)begin
                    int f=$fopen($sformatf("%s/frames-%0d.bin",dir,t),"wb");if(!f)$fatal(1,"physical frame dump");
                    for(int w=0;w<pool_size/4;w++)$fwrite(f,"%u",backing.rdw(pool_at/4+w));
                    $fclose(f);
                    for(int i=0;i<4;i++)for(int l=0;l<28;l++)for(int w=0;w<spans[i][l][1]/4;w++)
                        if(backing.rdw(spans[i][l][0]/4+w)!==0)$fatal(1,"access bypassed the physical page table");
                end
            end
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
