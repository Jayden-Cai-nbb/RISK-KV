`timescale 1ns/1ps
module tb_context_control;
    bit clk; always #5 clk=~clk;
    logic cold_reset=1,drained=1,fabric_fault=0;
    logic cmd_valid=0,cmd_slot=0,cmd_emit=0,cmd_ready;
    logic [1:0] cmd_op,cq_status,slot_state[2],compute_status=0;
    logic [31:0] cmd_tag,cmd_gen,cmd_peer_gen,cmd_pos,cmd_count,cmd_addr=0,cmd_insns=0,cmd_logits_addr=0;
    logic cancel_valid=0,cancel_slot,cancel_take,cancel_pending,cq_valid,cq_slot,cq_has_token,ack_take,isolated;
    logic [31:0] cancel_tag,cancel_gen,cq_tag,cq_gen,cq_token,ack_tag,ack_gen,generation[2],committed[2];
    logic ack_valid=0,ack_slot,work_slot,work_emit,compute_valid,compute_ack,maint_valid,maint_ack,work_scrub;
    logic [31:0] work_count,work_addr,work_insns,work_logits,compute_tag,feedback_word=0;
    logic compute_ready=0,compute_done=0,compute_slot,feedback_store=0,maint_ready=0,maint_done=0,maint_failed=0;
    rkv_context_control dut(.*);
    int accepts=0,consumes=0;
    always @(posedge clk) begin
        if(cmd_valid && cmd_ready) accepts++;
        if(ack_take) consumes++;
    end
    task automatic tick; @(negedge clk); endtask
    task automatic offer(input int tag,op,slot,gen,pos,n,peer);
        cmd_tag=tag;cmd_op=2'(op);cmd_slot=1'(slot);cmd_gen=gen;cmd_pos=pos;cmd_count=n;cmd_peer_gen=peer;cmd_valid=1;
    endtask
    task automatic send(input int tag,op,slot,gen,pos,n,peer);
        while(!cmd_ready) tick();
        offer(tag,op,slot,gen,pos,n,peer);tick();cmd_valid=0;
    endtask
    task automatic ack(input int tag,slot,gen,status);
        while(!cq_valid) tick();
        if(cq_tag!=tag || cq_slot!=1'(slot) || cq_gen!=gen || cq_status!=status) $fatal(1,"unexpected CQ tag=%0d",tag);
        ack_tag=tag;ack_gen=gen;ack_slot=1'(slot);ack_valid=1;#1;
        if(!ack_take) $fatal(1,"qualified ack refused");
        tick();ack_valid=0;
    endtask
    initial begin
        repeat(4)tick(); cold_reset=0;
        send(1,0,0,1,0,0,0);ack(1,0,1,0);
        send(2,1,0,1,0,4,0);compute_ready=1;tick();compute_ready=0;
        compute_tag=2;compute_slot=0;compute_done=1;tick();compute_done=0;
        if(committed[0]!=0) $fatal(1,"early compute commit");
        ack(2,0,1,0);
        send(3,0,1,1,0,0,0);ack(3,1,1,0);
        send(4,2,1,1,0,4,1);maint_ready=1;tick();maint_ready=0;
        drained=0;cancel_slot=1;cancel_tag=4;cancel_gen=0;cancel_valid=1;#1;
        if(cancel_take) $fatal(1,"old generation cancelled live restore");
        tick();cancel_gen=1;#1;if(!cancel_take) $fatal(1,"matching cancel rejected");
        tick();cancel_valid=0;maint_done=1;
        // Offer a real successor continuously. The old generation owns the fabric, even
        // with a child completion held high and a controller-side reuse request pending.
        offer(5,0,1,2,0,0,0);
        repeat(4096) begin
            tick();
            if(cmd_ready || cq_valid || maint_ack || !cancel_pending || committed[1]!=0 ||
               generation[1]!=1 || slot_state[1]!=1 || committed[0]!=4) $fatal(1,"reuse before write retirement");
        end
        drained=1;tick();tick();maint_done=0;
        if(!cq_valid || cq_status!=3 || cq_has_token) $fatal(1,"cancel lost on retirement");
        ack_valid=1;ack_tag=4;ack_slot=1;ack_gen=0;#1;
        if(ack_take) $fatal(1,"stale consumption of cancellation");
        tick();ack_valid=0;ack(4,1,1,3);
        if(slot_state[1]!=2 || generation[1]!=1) $fatal(1,"cancel failed to retain dirty owner");
        tick();cmd_valid=0;ack(5,1,2,1);
        send(6,3,1,1,0,0,0);maint_ready=1;tick();maint_ready=0;
        drained=0;maint_done=1;offer(7,0,1,2,0,0,0);
        repeat(21) begin tick();if(cmd_ready || cq_valid || slot_state[1]!=2) $fatal(1,"scrub granted early reuse");end
        drained=1;tick();tick();maint_done=0;
        repeat(3) begin tick();if(cmd_ready || slot_state[1]!=2) $fatal(1,"scrub published before consumption");end
        ack(6,1,1,0); if(slot_state[1]!=0 || committed[1]!=0) $fatal(1,"scrub not committed");
        tick();cmd_valid=0;ack(7,1,2,0);
        if(generation[1]!=2 || committed[0]!=4) $fatal(1,"new owner or peer mismatch");
        send(8,1,1,2,0,1,0);compute_ready=1;tick();compute_ready=0;
        compute_tag=8;compute_slot=1;compute_done=1;cancel_slot=1;cancel_tag=8;cancel_gen=2;cancel_valid=1;
        tick();compute_done=0;cancel_valid=0;ack(8,1,2,3);
        if(committed[1]!=0 || slot_state[1]!=2) $fatal(1,"cancel-on-compute completion committed");
        send(9,1,0,1,4,1,0);compute_ready=1;tick();compute_ready=0;
        compute_tag=9;compute_slot=0;compute_done=1;compute_status=2;cancel_slot=0;cancel_tag=9;cancel_gen=1;cancel_valid=1;
        tick();compute_done=0;compute_status=0;cancel_valid=0;ack(9,0,1,2);
        if(committed[0]!=4) $fatal(1,"error/cancel changed progress");
        // An orphan completion on the same edge as ACK must prevent publication.
        cold_reset=1;tick();cold_reset=0;
        send(1,0,0,1,0,0,0);ack_valid=1;ack_slot=0;ack_tag=1;ack_gen=1;compute_done=1;#1;
        if(ack_take) $fatal(1,"orphan plus ACK published a generation");
        tick();compute_done=0;ack_valid=0;tick();
        if(!isolated || generation[0]!=0 || slot_state[0]!=0) $fatal(1,"orphan failed to quarantine");
        $display("W1_CONTEXT_PROTOCOL_PASS accepts=%0d consumes=%0d held_reuse_cycles=4096",accepts,consumes);$finish;
    end
    initial begin #100000; $fatal(1,"W1 protocol timeout");end
endmodule
