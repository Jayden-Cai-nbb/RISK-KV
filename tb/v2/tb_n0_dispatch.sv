`timescale 1ns/1ps
module tb_n0_dispatch;
    bit clk;
    always #5 clk=~clk;
    logic cold_reset=1, cmd_valid=0, cmd_ready, cq_valid, cq_ready=0;
    logic loader_busy=0, npu_halted=0, npu_error=0, fabric_idle=1, fabric_error=0;
    logic loader_start, npu_reset, launch, isolated, cmd_slot, cmd_logits_valid, cq_slot, cq_logits_valid;
    logic [31:0] program_base='h10000, program_limit='h40000, logits_base='h2000;
    logic [31:0] cmd_tag, cmd_addr, cmd_insns, cmd_logits_addr, cmd_args[8];
    logic [31:0] cq_tag, cq_logits_addr, loader_addr, loader_count, npu_args[8];
    logic [1:0] cq_status;
    localparam int VOCAB=128;
    rkv_n0_dispatch #(.VOCAB(VOCAB)) dut (.*);
    int tag=0, starts=0, launches=0, accepted=0;
    always @(posedge clk) begin
        if (loader_start) starts++;
        if (launch) launches++;
        if (cmd_valid && cmd_ready) accepted++;
    end
    task automatic tick; @(negedge clk); endtask
    task automatic issue(input int unsigned addr, n, output_addr, input bit head);
        while(!cmd_ready) tick();
        tag++; cmd_tag=tag; cmd_slot=1'(tag); cmd_addr=addr; cmd_insns=n;
        cmd_logits_valid=head; cmd_logits_addr=output_addr; cmd_valid=1;
        for (int i=0;i<8;i++) cmd_args[i]=tag*9+i;
        tick(); cmd_valid=0; cmd_tag=0; cmd_slot=!cmd_slot; cmd_addr=0; cmd_insns=0;
        cmd_logits_valid=0; cmd_logits_addr='1;
        for (int i=0;i<8;i++) cmd_args[i]='1;
    endtask
    task automatic consume(input int status, input bit head, input int unsigned addr);
        repeat(4) begin
            if (!cq_valid || cq_tag!=tag || cq_slot!=1'(tag) || cq_status!=status ||
                cq_logits_valid!=head || cq_logits_addr!=addr || cmd_ready) $fatal(1,"unstable CQ tag %0d",tag);
            cmd_valid=1; tick(); cmd_valid=0;
        end
        cq_ready=1; tick(); cq_ready=0;
        if (cq_valid) $fatal(1,"duplicate CQ");
    endtask
    task automatic reject(input int unsigned addr,n,out_addr, input bit head);
        int old_starts,old_launches;
        old_starts=starts; old_launches=launches;
        issue(addr,n,out_addr,head);
        consume(1,0,0);
        if (starts!=old_starts || launches!=old_launches) $fatal(1,"invalid command had side effects");
    endtask
    task automatic execute(input int unsigned addr,n,out_addr, input bit head, miss, fail_compute);
        int old_starts;
        old_starts=starts;
        issue(addr,n,out_addr,head);
        if (miss) begin
            if (!loader_start || loader_addr!=addr || loader_count!=n) $fatal(1,"wrong load");
            repeat(4) begin tick(); if (!npu_reset || launch || cq_valid) $fatal(1,"early launch"); end
            loader_busy=1; fabric_idle=0; repeat(4) tick();
            loader_busy=0; repeat(4) begin tick(); if (launch || !npu_reset) $fatal(1,"load not drained"); end
            fabric_idle=1;
        end
        while (!launch) tick();
        if (starts-old_starts!=int'(miss)) $fatal(1,"incorrect cache decision");
        for (int i=0;i<8;i++) if(npu_args[i]!=tag*9+i) $fatal(1,"torn arguments");
        if (npu_reset) $fatal(1,"launch under reset");
        npu_error=fail_compute; tick(); npu_error=0;
        fabric_idle=0; npu_halted=1;
        repeat(6) begin tick(); if (cq_valid || npu_reset || cmd_ready) $fatal(1,"HALT before retirement"); end
        fabric_idle=1; tick();
        if (cq_valid) $fatal(1,"single quiet sample accepted");
        tick(); npu_halted=0;
        consume(fail_compute ? 2 : 0, head && !fail_compute, fail_compute ? 0 : out_addr);
    endtask
    initial begin
        repeat(3) tick(); cold_reset=0; tick();
        reject('h10000,0,0,0);
        reject('h10000,4097,0,0);
        reject('h10000,'hffffffff,0,0);
        reject('h10004,4,0,0);
        reject('hff80,4,0,0);
        reject('h3ff80,5,0,0);
        reject('hffffff80,8,0,0);
        reject('h10000,4,'h2004,1);
        reject('h10000,4,'h2800,1);
        reject('h10000,4,'h2000,0);
        execute('h20000,4096,'h2600,1,1,0); // exactly to both allowed end boundaries
        execute('h20000,4096,'h2000,1,0,0); // new slot, output and args on a cache hit
        execute('h10000,4096,0,0,1,0);      // same size, different code
        execute('h10000,1,'h2200,1,1,1);    // same base, different count; sticky compute error
        reject('h10001,1,0,0);
        execute('h10000,1,0,0,0,0);
        // A published CQ stayed stable above. A transport fault during an unsettled task
        // prevents publication and re-admission even if the fixture later returns to idle.
        issue('h10000,1,0,0); while(!launch) tick();
        fabric_idle=0; fabric_error=1; npu_halted=1; tick(); fabric_error=0; fabric_idle=1;
        repeat(5) begin tick(); if (!isolated || cq_valid || cmd_ready || npu_reset) $fatal(1,"lost quarantine"); end
        cold_reset=1; npu_halted=0; tick(); cold_reset=0;
        execute('h10000,1,0,0,1,0);
        if (accepted!=tag) $fatal(1,"accept count differs");
        $display("N0_PROTOCOL_PASS accepted=%0d loads=%0d launches=%0d",accepted,starts,launches);
        $finish;
    end
    initial begin #20000; $fatal(1,"protocol timeout tag=%0d",tag); end
endmodule
