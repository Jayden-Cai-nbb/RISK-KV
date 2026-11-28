`timescale 1ns/1ps
// Boot the production W1 ROM and keep the real bridge's B and verification R
// pending independently. The final scrub store lands before its response.
module tb_v2_board_axi_retire #(parameter int unsigned MAX_ROWS=4);
    import rkv_m1_layout_pkg::*;
    bit clk,clk_f;
    initial forever begin #5 clk_f=0;#5 begin clk=~clk;clk_f=1;end end
    logic cold_reset=1,boot_hold=1,host_reset_request=0,host_valid=0;
    logic [15:0] host_addr;
    logic [31:0] host_wdata,host_rdata,epoch,generation,built_tokens,last_error,test_code;
    logic [3:0] host_wstrb;
    logic host_ready,host_error,host_read_grant,host_write_grant,cpu_reset_pulse,cq_valid,isolated,reset_pending,boot_waiting,trap,test_done;
    logic [63:0] committed_tasks;
    logic [1279:0] observation;
    logic [1:0] n_cvalid,n_cready,n_cwe,n_wvalid,n_wready,n_rvalid;
    logic [1:0][24:0] n_caddr;
    logic [1:0][511:0] n_wdata,n_rdata;
    logic [1:0][63:0] n_wmask;
    logic [1:0][15:0] n_wdone;
    logic idle,fault;
    logic [31:0] fault_code;
    logic [63:0] verified_writes;
    rkv_v2_board_service #(.FIRMWARE(""),.MAX_ROWS(MAX_ROWS)) dut(.host_idle(idle),.host_accept_now(1'b0),.platform_error(fault),.*);

    logic [3:0] m_awid,m_arid,m_awcache,m_arcache,m_awqos,m_arqos;
    logic [32:0] m_awaddr,m_araddr;
    logic [7:0] m_awlen,m_arlen;
    logic [2:0] m_awsize,m_arsize,m_awprot,m_arprot;
    logic [1:0] m_awburst,m_arburst;
    logic m_awlock,m_arlock,m_awvalid,m_awready,m_arvalid,m_arready;
    logic m_wvalid,m_wready,m_wlast,m_bvalid,m_bready,m_rvalid,m_rready;
    logic [511:0] m_wdata,m_rdata;
    logic [63:0] m_wstrb;
    rkv_m1_native_axi bridge(.admission_enable(1'b1),.external_fault(1'b0),.m_bresp(2'd0),.m_bid(4'd0),
        .m_rresp(2'd0),.m_rid(4'd0),.m_rlast(1'b1),.*);

    // Reuse the qualified simulator's image loader, word ordering and two
    // 1-GiB arrays. Only this AXI endpoint accesses the loaded storage.
    otpu_native_mem #(.WORDS(CFG_DRAM_BYTES/4)) image(.clk(1'b0),.rst(1'b0),.run_rst(1'b0),.dump(1'b0),
        .n_cvalid('0),.n_cwe('0),.n_caddr('0),.n_wvalid('0),.n_wdata('0),.n_wmask('0),
        .n_cready(),.n_wready(),.n_rvalid(),.n_rdata(),.n_wdone());
    logic aw_saved=0,w_saved=0,b_pending=0,r_pending=0,need_verify=0,verifying=0;
    logic hold_first_b=1,hold_first_r=1,hold_last_r=1,last_scrub=0;
    logic [32:0] write_address;
    logic [511:0] write_value;
    logic [63:0] write_strobes;
    int unsigned geo[9],scrub_expected,scrub_writes=0;
    longint unsigned tick=0,axi_reads=0,axi_writes=0;
    assign m_awready=!aw_saved && !b_pending;
    assign m_wready=!w_saved && !b_pending && tick[0];
    assign m_bvalid=b_pending && !(axi_writes==1 && hold_first_b);
    assign m_arready=!r_pending;
    assign m_rvalid=r_pending && !(verifying && ((axi_writes==1 && hold_first_r) || (last_scrub && hold_last_r)));
    always @(posedge clk) begin
        tick<=tick+1;
        if(fault || isolated || trap || tick>150000000)$fatal(1,"AXI recovery fault %x %x cycle=%0d",fault_code,last_error,tick);
        if(m_awvalid && m_awready)begin
            if(m_awaddr>=33'h080000000 || m_awaddr[5:0]!=0 || m_awsize!=6 || m_awlen!=0 || m_awid!=0)$fatal(1,"invalid AW");
            aw_saved<=1;write_address<=m_awaddr;
        end
        if(m_wvalid && m_wready)begin
            if(!m_wlast)$fatal(1,"invalid WLAST");
            w_saved<=1;write_value<=m_wdata;write_strobes<=m_wstrb;
        end
        if(aw_saved && w_saved)begin
            for(int i=0;i<16;i++)begin
                int at;logic [31:0] word_value;
                at=int'(write_address>>2)+i;word_value=image.rdw(at);
                for(int lane=0;lane<4;lane++)if(write_strobes[4*i+lane])word_value[lane*8+:8]=write_value[32*i+lane*8+:8];
                image.wrw(at,word_value);
            end
            aw_saved<=0;w_saved<=0;b_pending<=1;axi_writes<=axi_writes+1;
            if(dut.owned && dut.owner_op==3)begin
                int unsigned offset;
                offset=32'(write_address)-geo[4];
                if(offset/geo[5]>=28 || offset%geo[5]>=geo[8] || write_strobes!='1 || write_value!='0)$fatal(1,"invalid full-slot scrub");
                scrub_writes<=scrub_writes+1;last_scrub<=scrub_writes+1==scrub_expected;
            end
        end
        if(m_bvalid && m_bready)begin b_pending<=0;need_verify<=1;end
        if(m_arvalid && m_arready)begin
            if(m_araddr>=33'h080000000 || m_araddr[5:0]!=0 || m_arsize!=6 || m_arlen!=0 || m_arid!=0 ||
               (need_verify && m_araddr!=write_address))$fatal(1,"invalid AR or missing write verification");
            for(int i=0;i<16;i++)m_rdata[i*32+:32]<=image.rdw(int'(m_araddr>>2)+i);
            axi_reads<=axi_reads+1;r_pending<=1;verifying<=need_verify;need_verify<=0;
        end
        if(m_rvalid && m_rready)begin r_pending<=0;verifying<=0;end
    end

    task automatic put(input int word_id,input int value);
        @(negedge clk);host_addr=16'he000+16'(word_id*4);host_wstrb=15;host_wdata=value;host_valid=1;
        @(posedge clk);if(!host_ready || host_error)$fatal(1,"mailbox write %0d",word_id);
        @(negedge clk);host_valid=0;
    endtask
    task automatic blocked(input bit tail);
        repeat(127)begin
            @(negedge clk);
            if(epoch!=1 || dut.generations[0]!=1 || !reset_pending || cpu_reset_pulse || dut.cmd_ready || cq_valid ||
               host_read_grant || host_write_grant || dut.writes<=dut.retired || verified_writes+1!=axi_writes ||
               (tail && (dut.slot_state[0]!=2 || dut.owner_op!=3)))$fatal(1,"premature reuse while AXI response withheld");
        end
    endtask
    initial begin
        int fd,tool0,tool1;
        string directory;
        if(!$value$plusargs("dir=%s",directory))$fatal(1,"missing board image");
        fd=$fopen({directory,"/geometry.txt"},"r");
        for(int i=0;i<9;i++)if($fscanf(fd,"%h",geo[i])!=1)$fatal(1,"invalid geometry");
        if($fscanf(fd,"%d %d",tool0,tool1)!=2)$fatal(1,"missing tool times");
        $fclose(fd);scrub_expected=28*(geo[8]/64);
        repeat(6)@(negedge clk);cold_reset=0;
        for(int i=0;i<6;i++)put(12+i,geo[i]);
        put(10,tool0);put(11,tool1);put(1,8);put(2,1);boot_hold=0;
        wait(b_pending);@(negedge clk);host_reset_request=1;@(negedge clk);host_reset_request=0;
        wait(dut.cancel_pending);blocked(0);hold_first_b=0;
        wait(r_pending && verifying);blocked(0);hold_first_r=0;
        wait(verified_writes==1);$display("BOARD_AXI_FIRST_WRITE_VERIFIED %0d",tick);$fflush();
        wait(last_scrub && r_pending && verifying);
        blocked(1);hold_last_r=0;
        wait(cpu_reset_pulse);@(negedge clk);
        if(epoch!=2 || dut.slot_state[0]!=0 || dut.slot_state[1]!=0 || scrub_writes!=scrub_expected ||
           dut.writes!=axi_writes || dut.retired!=verified_writes || verified_writes!=axi_writes ||
           axi_reads!=dut.reads+verified_writes || dut.cancel_count!=1 || dut.cancel_debt==0)$fatal(1,"unbalanced bridge or unsafe reboot");
        for(int layer=0;layer<28;layer++)for(int i=0;i<int'(geo[8]/4);i++)
            if(image.rdw(int'((geo[4]+layer*geo[5])/4)+i)!==0)$fatal(1,"dirty word after scrub");
        put(2,2);do @(posedge clk);while(!(dut.ack_take && dut.owner_op==0));
        @(negedge clk);if(dut.generations[0]!=2 || dut.slot_state[0]!=1)$fatal(1,"failed generation 2 open");
        $display("BOARD_AXI_RECOVERY_PASS %0d %0d %0d %0d %0d %0d %0d",epoch,dut.generations[0],scrub_writes,
            dut.reads,axi_reads,axi_writes,verified_writes);$finish;
    end
endmodule
