`timescale 1ns/1ps
module tb_dag_batch;
    import rkv_m1_layout_pkg::*;
    bit clk,clk_f;
    initial forever begin #5 clk_f=0;#5 begin clk=~clk;clk_f=1;end end
    logic cold_reset=1,platform_error=0,valid,ready,error,trap,bus_fault,port_ready,port_error;
    logic [31:0] addr,rdata,wdata,fault_addr,port_read;
    logic [3:0] strb;
    logic [31:0] program_base,program_limit,logits_base,input_table,output_table,first_kv,layer_stride;
    logic [1:0] n_cvalid,n_cready,n_cwe,n_wvalid,n_wready,n_rvalid;
    logic [1:0][24:0] n_caddr;logic [1:0][511:0] n_wdata,n_rdata;logic [1:0][63:0] n_wmask;
    logic [1:0][15:0] n_wdone,actual_done,frozen_done;
    bit hold_final_write=0,held_once=0;
    assign n_wdone=hold_final_write ? frozen_done : actual_done;
    rkv_v2_rv32 #(.FIRMWARE("")) cpu(.clk,.resetn(!cold_reset),.dev_valid(valid),.dev_ready(ready),.dev_error(error),
        .dev_addr(addr),.dev_rdata(rdata),.dev_wdata(wdata),.dev_strb(strb),.trap,.bus_fault,.fault_addr);
    wire device=(addr&32'hffffff80)==32'h41000000;
    wire is_host=(addr&32'hffffffc0)==32'h42000000;
    rkv_batch_port dut(.valid(valid && device),.word_id(addr[6:2]),.ready(port_ready),.error(port_error),.rdata(port_read),
        .port_cq(),.port_idle(),.port_fault(),.port_computing(),.port_completion(),.*);
    otpu_native_mem #(.WORDS(CFG_DRAM_BYTES/4),.CHASH(1),.PHYS(0)) backing(.clk,.rst(cold_reset),
        .run_rst(dut.engine.npu_reset),.n_cvalid,.n_cready,.n_cwe,.n_caddr,.n_wvalid,.n_wready,.n_wdata,
        .n_wmask,.n_rvalid,.n_rdata,.n_wdone(actual_done),.dump(1'b0));
    import "DPI-C" function int n0_host_verdict();
    int tool_at[4],tool_len[4],tool_tokens[4][128],spans[4][28][2],limit,event_id,event_index,scenario,schedule=0;
    logic [3:0] available,announced;
    logic started,cancel_sent,cancel_pending;
    int sink_id,sink_count,dispatches,checks,completions;
    longint unsigned tick,start_tick,start_instr,accepted_at,first_accept,last_cq;
    string dir;
    wire host_wr=valid && ready && is_host && strb==15;
    wire cpu_wait=addr[5:2]==10 && strb==0;
    assign ready=device ? port_ready : (!cpu_wait || |available || cancel_pending || dut.phase==dut.CQ);
    assign error=device ? port_error : !is_host || !(strb==0 || strb==15);
    always_comb begin
        rdata=port_read;
        if(is_host) case(addr[5:2])
            1:rdata={28'd0,available};3:rdata=limit|(schedule<<8);8:rdata=cancel_pending ? (scenario==3 ? 1<<16 : 1<<1) : 0;
            12:rdata=tool_len[event_id];13:rdata=tool_tokens[event_id][event_index];default:rdata=0;
        endcase
    end
    task automatic snapshot(input int s);
        int f;
        f=$fopen($sformatf("%s/slot-%0d.bin",dir,s),"wb");if(!f)$fatal(1,"slot file");
        for(int l=0;l<28;l++)for(int w=0;w<spans[s][l][1]/4;w++)$fwrite(f,"%u",backing.rdw(spans[s][l][0]/4+w));
        $fclose(f);
        f=$fopen($sformatf("%s/logits-%0d.bin",dir,s),"wb");if(!f)$fatal(1,"logits file");
        for(int w=0;w<VOCAB;w++)$fwrite(f,"%u",backing.rdw(logits_base/4+s*VOCAB+w));
        $fclose(f);
    endtask
    logic prev_cq;
    int submitted_op;
    longint unsigned npu_run_cycles,mxu_advances,chunk_wait,scale_wait,row_wait,any_native_stall;
    longint unsigned reads_before,writes_before;
    wire npu_running=!dut.engine.npu.compute.srst && !dut.engine.halted;
`define DAG_MXU dut.engine.npu.compute.u_mxu
    wire has_chunk=`DAG_MXU.f_av && (`DAG_MXU.ck!=0 || `DAG_MXU.cg!=0 || 32'(`DAG_MXU.f_count)>=32'(`DAG_MXU.c_rch));
    wire has_scale=`DAG_MXU.c_unit || (`DAG_MXU.s_av && (`DAG_MXU.ck!=0 || `DAG_MXU.cg!=0 ||
                                                            32'(`DAG_MXU.s_count)>=32'(`DAG_MXU.c_rch)));
    wire mxu_demand=`DAG_MXU.more;
`undef DAG_MXU
    initial begin
        wait(scenario==3 && !cold_reset);
        wait(dut.phase==dut.SCRUB_WRITE && dut.layer==27 && dut.offset==1081344-128);
        @(negedge clk);frozen_done=actual_done;hold_final_write=1;
        wait(dut.engine.memory.write_accepted[0]+dut.engine.memory.write_accepted[1]>
             dut.engine.memory.write_retired[0]+dut.engine.memory.write_retired[1]);
        wait(actual_done!=frozen_done);
        repeat(127)begin @(negedge clk);
            if(dut.phase==dut.CQ || dut.consuming || dut.submitting || dut.gen[0]!=1 || dut.last_tag!=2)
                $fatal(1,"recycled before the scrub's final physical write retired");
        end
        held_once=1;hold_final_write=0;$display("DAG_RETRY_RELEASE %0d %0d",tick,127);
    end
    always @(posedge clk) begin
        tick<=tick+1;
        if(!cold_reset) begin
            if(trap || bus_fault || dut.isolated || (scenario==4 ? tick-accepted_at>200000000 : tick>1200000000))
                $fatal(1,"DAG fault addr=%h state=%0d tag=%0d",fault_addr,dut.phase,dut.last_tag);
            for(int i=0;i<4;i++) if(started && !announced[i] && tick-start_tick>=tool_at[i]) begin
                available[i]<=1;announced[i]<=1;$display("DAG_TOOL %0d %0d",i,tick);
            end
            if((scenario==1 || scenario==3) && !cancel_sent && dut.phase==dut.WAIT_NPU && dut.stage[3][0] &&
               dut.engine.memory.write_accepted[0]>dut.engine.memory.write_retired[0]) begin
                cancel_sent<=1;cancel_pending<=1;$display("DAG_CANCEL_EVENT %0d",tick);
            end
            if(dut.submitting) begin
                accepted_at<=tick;if(dispatches==0)first_accept<=tick;dispatches++;
                if(scenario==4)begin
                    submitted_op<=dut.word_id;
                    reads_before<=backing.n_rd[0]+backing.n_rd[1];writes_before<=backing.n_wr[0]+backing.n_wr[1];
                    npu_run_cycles<=0;mxu_advances<=0;chunk_wait<=0;scale_wait<=0;row_wait<=0;any_native_stall<=0;
                    $display("DAG_BIND %0d %0d %0d %0h %0d %0h %0d %0h %0h %0h %0h %0d %0d %0d %0d",
                        dut.stage[0],dut.word_id,dut.stage[3],dut.stage[1],dut.stage[2],dut.stage[4],dut.binding,
                        dut.stage[5],dut.stage[6],dut.stage[7],dut.stage[8],dut.gen[0],dut.gen[1],dut.gen[2],dut.gen[3]);
                end
                $display("DAG_ACCEPT %0d %0d %0d %0d %0d",dut.stage[0],dut.stage[3],dut.word_id,tick,cpu.cpu.count_instr);
                if(scenario==3)$display("DAG_RETRY_OWNER %0d %0d %0d",dut.stage[0],dut.gen[0],dut.binding);
                $fflush();
            end
            if(scenario==4 && !dut.submitting)begin
                if(npu_running)begin
                    npu_run_cycles<=npu_run_cycles+1;
                    if(dut.engine.npu.compute.mxu_pop)mxu_advances<=mxu_advances+1;
                    else if(mxu_demand)begin
                        if(!has_chunk)chunk_wait<=chunk_wait+1;
                        else if(!has_scale)scale_wait<=scale_wait+1;
                        else row_wait<=row_wait+1;
                    end
                end
                if(|(n_cvalid & ~n_cready))any_native_stall<=any_native_stall+1;
            end
            if(scenario==4 && dut.consuming)$display("DAG_CONSUME %0d %0d %0d",dut.last_tag,tick,cpu.cpu.count_instr);
            prev_cq<=dut.phase==dut.CQ;
            if(dut.phase==dut.CQ && !prev_cq) begin
                if(!dut.drained || dut.engine.memory.write_retired[0]!=backing.n_wr[0] ||
                   dut.engine.memory.write_retired[1]!=backing.n_wr[1] || dut.engine.memory.read_retired[0]!=backing.n_rd[0] ||
                   dut.engine.memory.read_retired[1]!=backing.n_rd[1])$fatal(1,"DAG unretired result");
                last_cq<=tick;completions++;
                $display("DAG_CQ %0d %0d %0d %0d",dut.last_tag,dut.stage[3],dut.status,tick-accepted_at);
                if(scenario==4)begin
                    $display("DAG_SERVICE %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d",dut.last_tag,tick,
                        backing.n_rd[0]+backing.n_rd[1]-reads_before,backing.n_wr[0]+backing.n_wr[1]-writes_before,
                        npu_run_cycles,mxu_advances,chunk_wait,scale_wait,row_wait,any_native_stall);
                    if(submitted_op==24 || !dut.binding[3])begin
                        for(int s=0;s<4;s++)if(dut.stage[3][s])snapshot(s);
                        $display("DAG_GRAPH_CHECK %0d %0d %0d %0h %0h %0h %0h",dut.last_tag,submitted_op,
                            dut.stage[3],dut.tokens[0],dut.tokens[1],dut.tokens[2],dut.tokens[3]);$fflush();
                        if(n0_host_verdict()!=1)$fatal(1,"complete cold graph numerical mismatch");
                    end
                    $fflush();
                end
                if(scenario==0)begin
                    for(int s=0;s<4;s++) if(dut.stage[3][s])snapshot(s);
                    $display("DAG_CHECK %0d %0d",dut.last_tag,dut.stage[3]);$fflush();
                    if(n0_host_verdict()!=1)$fatal(1,"actual CPU-dispatched outputs differ from independent reference");
                    checks++;
                end
                if(scenario==2)begin
                    for(int s=0;s<4;s++)if(dut.stage[3][s])snapshot(s);
                    $display("DAG_COLD_CHECK %0d %0d %0d %0h %0h %0h %0h",dut.last_tag,dut.stage[3],dut.binding,
                        dut.stage[5],dut.stage[6],dut.stage[7],dut.stage[8]);$fflush();
                    if(n0_host_verdict()!=1)$fatal(1,"dynamic cold prefill differs from independent native reference");
                    checks++;
                    if(checks==2)begin $display("DAG_COLD_PREFIX_PASS %0d",checks);$finish;end
                end
                if(scenario==3 && dut.status==0)begin
                    snapshot(0);$display("DAG_RETRY_CHECK %0d %0d",dut.last_tag,dut.gen[0]);$fflush();
                    if(n0_host_verdict()!=1)$fatal(1,"recovered contents differ from clean cold execution");
                end
            end
            if(host_wr)case(addr[5:2])
                0:begin started<=1;start_tick<=tick;start_instr<=cpu.cpu.count_instr;
                    if(scenario==4)$display("DAG_START %0d %0d",tick,cpu.cpu.count_instr);
                end
                4:begin sink_id=wdata;sink_count=0;end
                5:begin $display("DAG_MESSAGE %0d %0d %0d",sink_id,sink_count,wdata);sink_count++;end
                6:begin if(wdata!=sink_count)$fatal(1,"short variable message");$display("DAG_JOIN %0d %0d",sink_id,sink_count);
                    if(scenario==4)$display("DAG_PUBLISHED %0d %0d",sink_id,tick);
                end
                7:for(int i=0;i<4;i++)if(wdata[i])available[i]<=0;
                9:cancel_pending<=0;
                11:event_id=wdata;
                14:event_index=wdata;
                2:begin
                    if(wdata!=32'h600d0002 || dispatches!=completions || (scenario==0 && checks!=dispatches) ||
                       (scenario==3 && (!held_once || dispatches!=4 || dut.gen[0]!=2)))
                        $fatal(1,"failed DAG firmware %h",wdata);
                    $display("DAG_PASS %0d %0d %0d %0d %0d %0d %0d",dispatches,tick-start_tick,last_cq-first_accept,
                        cpu.cpu.count_instr-start_instr,backing.n_rd[0]+backing.n_rd[1],backing.n_wr[0]+backing.n_wr[1],tick);
                    $finish;
                end
                default:;
            endcase
        end
    end
    initial begin
        int fd;
        void'($value$plusargs("schedule=%d",schedule));
        if(!$value$plusargs("dir=%s",dir) || !$value$plusargs("row_limit=%d",limit) ||
           !$value$plusargs("dag_case=%d",scenario))$fatal(1,"DAG inputs");
        fd=$fopen({dir,"/events.txt"},"r");
        if($fscanf(fd,"%h %h %h %h %h %h %h",program_base,program_limit,logits_base,input_table,output_table,first_kv,layer_stride)!=7)
            $fatal(1,"DAG geometry");
        for(int s=0;s<4;s++)begin
            if($fscanf(fd,"%d %d",tool_at[s],tool_len[s])!=2 || tool_len[s]>128)$fatal(1,"tool inputs");
            for(int t=0;t<tool_len[s];t++)if($fscanf(fd,"%d",tool_tokens[s][t])!=1)$fatal(1,"tool token");
            for(int l=0;l<28;l++)if($fscanf(fd,"%h %h",spans[s][l][0],spans[s][l][1])!=2)$fatal(1,"KV layout");
        end
        $fclose(fd);repeat(6)@(negedge clk);cold_reset=0;
    end
endmodule
