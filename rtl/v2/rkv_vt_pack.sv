// Experimental post-translation VT byte combiner. The upstream lease owner
// supplies checked private byte addresses and holds the mapping through done.
// last closes the command. No read of the new bytes is legal before retirement.
// No CPU reset input: only a system-wide quiescent cold reset discards state.
module rkv_vt_pack #(
    parameter integer LINES = 2,  // 1 or 2 direct-mapped lines
    parameter integer BANK_BIT = 10 // 16 tokens x 64 lanes separate the two stripes
) (
    input  wire clk, cold_reset,
    input  wire in_valid, in_last,
    output wire in_ready,
    input  wire [31:0] in_addr,
    input  wire [7:0] in_byte,
    output wire wr_valid,
    input  wire wr_ready,
    output wire [31:0] wr_addr,
    output wire [511:0] wr_data,
    output wire [63:0] wr_strb,
    input  wire wr_retired, wr_error,
    output wire done_valid,
    input  wire done_ready,
    output wire fault
);
    localparam [2:0] FILL=0, ISSUE=1, WAIT_RET=2, DRAIN=3, DONE=4, ERROR=5;
    reg [2:0] state;
    reg [25:0] line [0:LINES-1];
    reg [63:0] dirty [0:LINES-1];
    wire [511:0] data [0:LINES-1];
    reg selected, closing;
    wire bank = LINES == 2 && in_addr[BANK_BIT];
    wire hit = dirty[bank] == 0 || line[bank] == in_addr[31:6];
    wire [63:0] next_mask = dirty[bank] | (64'b1 << in_addr[5:0]);
    wire accept_write = wr_valid && wr_ready;
    assign in_ready = !cold_reset && state == FILL && hit;
    assign wr_valid = !cold_reset && state == ISSUE;
    assign wr_addr = {line[selected], 6'b0};
    assign wr_strb = dirty[selected];
    assign wr_data = data[selected];
    assign done_valid = !cold_reset && state == DONE;
    assign fault = state == ERROR;

    // A separately enabled byte register per bank avoids inferring a deep
    // distributed RAM for each column of this very shallow buffer.
    genvar row, col;
    generate for (row=0; row<LINES; row=row+1) begin: banks
        for (col=0; col<64; col=col+1) begin: bytes
            reg [7:0] payload;
            always @(posedge clk)
                if (in_valid && in_ready && bank == row && in_addr[5:0] == col)
                    payload <= in_byte;
            assign data[row][col*8 +: 8] = payload;
        end
    end endgenerate

    integer j;
    always @(posedge clk) begin
        if (cold_reset) begin
            state <= FILL;
            selected <= 0;
            closing <= 0;
            for (j=0; j<LINES; j=j+1) dirty[j] <= 0;
        end else if (wr_error || (wr_retired && !(state == WAIT_RET || accept_write))) begin
            // Quarantine rather than lose a transaction or free its mapping.
            state <= ERROR;
        end else if (wr_retired && (state == WAIT_RET || accept_write)) begin
            dirty[selected] <= 0;
            state <= closing ? DRAIN : FILL;
        end else case (state)
            FILL: if (in_valid) begin
                if (!hit) begin
                    selected <= bank;
                    state <= ISSUE;
                end else begin
                    line[bank] <= in_addr[31:6];
                    dirty[bank] <= next_mask;
                    if (in_last) begin
                        closing <= 1;
                        state <= DRAIN;
                    end else if (&next_mask) begin
                        selected <= bank;
                        state <= ISSUE;
                    end
                end
            end
            ISSUE: if (accept_write) state <= WAIT_RET;
            WAIT_RET: state <= WAIT_RET;
            DRAIN: if (dirty[0] != 0 || dirty[LINES-1] != 0) begin
                selected <= dirty[0] == 0;
                state <= ISSUE;
            end else state <= DONE;
            DONE: if (done_ready) begin
                closing <= 0;
                state <= FILL;
            end
            default: state <= ERROR;
        endcase
    end
endmodule
