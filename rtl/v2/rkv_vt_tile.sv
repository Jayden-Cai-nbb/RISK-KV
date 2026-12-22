// One 64-channel, 64-position VT tile. Upstream supplies a contiguous
// sequence of valid rows, with no padding traffic, after a count handshake.
// 64 independent byte banks implement a diagonal permutation. The consumer
// receives one channel per beat, with invalid temporal positions zeroed.
module rkv_vt_tile (
    input wire clk, cold_reset,
    input wire start_valid,
    output wire start_ready,
    input wire [6:0] rows,
    input wire in_valid,
    output wire in_ready,
    input wire [511:0] in_data,
    output wire out_valid,
    input wire out_ready,
    output wire out_last,
    output wire [511:0] out_data
);
    localparam [1:0] EMPTY=0, FILL=1, READ=2;
    reg [1:0] state;
    reg [6:0] length;
    reg [5:0] index;
    wire [511:0] shifted, gathered;
    wire [1023:0] twice_in = {in_data,in_data};
    wire [1023:0] twice_out = {gathered,gathered};
    wire [5:0] reverse_index = -index;
    assign shifted = twice_in[{reverse_index,3'b0} +: 512];
    assign out_data = twice_out[{index,3'b0} +: 512];
    assign start_ready = !cold_reset && state == EMPTY && rows <= 64;
    assign in_ready = !cold_reset && state == FILL;
    assign out_valid = !cold_reset && state == READ;
    assign out_last = out_valid && index == 63;

    genvar b;
    generate for (b=0; b<64; b=b+1) begin: banks
        reg [7:0] mem[0:63];
        wire [5:0] position = b - index;
        always @(posedge clk)
            if (in_ready && in_valid) mem[index] <= shifted[8*b +: 8];
        assign gathered[8*b +: 8] = position < length ? mem[position] : 8'b0;
    end endgenerate

    always @(posedge clk) begin
        if (cold_reset) begin
            state <= EMPTY;
            index <= 0;
            length <= 0;
        end else case (state)
            EMPTY: if (start_valid && start_ready) begin
                length <= rows;
                index <= 0;
                state <= rows == 0 ? READ : FILL;
            end
            FILL: if (in_valid) begin
                if ({1'b0,index} + 7'd1 == length) begin
                    state <= READ;
                    index <= 0;
                end else index <= index + 1'b1;
            end
            READ: if (out_ready) begin
                if (out_last) state <= EMPTY;
                index <= index + 1'b1;
            end
            default: state <= EMPTY;
        endcase
    end
endmodule
