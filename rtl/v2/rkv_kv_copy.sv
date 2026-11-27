// Copy one contiguous span or HEAD_DIM strided rows of a native V-transpose tile.
// The M1 service port accepts one aligned 128 B request and acknowledges writes after retirement.
module rkv_kv_copy #(
    parameter int unsigned HEAD_DIM=128, TILE_BYTES=256,
    parameter bit ENABLE_2D=1
) (
    input logic clk, cold_reset, fabric_error,
    input logic [31:0] src_base, src_limit, dst_base, dst_limit,
    input logic cmd_valid, cmd_vertical,
    output logic cmd_ready,
    input logic [31:0] cmd_tag, cmd_src, cmd_dst, cmd_bytes,
    output logic cq_valid, isolated,
    input logic cq_ready,
    output logic [31:0] cq_tag,
    output logic [1:0] cq_status, // 0 success, 1 descriptor rejected, 2 transfer error
    output logic clean_req_valid, clean_req_write,
    input logic clean_req_ready,
    output logic [31:0] clean_req_addr,
    output logic [1023:0] clean_req_data,
    output logic [127:0] clean_req_mask,
    input logic clean_rsp_valid, clean_rsp_error,
    output logic clean_rsp_ready,
    input logic [1023:0] clean_rsp_data
);
    typedef enum logic [2:0] {IDLE, READ_SRC, SRC_RESPONSE, READ_DST, DST_RESPONSE,
                              WRITE_DST, WRITE_RESPONSE, DONE} state_t;
    state_t state;
    logic [31:0] src_row, dst_row, offset_bytes, row_bytes, bytes_left;
    logic [$clog2(HEAD_DIM+1)-1:0] rows_left;
    logic [1023:0] payload;
    // Reads fetch a complete aligned chunk, including the trailing partial word's destination.
    wire [63:0] extent = (({32'd0,cmd_bytes}+127) & ~64'd127) +
                         ((ENABLE_2D && cmd_vertical) ? 64'(HEAD_DIM-1)*TILE_BYTES : 0);
    wire windows_ok = src_limit <= 32'h80000000 && dst_limit <= 32'h80000000 &&
                      (src_limit <= dst_base || dst_limit <= src_base);
    wire valid_descriptor = windows_ok && cmd_bytes!=0 && (!cmd_vertical || (ENABLE_2D && cmd_bytes<=TILE_BYTES)) &&
                            cmd_src[6:0]==0 && cmd_dst[6:0]==0 &&
                            cmd_src>=src_base && {32'd0,cmd_src}+extent<={32'd0,src_limit} &&
                            cmd_dst>=dst_base && {32'd0,cmd_dst}+extent<={32'd0,dst_limit};
    assign cmd_ready = !cold_reset && state==IDLE && !isolated && !fabric_error;
    assign cq_valid = state==DONE;
    assign clean_req_valid = state==READ_SRC || state==READ_DST || state==WRITE_DST;
    assign clean_req_write = state==WRITE_DST;
    assign clean_req_addr = (state==READ_SRC ? src_row : dst_row) + offset_bytes;
    assign clean_req_data = payload;
    assign clean_rsp_ready = state==SRC_RESPONSE || state==DST_RESPONSE || state==WRITE_RESPONSE;
    for (genvar word=0; word<32; word++)
        assign clean_req_mask[4*word +: 4] = {4{!clean_req_write || bytes_left>4*word}};

    always_ff @(posedge clk) begin
        if (cold_reset) begin
            state<=IDLE; isolated<=0; cq_tag<=0; cq_status<=0;
            src_row<=0; dst_row<=0; offset_bytes<=0; row_bytes<=0; bytes_left<=0; rows_left<=0;
            payload<='0;
        end else begin
            if (fabric_error) isolated<=1;
            if (clean_rsp_valid && clean_rsp_ready && (clean_rsp_error || fabric_error || isolated)) begin
                cq_status<=2; isolated<=1; state<=DONE;
            end else case (state)
                IDLE: if (cmd_valid && cmd_ready) begin
                    cq_tag<=cmd_tag;
                    if (!valid_descriptor) begin cq_status<=1; state<=DONE; end
                    else begin
                        cq_status<=0; src_row<=cmd_src; dst_row<=cmd_dst; offset_bytes<=0;
                        row_bytes<=cmd_bytes; bytes_left<=cmd_bytes;
                        rows_left<=(ENABLE_2D && cmd_vertical) ? HEAD_DIM : 1;
                        state<=READ_SRC;
                    end
                end
                READ_SRC: if (clean_req_ready) state<=SRC_RESPONSE;
                SRC_RESPONSE: if (clean_rsp_valid) begin
                    payload<=clean_rsp_data;
                    state<=(bytes_left<128 && bytes_left[1:0]!=0) ? READ_DST : WRITE_DST;
                end
                READ_DST: if (clean_req_ready) state<=DST_RESPONSE;
                DST_RESPONSE: if (clean_rsp_valid) begin
                    // B masks select whole 32-bit words. Restore bytes beyond the valid tail
                    // from the old destination before enabling the final word.
                    for (int lane=1; lane<128; lane++)
                        if (32'(lane)>=bytes_left) payload[8*lane +: 8]<=clean_rsp_data[8*lane +: 8];
                    state<=WRITE_DST;
                end
                WRITE_DST: if (clean_req_ready) state<=WRITE_RESPONSE;
                WRITE_RESPONSE: if (clean_rsp_valid) begin
                    if (bytes_left>128) begin
                        bytes_left<=bytes_left-128; offset_bytes<=offset_bytes+128; state<=READ_SRC;
                    end else if (ENABLE_2D && rows_left>1) begin
                        rows_left<=rows_left-1'b1; bytes_left<=row_bytes; offset_bytes<=0;
                        src_row<=src_row+TILE_BYTES; dst_row<=dst_row+TILE_BYTES; state<=READ_SRC;
                    end else state<=DONE;
                end
                DONE: if (cq_ready) state<=IDLE;
                default: isolated<=1;
            endcase
        end
    end
endmodule
