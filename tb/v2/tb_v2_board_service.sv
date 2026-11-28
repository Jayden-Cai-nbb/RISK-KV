`timescale 1ns/1ps
module tb_v2_board_service #(parameter int unsigned MAX_ROWS=4);
    import rkv_m1_layout_pkg::*;
    bit clk,clk_f;
    initial forever begin #5 clk_f=0;#5 begin clk=~clk;clk_f=1;end end
    logic cold_reset=1,platform_error=0,boot_hold=1,host_reset_request=0,host_idle=1,host_accept_now=0,host_valid=0;
    logic [15:0] host_addr;logic [31:0] host_wdata,host_rdata;logic [3:0] host_wstrb;
    logic host_ready,host_error,host_read_grant,host_write_grant,cpu_reset_pulse,cq_valid,isolated,reset_pending,boot_waiting,trap,test_done;
    logic [31:0] epoch,generation,built_tokens,last_error,test_code;
    logic [63:0] committed_tasks;logic [1279:0] observation;
    logic [1:0] n_cvalid,n_cready,n_cwe,n_wvalid,n_wready,n_rvalid;
    logic [1:0][24:0] n_caddr;logic [1:0][511:0] n_wdata,n_rdata;logic [1:0][63:0] n_wmask;
    logic [1:0][15:0] n_wdone,actual_done,frozen_done;
    bit freeze=0;
    assign n_wdone=freeze ? frozen_done : actual_done;
    rkv_v2_board_service #(.FIRMWARE(""),.MAX_ROWS(MAX_ROWS)) dut(.*);
    otpu_native_mem #(.WORDS(CFG_DRAM_BYTES/4),.CHASH(1),.PHYS(0)) backing(
        .clk,.rst(cold_reset),.run_rst(dut.engine.core.npu_reset),.n_cvalid,.n_cready,.n_cwe,.n_caddr,
        .n_wvalid,.n_wready,.n_wdata,.n_wmask,.n_rvalid,.n_rdata,.n_wdone(actual_done),.dump(1'b0));
    task automatic mb(input int w,input bit wr,input int data,input bit expect_error,output int value);
        @(negedge clk);host_valid=1;host_addr=16'he000+16'(w*4);host_wstrb=wr ? 15 : 0;host_wdata=data;
        @(posedge clk);
        if(!host_ready || host_error!=expect_error) $fatal(1,"mailbox word=%0d wr=%0d error=%0d",w,wr,host_error);
        value=host_rdata;@(negedge clk);host_valid=0;
    endtask
    task automatic put(input int w,input int value);
        int unused;mb(w,1,value,0,unused);
    endtask
    longint unsigned tick=0,first_tick,last_cq,last_ack;
    int seen=0,acks=0;
    bit prev_cq=0;
    always @(posedge clk) begin
        tick<=tick+1;
        if(!cold_reset) begin
            if(isolated || trap || tick>800000000) $fatal(1,"board service fault=%h phase=%0d tag=%0d",last_error,dut.phase,dut.cq_tag);
            if(dut.cmd_valid && dut.cmd_ready) begin
                if(seen==0) first_tick<=tick;
                seen++;$display("BOARD_CMD %0d %0d %0d %0d %0d",dut.cmd_tag,dut.cmd_op,dut.cmd_slot,dut.cmd_gen,tick);$fflush();
            end
            prev_cq<=cq_valid;
            if(cq_valid && !prev_cq) begin
                if(dut.writes!=dut.retired || dut.reads!=backing.n_rd[0]+backing.n_rd[1] ||
                   dut.retired!=backing.n_wr[0]+backing.n_wr[1]) $fatal(1,"premature board CQ");
                last_cq<=tick;
            end
            if(dut.ack_take) begin acks++;last_ack<=tick;end
        end
    end
    initial begin
        int fd,geo[9],d0,d1,scratch,v,mode,restore_tag,width;
        string directory,snapdir;
        if(!$value$plusargs("dir=%s",directory) || !$value$plusargs("board_case=%d",mode) ||
           !$value$plusargs("cancel_tag=%d",restore_tag)) $fatal(1,"board inputs");
        width=4;void'($value$plusargs("tile_rows=%d",width));
        if(!(width==4 || (width==8 && MAX_ROWS>=8)))$fatal(1,"invalid board tile");
        fd=$fopen({directory,"/geometry.txt"},"r");
        for(int i=0;i<9;i++) if($fscanf(fd,"%h",geo[i])!=1) $fatal(1,"geometry");
        if($fscanf(fd,"%d %d",d0,d1)!=2) $fatal(1,"tool release");$fclose(fd);
        repeat(6) @(negedge clk);cold_reset=0;
        mb(0,0,0,0,v);if(v!=32'h52563231 || !boot_waiting || !host_write_grant) $fatal(1,"wrong board ABI");
        mb(2,1,1,1,v);
        for(int i=0;i<6;i++) put(12+i,geo[i]);
        put(10,d0);put(11,d1);put(1,(mode==2 ? 12 : 8)|(width==8 ? 16 : 0));
        if(mode==2) begin put(4,restore_tag);put(5,1);put(6,1);put(7,1);put(8,1);end
        host_idle=0;put(2,1);boot_hold=0;host_accept_now=1;host_idle=1;
        if(mode==3) mb(1,1,(width==8 ? 8 : 24),1,scratch);
        repeat(15) begin @(negedge clk);if(dut.executing || host_write_grant) $fatal(1,"unretired host accepted");end
        host_accept_now=0;
        if(mode==3)begin
            if(!$value$plusargs("snapshot_dir=%s",snapdir))$fatal(1,"missing prefix check directory");
            for(int completed=0;completed<8;completed+=width)begin
                do @(posedge clk);while(!(dut.ack_take && dut.owner_op==1));
                if(dut.mm_count!=width)$fatal(1,"wrong descriptor width");
            end
            @(negedge clk);
            if(seen!=1+8/width || seen!=acks || dut.cq_slot!=0 || dut.generations[0]!=1 || dut.committed[0]!=8 ||
               dut.writes!=dut.retired || epoch!=1)$fatal(1,"wrong board firmware row binding");
            for(int s=0;s<2;s++)begin
                fd=$fopen($sformatf("%s/slot-%0d.bin",snapdir,s),"wb");if(!fd)$fatal(1,"tile KV snapshot");
                for(int l=0;l<28;l++)for(int w=0;w<geo[8]/4;w++)
                    $fwrite(fd,"%u",backing.rdw((geo[4]+l*geo[5]+s*geo[8])/4+w));
                $fclose(fd);
            end
            $display("BOARD_TILE_PREFIX_PASS %0d %0d %0d %0d %0d %0d",width,seen,last_cq-first_tick,dut.reads,dut.writes,dut.retired);$finish;
        end else if(mode==1) begin
            wait(dut.owned && dut.owner_op==1 && dut.writes>dut.retired);@(negedge clk);
            frozen_done=actual_done;freeze=1;host_reset_request=1;@(negedge clk);host_reset_request=0;
            wait(dut.cancel_pending);
            repeat(127) begin
                @(negedge clk);
                if(!reset_pending || cq_valid || dut.cmd_ready || epoch!=1 || dut.generations[0]!=1 ||
                   dut.committed[0]!=0 || host_read_grant || host_write_grant) $fatal(1,"reused before storage retirement");
            end
            freeze=0;wait(cpu_reset_pulse);@(negedge clk);
            if(epoch!=2 || dut.slot_state[0]!=0 || dut.slot_state[1]!=0 || dut.writes!=dut.retired ||
               host_write_grant || !boot_waiting || dut.cancel_count!=1) $fatal(1,"wrong recovered owner");
            for(int l=0;l<28;l++) for(int w=0;w<geo[8]/4;w++)
                if(backing.rdw((geo[4]+l*geo[5])/4+w)!==0) $fatal(1,"scrub left KV data");
            mb(2,1,1,1,v);put(2,2);
            do @(posedge clk); while(!(dut.ack_take && dut.owner_op==0));
            @(negedge clk);
            if(dut.generations[0]!=2 || dut.slot_state[0]!=1) $fatal(1,"new CPU used prior generation");
            $display("BOARD_RECOVERY_PASS %0d %0d %0d %0d",epoch,dut.generations[0],dut.cancel_debt,dut.last_tag);$finish;
        end else begin
            while(!test_done) begin
                @(negedge clk);
                if(dut.inspect && !dut.released) begin
                    mb(9,0,0,0,v);if(v==0 || !host_read_grant || host_write_grant) $fatal(1,"unsafe checkpoint");
                    mb(9,1,v+1,1,scratch);host_idle=0;put(9,v);
                    repeat(12) begin @(negedge clk);if(dut.ack_take || host_read_grant) $fatal(1,"early resume");end
                    host_idle=1;
                end
            end
            wait(dut.pmu_valid);@(negedge clk);
            if(test_code!=32'h600d0001 || seen!=acks || seen!=(width==8 ? 42 : 72)+(mode==2 ? 4 : 0) || dut.token_count!=6 ||
               dut.pmu_device_cycles!=last_cq-first_tick || dut.pmu_to_consume_cycles!=last_ack-first_tick ||
               (mode==2 && (dut.cancel_count!=1 || dut.cancel_debt==0))) $fatal(1,"incomplete board W1");
            for(int i=0;i<6;i++) begin mb(24+i,0,0,0,v);if(v!=(i[0] ? 151645 : 24)) $fatal(1,"wrong EOS");end
            $display("BOARD_WORKFLOW_PASS %0d %0d %0d %0d %0d %0d",seen,dut.pmu_device_cycles,
                dut.pmu_with_tools_cycles,dut.reads,dut.writes,dut.retired);$finish;
        end
    end
endmodule
