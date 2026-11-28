// In-order, uncached 32-bit device bus. Staging may be changed only before SUBMIT.
module rkv_context_mmio(
    input logic clk,cold_reset,bus_valid,
    input logic [4:0] bus_word,
    input logic [3:0] bus_strb,
    input logic [31:0] bus_wdata,
    output logic bus_ready,bus_error,
    output logic [31:0] bus_rdata,
    input logic [1:0] restore_mode,
    input logic [31:0] layer_stride,
    output logic segment_valid,
    output logic [31:0] segment_offset,segment_shape,
    input logic segment_ready,
    output logic cmd_valid,cmd_slot,cmd_emit,
    output logic [1:0] cmd_op,
    output logic [31:0] cmd_tag,cmd_gen,cmd_peer_gen,cmd_pos,cmd_count,cmd_addr,cmd_insns,cmd_logits_addr,
    input logic cmd_ready,cq_valid,cq_slot,cq_has_token,isolated,
    input logic [1:0] cq_status,
    input logic [31:0] cq_tag,cq_gen,cq_token,
    output logic ack_valid,ack_slot,cancel_valid,cancel_slot,
    output logic [31:0] ack_tag,ack_gen,cancel_tag,cancel_gen,
    input logic ack_take,cancel_take,cancel_pending
);
    logic [31:0] stage[8];
    wire wr=bus_strb==4'hf;
    wire rd=bus_strb==0;
    logic restore_owner;
    wire firmware_port=restore_owner && (restore_mode==1 || restore_mode==2);
    assign segment_valid=bus_valid && wr && bus_word==19 && firmware_port && !cq_valid;
    assign segment_offset=bus_wdata;
    assign {cmd_logits_addr,cmd_insns,cmd_addr,cmd_count,cmd_pos,cmd_peer_gen,cmd_gen,cmd_tag}=
           {stage[7],stage[6],stage[5],stage[4],stage[3],stage[2],stage[1],stage[0]};
    assign cmd_valid=bus_valid && wr && bus_word==8;
    assign cmd_op=bus_wdata[1:0];
    assign cmd_slot=bus_wdata[2];
    assign cmd_emit=bus_wdata[3];
    assign ack_valid=bus_valid && wr && bus_word==13;
    assign cancel_valid=bus_valid && wr && bus_word==14;
    assign ack_tag=stage[0];assign cancel_tag=stage[0];
    assign ack_gen=stage[1];assign cancel_gen=stage[1];
    assign ack_slot=bus_wdata[0];assign cancel_slot=bus_wdata[0];
    always_comb begin
        bus_rdata=0;bus_error=0;bus_ready=bus_valid;
        if(bus_word<8) begin bus_rdata=stage[bus_word[2:0]];bus_error=!(rd || wr);end
        else case(bus_word)
            8: begin bus_ready=bus_valid && (!wr || cmd_ready);bus_error=!wr;end
            9: begin bus_ready=bus_valid && (!rd || cq_valid);bus_error=!rd;
                bus_rdata={28'd0,cq_slot,cq_has_token,cq_status};end
            10: begin bus_rdata=cq_tag;bus_error=!rd || !cq_valid;end
            11: begin bus_rdata=cq_gen;bus_error=!rd || !cq_valid;end
            12: begin bus_rdata=cq_token;bus_error=!rd || !cq_valid || !cq_has_token;end
            13: bus_error=!wr || !ack_take;
            14: bus_error=!wr || !cancel_take;
            15: begin bus_rdata={31'd0,isolated};bus_error=!rd;end
            16: begin bus_rdata={30'd0,restore_mode};bus_error=!rd;end
            17: begin bus_rdata=layer_stride;bus_error=!rd;end
            18: bus_error=!wr || !firmware_port || (cq_valid && cq_status==0);
            19: begin
                bus_error=!wr || !firmware_port || (cq_valid && cq_status==0);
                // A cancelled/failed parent can unblock an in-order writer. Its
                // remaining stores are discarded until the parent receipt is consumed.
                bus_ready=bus_valid && (bus_error || segment_ready || cq_valid);
            end
            20: begin bus_rdata={31'd0,cancel_pending || (cq_valid && cq_status!=0)};bus_error=!rd || !firmware_port;end
            default: bus_error=1;
        endcase
    end
    always_ff @(posedge clk) begin
        if(cold_reset) begin
            for(int i=0;i<8;i++) stage[i]<=0;
            restore_owner<=0;segment_shape<=0;
        end else begin
            if(cmd_valid && cmd_ready) begin restore_owner<=cmd_op==2;segment_shape<=0;end
            if(ack_take) restore_owner<=0;
            if(bus_valid && bus_ready && wr && bus_word<8) stage[bus_word[2:0]]<=bus_wdata;
            if(bus_valid && bus_ready && wr && bus_word==18 && !bus_error && !cq_valid)
                segment_shape<=bus_wdata;
        end
    end
endmodule
