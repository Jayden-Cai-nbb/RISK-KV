`timescale 1ns/1ps
module tb_w1_runtime #(parameter int unsigned MAX_ROWS=4);
    import rkv_m1_layout_pkg::*;
    bit clk,clk_f;
    initial forever begin #5 clk_f=0; #5 begin clk=~clk;clk_f=1;end end
    logic cold_reset=1,platform_error=0;
    logic [31:0] program_base,program_limit,logits_base,feedback_base,first_kv,layer_stride;
    logic [31:0] gf,scratch_end,layer_bytes,tool_delay[2],reducer_table,message_addr[2],message_word[2];
    bit [1:0] message_written=0,message_read=0;
    logic cmd_valid,cmd_slot,cmd_emit,cmd_ready,cancel_valid,cancel_slot,cancel_take,cancel_pending;
    logic [1:0] cmd_op,cq_status,slot_state[2];
    logic [31:0] cmd_tag,cmd_gen,cmd_peer_gen,cmd_pos,cmd_count,cmd_addr,cmd_insns,cmd_logits_addr;
    logic [31:0] cancel_tag,cancel_gen,cq_tag,cq_gen,cq_token,ack_tag,ack_gen,generation[2],committed[2];
    logic cq_valid,cq_slot,cq_has_token,ack_valid,ack_slot,ack_take,isolated;
    logic [1:0] n_cvalid,n_cwe,n_wvalid,n_cready,n_wready,n_rvalid;
    logic [1:0][24:0] n_caddr;
    logic [1:0][511:0] n_wdata,n_rdata;
    logic [1:0][63:0] n_wmask;
    logic [1:0][15:0] n_wdone,actual_wdone,frozen_wdone;
    bit hold_retirement=0;
    assign n_wdone=hold_retirement ? frozen_wdone : actual_wdone;
    logic workflow_start,workflow_finish,pmu_valid;
    logic [63:0] pmu_device_cycles,pmu_with_tools_cycles,pmu_to_consume_cycles,pmu_firmware_cycles;
    rkv_workflow_backend #(.MAX_ROWS(MAX_ROWS)) dut(.workflow_begin(workflow_start),.workflow_end(workflow_finish),.*);
    otpu_native_mem #(.WORDS(CFG_DRAM_BYTES/4),.CHASH(1),.PHYS(0)) backing(
        .clk,.rst(cold_reset),.run_rst(dut.core.npu_reset),.n_cvalid,.n_cready,.n_cwe,.n_caddr,
        .n_wvalid,.n_wready,.n_wdata,.n_wmask,.n_rvalid,.n_rdata,.n_wdone(actual_wdone),.dump(1'b0));
    logic bus_valid,bus_ready,bus_error,token_event;
    logic [31:0] bus_wdata,bus_rdata,token_value;
    logic [4:0] bus_word;
    logic [3:0] bus_strb;
    logic [1:0] tool_ready=0;
    logic [1:0] restore_mode;
    logic segment_valid,segment_ready;
    logic [31:0] segment_offset,segment_shape;
    logic mm_cancel,mm_slot,inject_cancel=0;
    logic [31:0] mm_tag,mm_gen,inject_tag,inject_gen;
    logic inject_slot;
    assign cancel_valid=mm_cancel || inject_cancel;
    assign cancel_tag=inject_cancel ? inject_tag : mm_tag;
    assign cancel_gen=inject_cancel ? inject_gen : mm_gen;
    assign cancel_slot=inject_cancel ? inject_slot : mm_slot;
    rkv_context_mmio port(.cancel_valid(mm_cancel),.cancel_slot(mm_slot),.cancel_tag(mm_tag),.cancel_gen(mm_gen),.*);
    w1_rv32 processor(.resetn(!cold_reset),.*);
    import "DPI-C" function int n0_host_verdict();
    string directory;
    int fd,inject_case,hold_cycles;
    longint unsigned cycle=0,start_cycle,accepted_at,cq_at,accept_reads,accept_writes,first_cycle,last_ack_cycle,finish_cycle;
    longint unsigned fault_at,release_at;
    logic started=0,previous_cq=0,inject_armed=0,freeze_seen=0;
    int unsigned saved_slot,saved_op,saved_pos,saved_count,saved_code,saved_insns,saved_logits;
    int accepted_count=0,ack_count=0,token_count=0,check_count=0;
`define W1_SLICE dut.core.npu.compute
`define W1_MXU dut.core.npu.compute.u_mxu
    w1_prefill_monitor npu_profile(.clk,.resetn(!cold_reset),.accept(cmd_valid && cmd_ready),.cq_valid,.tag(cq_tag),
        .npu_run(!`W1_SLICE.srst && !dut.core.halted),.mxu_more(`W1_MXU.more),.mxu_pop(`W1_SLICE.mxu_pop),
        .chunk_ready(`W1_MXU.f_av && (`W1_MXU.ck!=0 || `W1_MXU.cg!=0 || 32'(`W1_MXU.f_count)>=32'(`W1_MXU.c_rch))),
        .scale_ready(`W1_MXU.c_unit || (`W1_MXU.s_av && (`W1_MXU.ck!=0 || `W1_MXU.cg!=0 ||
                     32'(`W1_MXU.s_count)>=32'(`W1_MXU.c_rch)))),
        .row_credit(`W1_MXU.ck!=0 || 32'(`W1_MXU.rows_live)+32'(`W1_MXU.rows_p)<`W1_MXU.RF),
        .issue_wait_b(`W1_MXU.want_iss && `W1_MXU.need_b && !`W1_SLICE.mxu_bgnt),
        .issue_wait_a(`W1_MXU.want_iss && `W1_MXU.need_a && !`W1_SLICE.mxu_agnt),
        .bq_full0(dut.core.memory.adapter.qb_n[0]>=dut.core.memory.adapter.QD),
        .bq_full1(dut.core.memory.adapter.qb_n[1]>=dut.core.memory.adapter.QD),
        .tmem_mxu_deny(`W1_SLICE.lose_mxu),.native_read(n_cvalid & n_cready & ~n_cwe),
        .native_stall(n_cvalid & ~n_cready),
        .beat0(26'(backing.lbeat(32'(n_caddr[0]),0))),.beat1(26'(backing.lbeat(32'(n_caddr[1]),1))),
        .mxu_b_take(`W1_SLICE.mxu_breq && `W1_SLICE.mxu_bgnt),.mxu_b_beat(26'(`W1_SLICE.mxu_baddr>>4)));
`undef W1_MXU
`undef W1_SLICE
    w1_restore_monitor profile(.clk,.resetn(!cold_reset),.workflow_start,.workflow_finish,
        .accept(cmd_valid && cmd_ready),.op(cmd_op),.cq_valid,.cq_tag,.bus_valid,.bus_ready,.bus_word,
        .segment_valid,.segment_ready,.copy_accept(dut.maintenance.copy.cmd_valid && dut.maintenance.copy_ready),
        .copy_vertical(dut.maintenance.copy.cmd_vertical),.request_accept(dut.req_valid && dut.req_ready),
        .request_write(dut.req_write),.request_addr(dut.req_addr),.request_mask(dut.req_mask),
        .source_read(dut.req_addr>=dut.maintenance.source && dut.req_addr<dut.maintenance.source+layer_bytes),
        .flush_complete(dut.flush_req && dut.flush_ack),.data_take(n_wvalid & n_wready),.data_mask(n_wmask),
        .instructions(processor.cpu.count_instr),.retired_reads(backing.n_rd[0]+backing.n_rd[1]),
        .retired_writes(backing.n_wr[0]+backing.n_wr[1]));

    function automatic bit writable(input int unsigned addr);
        if(saved_op==1 && (addr<gf || (addr>=logits_base && addr<scratch_end) ||
                           (addr>>6)==(feedback_base>>6))) return 1;
        if(saved_op==1 && (addr>>6)==(message_addr[saved_slot]>>6)) return 1;
        for(int l=0;l<28;l++) begin
            if(addr>=first_kv+l*layer_stride+saved_slot*layer_bytes &&
               addr< first_kv+l*layer_stride+(saved_slot+1)*layer_bytes) return 1;
        end
        return 0;
    endfunction
    task automatic write_range(input int file,input int unsigned addr,input int unsigned bytes);
        for(int i=0;i<int'(bytes/4);i++) $fwrite(file,"%u",backing.rdw(int'(addr/4)+i));
    endtask
    task automatic snapshot(input int tag,input int s);
        int file;
        file=$fopen($sformatf("%s/kv-%0d-%0d.bin",directory,tag,s),"wb");
        if(!file) $fatal(1,"W1 KV snapshot");
        for(int l=0;l<28;l++) write_range(file,first_kv+l*layer_stride+s*layer_bytes,layer_bytes);
        $fclose(file);
    endtask
    task automatic check_retired;
        if(!dut.drained) $fatal(1,"CQ published with an unsettled shared fabric");
        for(int c=0;c<2;c++) begin
            if(dut.core.memory.read_accepted[c]!=dut.core.memory.read_retired[c] ||
               dut.core.memory.read_retired[c]!=backing.n_rd[c] ||
               dut.core.memory.write_accepted[c]!=backing.n_wr[c] ||
               dut.core.memory.data_accepted[c]!=backing.n_wr[c] ||
               dut.core.memory.write_retired[c]!=backing.n_wr[c]) $fatal(1,"W1 retirement mismatch channel %d",c);
        end
    endtask
    always @(posedge clk) begin
        int file;
        longint unsigned reads,writes;
        cycle<=cycle+1;
        if(!cold_reset) begin
            if(isolated || platform_error || dut.core.transport_error || dut.core.error)
                $fatal(1,"W1 isolated or NPU error tag=%0d cycle=%0d",cq_tag,cycle);
            if(cycle>1000000000 || (accepted_count!=0 && cycle-accepted_at>120000000))
                $fatal(1,"W1 watchdog tag=%0d",cq_tag);
            if(workflow_start) begin
                if(started) $fatal(1,"second workflow start");
                started<=1;start_cycle<=cycle;$display("W1_START %0d",cycle);$fflush();
            end
            for(int i=0;i<2;i++) if(started && !tool_ready[i] && cycle-start_cycle>=tool_delay[i]) begin
                tool_ready[i]<=1;$display("W1_TOOL %0d %0d",i,cycle);
            end
            if(cycle[22:0]==0) begin $display("W1_PROGRESS %0d %0d",cq_tag,cycle);$fflush();end
            reads=backing.n_rd[0]+backing.n_rd[1];writes=backing.n_wr[0]+backing.n_wr[1];
            for(int c=0;c<2;c++) if(n_cvalid[c] && n_cready[c] && n_cwe[c] &&
                !writable(backing.lbeat(32'(n_caddr[c]),c)<<6))
                $fatal(1,"W1 protected write tag=%0d ch=%0d",cq_tag,c);
            if(cmd_valid && cmd_ready) begin
                if(accepted_count==0) first_cycle<=cycle;
                saved_slot<=cmd_slot;saved_op<=cmd_op;saved_pos<=cmd_pos;saved_count<=cmd_count;
                saved_code<=cmd_addr;saved_insns<=cmd_insns;saved_logits<=cmd_logits_addr;
                accept_reads<=reads;accept_writes<=writes;accepted_at<=cycle;accepted_count++;
                $display("W1_ACCEPT %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d",
                         cmd_tag,cmd_op,cmd_slot,cmd_gen,cmd_peer_gen,cmd_pos,cmd_count,cmd_addr,cmd_insns,cmd_logits_addr,cmd_emit,cycle);
                $fflush();
            end
            if(dut.core.launch) begin
                if(dut.core.loader_addr!=saved_code || dut.core.loader_count!=saved_insns) $fatal(1,"wrong W1 program");
                for(int i=0;i<int'(saved_insns)*8;i++)
                    if(dut.core.npu.compute.u_seq.u_imem.g_auto.mem[i/32][(i%32)*32+:32] !==
                       backing.rdw(int'(saved_code/4)+i)) $fatal(1,"W1 IMEM differs tag=%0d word=%0d",cq_tag,i);
            end
            for(int w=0;w<2;w++) begin
                if(dut.core.b_req && dut.core.b_rdy && dut.core.b_we &&
                   dut.core.b_addr+32'(message_addr[w][6:2])==(message_addr[w]>>2) &&
                   dut.core.b_wmask[message_addr[w][6:2]]) begin
                    if(message_written[w] || saved_slot!=w || saved_op!=1) $fatal(1,"wrong message producer");
                    message_written[w]<=1;
                    message_word[w]<=dut.core.b_wdata[32*message_addr[w][6:2]+:32];
                    $display("W1_MESSAGE_WRITE %0d %0d %0d %0d",w,cq_tag,
                             dut.core.b_wdata[32*message_addr[w][6:2]+:32],cycle);$fflush();
                end
                if(token_count>=4 && saved_op==1 && saved_pos<=((message_addr[w]-reducer_table)>>2) &&
                   ((message_addr[w]-reducer_table)>>2)<saved_pos+saved_count &&
                   dut.core.b_req && dut.core.b_rdy && !dut.core.b_we &&
                   (dut.core.b_addr>>5)==(message_addr[w]>>7) && !message_read[w]) begin
                    if(message_written!=3 || backing.rdw(message_addr[w]>>2)!==message_word[w])
                        $fatal(1,"Reducer read an unpublished Worker result");
                    message_read[w]<=1;
                    $display("W1_MESSAGE_READ %0d %0d %0d %0d",w,cq_tag,backing.rdw(message_addr[w]>>2),cycle);
                end
            end
            if(cancel_take) begin fault_at<=cycle;$display("W1_CANCEL %0d %0d %0d %0d",cq_tag,cycle,
                dut.core.memory.write_accepted[0]+dut.core.memory.write_accepted[1],
                dut.core.memory.write_retired[0]+dut.core.memory.write_retired[1]);$fflush();end
            if(hold_retirement && freeze_seen && (cmd_ready || cq_valid || ack_take || slot_state[inject_slot]!=1 ||
               generation[inject_slot]!=inject_gen || committed[inject_slot]!=0))
                $fatal(1,"cancelled slot reusable or published before delayed retirement");
            previous_cq<=cq_valid;
            if(cq_valid && !previous_cq) begin
                check_retired();cq_at<=cycle;
                $display("W1_CQ %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d",
                         cq_tag,cq_slot,cq_gen,cq_status,cq_has_token,cq_token,cycle,
                         reads-accept_reads,writes-accept_writes,slot_state[cq_slot],generation[cq_slot],committed[cq_slot]);
                if(cq_has_token || saved_op==2 || (saved_op==3 && cq_status==0)) begin
                    snapshot(cq_tag,0);snapshot(cq_tag,1);
                    if(cq_has_token) begin
                        file=$fopen($sformatf("%s/logits-%0d.bin",directory,cq_tag),"wb");
                        if(!file) $fatal(1,"W1 logits snapshot");
                        write_range(file,saved_logits,VOCAB*4);$fclose(file);
                    end
                    $display("W1_CHECK %0d",cq_tag);$fflush();
                    if(n0_host_verdict()!=1) $fatal(1,"W1 numerical check failed tag=%0d",cq_tag);
                    check_count++;
                end
                $fflush();
            end
            if(ack_take) begin last_ack_cycle<=cycle;ack_count++;$display("W1_ACK %0d %0d",cq_tag,cycle);end
            if(token_event) begin token_count++;$display("W1_TOKEN %0d %0d %0d",token_count,token_value,cycle);end
            if(workflow_finish) begin
                if(accepted_count!=ack_count || token_count!=6 || tool_ready!=3 || message_written!=3 || message_read!=3 ||
                   (inject_case!=0 && (!freeze_seen || release_at<=fault_at))) $fatal(1,"incomplete W1");
                finish_cycle<=cycle;
            end
        end
    end
    always @(negedge clk) if(pmu_valid) begin
        if(pmu_device_cycles!=cq_at-first_cycle || pmu_with_tools_cycles!=cq_at-start_cycle ||
           pmu_to_consume_cycles!=last_ack_cycle-first_cycle || pmu_firmware_cycles!=finish_cycle-start_cycle)
            $fatal(1,"device PMU differs from independent transaction scoreboard");
        $display("W1_PMU %0d %0d %0d %0d",pmu_device_cycles,pmu_with_tools_cycles,pmu_to_consume_cycles,pmu_firmware_cycles);
        $display("W1_FINISH %0d %0d %0d %0d",finish_cycle,accepted_count,ack_count,check_count);
        $finish;
    end
    initial begin
        if(!$value$plusargs("dir=%s",directory)) $fatal(1,"missing W1 data");
        fd=$fopen({directory,"/geometry.txt"},"r");
        if(!fd || $fscanf(fd,"%h %h %h %h %h %h %h %h %h %d %d %h %h %h",program_base,program_limit,
             logits_base,feedback_base,first_kv,layer_stride,gf,scratch_end,layer_bytes,tool_delay[0],tool_delay[1],
             reducer_table,message_addr[0],message_addr[1])!=14)
             $fatal(1,"invalid W1 image layout");
        $fclose(fd);
        inject_case=0;hold_cycles=2048;restore_mode=0;
        void'($value$plusargs("restore_mode=%d",restore_mode));
        $display("W1_RESTORE_MODE %0d",restore_mode);
        void'($value$plusargs("inject_cancel=%d",inject_case));
        repeat(5) @(negedge clk);
        if(backing.rdw(message_addr[0]>>2)!==32'h7fc0c0de || backing.rdw(message_addr[1]>>2)!==32'h7fc0c0de)
            $fatal(1,"Reducer message operands must start poisoned");
        cold_reset=0;
        if(inject_case) begin
            // Freeze the real native visibility notice before the first restore write.
            do @(negedge clk); while(!(cmd_valid && cmd_ready && cmd_op==2));
            inject_tag=cmd_tag;inject_slot=cmd_slot;inject_gen=cmd_gen;
            frozen_wdone=actual_wdone;hold_retirement=1;
            do @(negedge clk); while(actual_wdone==frozen_wdone);
            if(dut.core.memory.write_accepted[0]+dut.core.memory.write_accepted[1] <=
               dut.core.memory.write_retired[0]+dut.core.memory.write_retired[1]) $fatal(1,"cancel injection missed outstanding write");
            freeze_seen=1;inject_cancel=1;
            @(posedge clk);if(!cancel_take) $fatal(1,"matching cancellation refused");
            @(negedge clk);inject_cancel=0;
            repeat(hold_cycles) @(negedge clk);
            if(!cancel_pending || dut.drained) $fatal(1,"retirement barrier bypassed");
            release_at=cycle;
            $display("W1_RELEASE_NOTICE %0d %0d %0d",inject_tag,cycle,hold_cycles);$fflush();
            hold_retirement=0;
        end
    end
endmodule
