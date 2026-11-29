`timescale 1ns/1ps
module tb_v2_dag_board;
    import rkv_m1_layout_pkg::*;
    bit clk,clk_f;initial forever begin #5 clk_f=0;#5 begin clk=~clk;clk_f=1;end end
    logic cold_reset=1,boot_hold=1,host_reset_request=0,host_idle=1,host_accept_now=0,host_valid=0;
    logic [15:0] host_addr;logic [31:0] host_wdata,host_rdata;logic [3:0] host_wstrb;
    logic host_ready,host_error,host_read_grant,host_write_grant,cpu_reset_pulse,cq_valid,isolated,reset_pending,boot_waiting,trap,test_done;
    logic [31:0] epoch,generation,built_tokens,last_error,test_code;logic [63:0] committed_tasks;logic [1279:0] observation;
    logic [1:0] n_cvalid,n_cwe,n_wvalid,n_cready,n_wready,n_rvalid;logic [1:0][24:0] n_caddr;
    logic [1:0][511:0] n_wdata,n_rdata;logic [1:0][63:0] n_wmask;logic [1:0][15:0] n_wdone,actual_done,frozen_done;
    bit freeze=0;
    assign n_wdone=freeze ? frozen_done : actual_done;
    rkv_v2_dag_board_service #(.FIRMWARE("")) dut(.platform_error(1'b0),.*);
    otpu_native_mem #(.WORDS(CFG_DRAM_BYTES/4),.CHASH(1),.PHYS(0)) backing(.clk,.rst(cold_reset),
        .run_rst(dut.guard.service.engine.npu_reset),.n_cvalid,.n_cwe,.n_cready,.n_caddr,.n_wvalid,.n_wready,.n_wdata,
        .n_wmask,.n_rvalid,.n_rdata,.n_wdone(actual_done),.dump(1'b0));
    import "DPI-C" function int n0_host_verdict();
    int geo[7],tool_at[4],tool_n[4],payload[4][128],spans[4][28][2],scenario,limit,inspect,checks=0;
    string dir;
    longint unsigned tick=0,first,accepted_at,started_at,initial_instr,last_cq,last_ack,logical_reads,logical_writes;
    longint unsigned npu_cycles,pops,chunk_wait,scale_wait,row_wait,native_stall;
    bit prev_cq=0,held_scrub=0;
    task automatic mb(input int word_id,input bit wr,input int value,input bit expect_error,output int got);
        @(negedge clk);host_addr=16'he000+16'(word_id*4);host_valid=1;host_wstrb=wr ? 15 : 0;host_wdata=value;
        @(posedge clk);if(!host_ready || host_error!=expect_error)$fatal(1,"mailbox %0d write=%0d error=%0d expected=%0d",word_id,wr,host_error,expect_error);
        got=host_rdata;@(negedge clk);host_valid=0;
    endtask
    task automatic put(input int w,val);int got;mb(w,1,val,0,got);endtask
    task automatic expect_word(input int w,v);int got;mb(w,0,0,0,got);if(got!=v)$fatal(1,"mailbox %0d returned %h expected %h",w,got,v);endtask
    task automatic snapshot(input int s);
        int f=$fopen($sformatf("%s/slot-%0d.bin",dir,s),"wb");if(!f)$fatal(1,"slot file");
        for(int l=0;l<28;l++)for(int w=0;w<spans[s][l][1]/4;w++)$fwrite(f,"%u",backing.rdw(spans[s][l][0]/4+w));
        $fclose(f);f=$fopen($sformatf("%s/logits-%0d.bin",dir,s),"wb");if(!f)$fatal(1,"logits file");
        for(int w=0;w<VOCAB;w++)$fwrite(f,"%u",backing.rdw(geo[2]/4+s*VOCAB+w));$fclose(f);
    endtask
`define BD_PORT dut.guard.service
`define BD_SLICE dut.guard.service.engine.npu.compute
`define BD_MXU dut.guard.service.engine.npu.compute.u_mxu
    wire k_ready=`BD_MXU.f_av && (`BD_MXU.ck!=0 || `BD_MXU.cg!=0 || 32'(`BD_MXU.f_count)>=32'(`BD_MXU.c_rch));
    wire scale_ready=`BD_MXU.c_unit || (`BD_MXU.s_av && (`BD_MXU.ck!=0 || `BD_MXU.cg!=0 || 32'(`BD_MXU.s_count)>=32'(`BD_MXU.c_rch)));
    always @(posedge clk)begin
        tick<=tick+1;
        if(!cold_reset)begin
            if(isolated || trap || tick-accepted_at>200000000)$fatal(1,"DAG board fault %h phase=%d state=%d tag=%d",last_error,dut.phase,dut.guard.state,dut.last_tag);
            if(dut.workflow_begin)begin started_at<=tick;initial_instr<=dut.processor.cpu.count_instr;
                if(scenario==0)$display("DAG_START %0d %0d",tick,dut.processor.cpu.count_instr);end
            for(int i=0;i<4;i++)if(dut.events.released_now[i] && scenario==0)$display("DAG_TOOL %0d %0d",i,tick);
            if(dut.command_accept)begin
                accepted_at<=tick;if(committed_tasks==0)first<=tick;
                logical_reads<=dut.reads;logical_writes<=dut.writes;npu_cycles<=0;pops<=0;chunk_wait<=0;scale_wait<=0;row_wait<=0;native_stall<=0;
                if(scenario==0)begin
                    $display("DAG_BIND %0d %0d %0d %0h %0d %0h %0d %0h %0h %0h %0h %0d %0d %0d %0d",
                       `BD_PORT.stage[0],dut.guard.p_word,`BD_PORT.stage[3],`BD_PORT.stage[1],`BD_PORT.stage[2],`BD_PORT.stage[4],`BD_PORT.binding,
                       `BD_PORT.stage[5],`BD_PORT.stage[6],`BD_PORT.stage[7],`BD_PORT.stage[8],`BD_PORT.gen[0],`BD_PORT.gen[1],`BD_PORT.gen[2],`BD_PORT.gen[3]);
                    $display("DAG_ACCEPT %0d %0d %0d %0d %0d",`BD_PORT.stage[0],`BD_PORT.stage[3],dut.guard.p_word,tick,dut.processor.cpu.count_instr);
                end else $display("BOARD4_ISSUE %0d %0d %0d %0d",`BD_PORT.stage[0],dut.guard.p_word,`BD_PORT.stage[3],tick);
                $fflush();
            end else begin
                if(!`BD_SLICE.srst && !`BD_PORT.engine.halted)begin
                    npu_cycles<=npu_cycles+1;
                    if(`BD_SLICE.mxu_pop)pops<=pops+1;
                    else if(`BD_MXU.more)begin
                        if(!k_ready)chunk_wait<=chunk_wait+1;else if(!scale_ready)scale_wait<=scale_wait+1;else row_wait<=row_wait+1;
                    end
                end
                if(|(n_cvalid & ~n_cready))native_stall<=native_stall+1;
            end
            prev_cq<=cq_valid;
            if(cq_valid && !prev_cq)begin
                if(dut.writes!=dut.retired || dut.reads!=backing.n_rd[0]+backing.n_rd[1] || dut.retired!=backing.n_wr[0]+backing.n_wr[1])
                    $fatal(1,"unretired DAG board CQ");
                last_cq<=tick;
                if(scenario==0)begin
                    $display("DAG_CQ %0d %0d %0d %0d",dut.last_tag,dut.active_mask,dut.completion,tick-accepted_at);
                    $display("DAG_SERVICE %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d",dut.last_tag,tick,dut.reads-logical_reads,
                        dut.writes-logical_writes,npu_cycles,pops,chunk_wait,scale_wait,row_wait,native_stall);
                    if(dut.active_scrub || !dut.active_binding[3])begin
                        for(int s=0;s<4;s++)if(dut.active_mask[s])snapshot(s);
                        $display("DAG_GRAPH_CHECK %0d %0d %0d %0h %0h %0h %0h",dut.last_tag,dut.active_scrub?24:9,dut.active_mask,
                            `BD_PORT.tokens[0],`BD_PORT.tokens[1],`BD_PORT.tokens[2],`BD_PORT.tokens[3]);$fflush();
                        if(n0_host_verdict()!=1)$fatal(1,"cold graph board contents differ");
                    end
                end else if(scenario==2 && dut.completion==0)begin
                    snapshot(0);$display("BOARD4_RETRY_CHECK %0d %0d",dut.last_tag,dut.generations[0]);$fflush();
                    if(n0_host_verdict()!=1)$fatal(1,"wrong recovered board state");
                end
            end
            if(dut.ack_take)begin last_ack<=tick;if(scenario==0)$display("DAG_CONSUME %0d %0d %0d",dut.last_tag,tick,dut.processor.cpu.count_instr);end
            if(scenario==0 && dut.cpu_valid && dut.app && dut.cpu_ready && !dut.cpu_error && dut.cpu_strb==15)case(dut.cpu_addr[5:2])
                5:$display("DAG_MESSAGE %0d %0d %0d",dut.events.sink_id,dut.events.sink_count,dut.cpu_wdata);
                6:begin $display("DAG_JOIN %0d %0d",dut.events.sink_id,dut.cpu_wdata);$display("DAG_PUBLISHED %0d %0d",dut.events.sink_id,tick);end
                default:;
            endcase
            if(scenario==0 && dut.workflow_finish)
                $display("DAG_PASS %0d %0d %0d %0d %0d %0d %0d",committed_tasks,tick-started_at,last_cq-first,
                    dut.processor.cpu.count_instr-initial_instr,dut.reads,dut.writes,tick);
        end
    end
    initial begin
        wait(scenario==1 || scenario==2);wait(`BD_PORT.phase==`BD_PORT.SCRUB_WRITE && `BD_PORT.layer==27 && `BD_PORT.offset==1081344-128);
        @(negedge clk);frozen_done=actual_done;freeze=1;wait(dut.writes>dut.retired);wait(actual_done!=frozen_done);
        repeat(127)begin @(negedge clk);if(cq_valid || dut.port_idle || cpu_reset_pulse || epoch!=1 || host_write_grant ||
                dut.slot_state[scenario==1 ? 1 : 0]!=2 || (scenario==1 && !reset_pending))$fatal(1,"premature DAG slot recovery");end
        held_scrub=1;freeze=0;
    end
`undef BD_PORT
`undef BD_SLICE
`undef BD_MXU
    initial begin
        int fd,got;
        scenario=0;limit=4;inspect=0;
        if(!$value$plusargs("dir=%s",dir))$fatal(1,"missing runtime");
        void'($value$plusargs("board_case=%d",scenario));void'($value$plusargs("row_limit=%d",limit));void'($value$plusargs("inspect=%d",inspect));
        fd=$fopen({dir,"/events.txt"},"r");for(int j=0;j<7;j++)if($fscanf(fd,"%h",geo[j])!=1)$fatal(1,"geometry");
        for(int i=0;i<4;i++)begin
            if($fscanf(fd,"%d %d",tool_at[i],tool_n[i])!=2 || tool_n[i]>128)$fatal(1,"tool");
            for(int j=0;j<tool_n[i];j++)if($fscanf(fd,"%d",payload[i][j])!=1)$fatal(1,"token");
            for(int l=0;l<28;l++)if($fscanf(fd,"%h %h",spans[i][l][0],spans[i][l][1])!=2)$fatal(1,"layout");
        end
        $fclose(fd);repeat(6)@(negedge clk);cold_reset=0;
        expect_word(0,32'h52444732);mb(2,1,1,1,got);
        for(int j=0;j<7;j++)put(4+j,geo[j]);
        for(int i=0;i<4;i++)begin
            put(16,i);put(17,tool_at[i]);for(int j=0;j<tool_n[i];j++)put(18,payload[i][j]);put(19,tool_n[i]);
        end
        put(20,32'h1f0|limit);put(1,inspect);put(22,1);
        if(scenario==2)begin put(14,1);put(15,1<<16);put(60,1);put(61,0);put(62,1);end
        host_idle=0;put(2,1);boot_hold=0;host_idle=1;host_accept_now=1;repeat(13)@(negedge clk);
        if(dut.execute || host_write_grant)$fatal(1,"host barrier");host_accept_now=0;
        if(scenario==1)begin
            wait(dut.computing && dut.active_mask==2 && dut.writes>dut.retired);@(negedge clk);host_reset_request=1;
            @(negedge clk);host_reset_request=0;wait(cpu_reset_pulse);@(negedge clk);
            if(!held_scrub || epoch!=2 || !boot_waiting || host_write_grant || dut.writes!=dut.retired ||
               dut.generations[1]!=1 || committed_tasks!=2)$fatal(1,"failed four-slot recovery");
            for(int s=0;s<4;s++)begin
                if(dut.slot_state[s]!=0)$fatal(1,"slot still owned");
                for(int l=0;l<28;l++)for(int w=0;w<spans[s][l][1]/4;w++)if(backing.rdw(spans[s][l][0]/4+w)!==0)$fatal(1,"uncleared KV");
            end
            mb(2,1,1,1,got);put(2,2);do @(posedge clk);while(!dut.ack_take);@(negedge clk);
            if(epoch!=2 || dut.generations[1]!=2 || dut.active_mask!=2 || dut.active_binding!=12 || dut.last_tag!=3 ||
               dut.slot_state[1]!=1 || dut.writes!=dut.retired)$fatal(1,"new firmware used old identity");
            snapshot(1);$display("BOARD4_RESET_CHECK 3 1 2");$fflush();if(n0_host_verdict()!=1)$fatal(1,"reboot changed actual cold KV");
            $display("BOARD4_RESET_PASS %0d %0d %0d %0d %0d",epoch,dut.generations[1],committed_tasks,127,dut.retired);$finish;
        end else begin
            while(!test_done)begin @(negedge clk);
                if(dut.inspect && !dut.released)begin
                    checks++;mb(11,1,dut.last_tag+1,1,got);host_idle=0;put(11,dut.last_tag);
                    repeat(5)begin @(negedge clk);if(dut.ack_take || host_read_grant)$fatal(1,"outstanding host probe");end
                    host_idle=1;
                end
            end
            wait(dut.pmu_valid);expect_word(35,32'h600d0002);
            if(dut.device_cycles!=last_cq-first || dut.through_consume_cycles!=last_ack-first || dut.writes!=dut.retired)$fatal(1,"DAG board PMU");
            if(scenario==2)begin
                expect_word(26,2);put(24,1);put(25,0);expect_word(27,1);expect_word(28,1372);
                if(!held_scrub || !dut.injected || !dut.inject_debt || committed_tasks!=4 || dut.generations[0]!=2)$fatal(1,"incomplete retry");
                $display("BOARD4_RETRY_PASS %0d %0d %0d %0d %0d",committed_tasks,dut.generations[0],dut.inject_debt,127,checks);
            end else begin
                expect_word(26,(1<<10)|(1<<11)|(1<<15));
                for(int j=0;j<3;j++)begin put(24,j==2 ? 15 : 10+j);put(25,0);expect_word(27,1);expect_word(28,j==0 ? 24 : 19);end
                $display("BOARD4_GRAPH_PASS %0d %0d %0d %0d",committed_tasks,dut.device_cycles,checks,dut.retired);
            end
            $finish;
        end
    end
endmodule
