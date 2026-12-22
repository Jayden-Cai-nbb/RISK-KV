// One private 64-channel slice of a GQA PV command, two query heads.
// W=1 is the openTPU 16-position VT layout, W=8 is striped, W=64 token-major.
// Each accepted ACT packet includes *leased* 16-token page addresses (64 B units).
// Output beats are private scratch. Only a successful CQ transfer publishes data.
// Cold reset requires external quiescence. CPU reset kills publication only.
module rkv_pv_stream #(
    parameter integer W = 64,
    parameter bit LOOKAHEAD = 1,
    parameter bit FORWARD = 1,
    parameter bit ZERO_SKIP = 0,
    parameter bit SHARED = 0
) (
    input wire clk, cold_reset, cpu_reset, cancel,
    input wire cmd_valid, lease_ok, projection,
    output wire scale_valid,
    input wire scale_ready,
    output wire [511:0] scale_data,
    output wire cmd_ready,
    input wire [31:0] cmd_tag,
    input wire [13:0] length,
    input wire [25:0] tail_base,
    input wire [511:0] append,
    input wire act_valid,
    output wire act_ready,
    input wire [511:0] prob,
    input wire [9:0] offsets,
    input wire [25:0] page0, page1,
    output wire req_valid, req_write,
    input wire req_ready,
    output wire [25:0] req_line,
    output wire [511:0] req_data,
    output wire [63:0] req_strb,
    input wire rsp_valid,
    output wire rsp_ready,
    input wire [511:0] rsp_data,
    input wire wr_retired, mem_error,
    output wire result_valid,
    input wire result_ready,
    output wire [383:0] result,
    output wire done_valid, done_cancel,
    output wire [31:0] done_tag,
    input wire done_ready,
    output reg fault
);
    localparam integer L = W == 1 ? 4 : W;   // output channels per beat
    localparam integer T = 64 / L;           // positions per beat
    localparam integer BANKS = 64 / L;
    localparam bit FWD = FORWARD && W == 64;

    localparam bit SKIP = ZERO_SKIP && FWD;
    // The shared implementation can instead read W8 projection columns.
    // tail_base then names 4 FP32 output-scale lines, followed by K/128
    // exponent lines. These compete for the same request port as the data.
    reg project;
    reg [4:0] meta_sent, meta_got, meta_count;
    reg [319:0] exponent[0:15];
    wire weight = SHARED && project;
    wire meta = weight && meta_got < meta_count;
    wire forwarding = FWD && !weight;
    reg busy, killed, complete, drained;
    reg [31:0] tag;
    reg [13:0] count;
    reg [25:0] tail;
    reg [511:0] value;
    reg [4:0] written, retired;
    reg [8:0] loaded, issued, taken;
    reg [5:0] tx, rx;
    reg [6:0] pending;
    reg [511:0] a[0:1];
    reg [9:0] da[0:1];
    reg [25:0] lo[0:1], hi[0:1];
    wire live = busy && !cold_reset && !fault;
    wire [8:0] groups = 9'((count + 14'd31) >> 5);
    wire [5:0] tail_n = {1'b0, count[4:0]} == 0 ? 6'd32 : {1'b0,count[4:0]};
    wire tx_last = (issued + 1 == groups);
    wire rx_last = (taken + 1 == groups);
    wire [5:0] valid_n = rx_last ? tail_n : 6'd32;
    wire [5:0] fetch_n = tx_last ? tail_n - 6'(forwarding) : 6'd32;
    wire [5:0] tx_limit = 6'(((32'(fetch_n)+T-1)/T)*BANKS);
    wire [5:0] rx_limit = 6'(((32'(valid_n)+T-1)/T)*BANKS);
    // The ACT producer has already quantized P*VS. A token may be elided
    // iff every consumer has zero coefficient or an out-of-window exponent.
    // Separate issue/return masks survive arbitrary stalls and ordered latency.
    reg [31:0] to_send[0:1], to_use[0:1];
    wire [31:0] incoming, local_tail;
    wire [5:0] load_n = loaded+1==groups ? tail_n : 6'd32;
    genvar pos;
    generate for (pos=0;pos<32;pos=pos+1) begin: eligibility
        assign incoming[pos] = pos<load_n &&
            ((offsets[4:0]<=16 && prob[8*pos +: 8]!=0) ||
             (offsets[9:5]<=16 && prob[256+8*pos +: 8]!=0));
        assign local_tail[pos] = forwarding && loaded+1==groups && (pos+1==load_n);
    end endgenerate
    function automatic [5:0] first_bit(input [31:0] mask);
        reg [31:0] one;
        begin
            one = mask & (~mask + 1'b1);
            first_bit = {1'b0, |(one & 32'hffff0000), |(one & 32'hff00ff00),
                         |(one & 32'hf0f0f0f0), |(one & 32'hcccccccc), |(one & 32'haaaaaaaa)};
        end
    endfunction
    wire [31:0] send_mask = to_send[issued[0]], use_mask = to_use[taken[0]];
    wire [31:0] send_next = send_mask & (send_mask-1'b1);
    wire [31:0] use_next = use_mask & (use_mask-1'b1);
    wire [5:0] tx_pos = SKIP ? first_bit(send_mask) : 6'((32'(tx)/BANKS)*T);
    wire [5:0] rx_pos = SKIP ? first_bit(use_mask) : 6'((32'(rx)/BANKS)*T);
    wire tx_empty = SKIP ? send_mask==0 : tx_limit==0;
    wire tx_end = SKIP ? send_next==0 : (tx_limit==0 || tx+1==tx_limit);
    wire rx_end = SKIP ? use_next==0 : (rx+1==rx_limit);
    wire [3:0] last_pos = count[3:0] - 4'd1;
    wire write_phase = written < 5'(BANKS);
    wire can_read = !meta && !write_phase && (FWD || retired == 5'(BANKS)) && issued < loaded &&
                    (LOOKAHEAD || issued == taken);
    wire [25:0] rd_base = tx_pos[4] ? hi[issued[0]] : lo[issued[0]];
    wire [25:0] rd_line = rd_base + 26'((32'(tx)%BANKS)*(16/T) + (32'(tx_pos)%16)/T);
    wire [25:0] wr_line = tail + 26'(32'(written)*(16/T) + 32'(last_pos)/T);
    // No memory response is legal in IDLE or after drain. Close both
    // ownership boundaries combinationally, including the fault detection edge.
    wire clean_boundary = !(mem_error || wr_retired || rsp_valid);
    assign cmd_ready = clean_boundary && !busy && !cold_reset && !fault && !cpu_reset && !cancel &&
                       lease_ok && length > 0 && length <= 8192 &&
                       (!projection || (SHARED && length <= 2048 && length[6:0] == 0));
    assign act_ready = live && loaded < groups && loaded < taken + 2;
    assign req_valid = live && (meta ? meta_sent < meta_count : (write_phase || (can_read && !tx_empty)));
    assign req_write = write_phase;
    assign req_line = meta ? tail + 26'(meta_sent) : (write_phase ? wr_line : rd_line);
    // Scatter one producer vector into just the enabled byte lanes of each sector.
    genvar s;
    generate for (s=0; s<64; s=s+1) begin: scatter
        localparam integer CH = W == 1 ? s / T : s % L;
        localparam integer TIME = W == 1 ? s % T : s / L;
        assign req_data[8*s +: 8] = value[8*((32'(written)%BANKS)*L+CH) +: 8];
        assign req_strb[s] = (32'(last_pos) % T == TIME);
    end endgenerate
    wire wr_fire = req_valid && req_ready && req_write;
    wire rd_fire = req_valid && req_ready && !req_write;
    wire empty_group = SKIP && use_mask==0;
    wire bypass = empty_group || (forwarding && rx_last && rx_pos+1==valid_n);
    wire [511:0] v_in = bypass ? value : rsp_data;

    // Stage 1. Each physical V byte fans out to both GQA rows. Zero the tail
    // in the datapath, even if a memory beat contains nonzero invalid bytes.
    reg mul_valid, mul_last, mul_first, seg_first, seg_last;
    reg [9:0] mul_da;
    reg [3:0] bank;
    reg folding, fold_first, fold_last;
    reg [3:0] cursor, result_index;
    reg [9:0] fold_da;
    reg [3:0] mul_block;
    reg [319:0] weight_exp;
    wire advance = !(mul_valid && mul_last && folding);
    assign scale_valid = live && meta && meta_got < 4 && rsp_valid && pending != 0;
    assign scale_data = rsp_data;
    assign rsp_ready = live && pending != 0 &&
                       (meta ? (meta_got >= 4 || scale_ready) : (advance && taken < loaded && !bypass));
    wire rsp_fire = rsp_valid && rsp_ready;
    wire take = (rsp_fire && !meta) || (live && advance && taken < loaded && bypass && issued > taken);
    wire [511:0] coef = empty_group ? 512'd0 : a[taken[0]];
    wire signed [20:0] sums[0:2*L-1];

    genvar head, ch, k, level, idx;
    generate for (head=0; head<2; head=head+1) begin: row
        for (ch=0; ch<L; ch=ch+1) begin: lane
            // The tree spans the T adjacent positions represented in this layout.
            wire signed [20:0] tree[1:2*T-1] /* verilator split_var */;
            for (k=0; k<T; k=k+1) begin: leaf
                localparam integer BYTE_IDX = W == 1 ? ch*T+k : k*L+ch;
                wire signed [7:0] v = v_in[8*BYTE_IDX +: 8];
                wire signed [7:0] p = (32'(rx_pos)+k < 32'(valid_n)) ?
                    coef[(head*32+32'(rx_pos)+k)*8 +: 8] : 8'd0;
                reg signed [15:0] prod;
                always @(posedge clk) if (take) prod <= p * v;
                assign tree[T+k] = {{5{prod[15]}},prod};
            end
            for (level=1; level<T; level=level+1) begin: reduce
                assign tree[level] = tree[2*level] + tree[2*level+1];
            end
            assign sums[head*L+ch] = tree[1];
        end
    end endgenerate

    // Stage 2. Accumulate one 32-position quantizer group. Snapshot its
    // final sums while the next group starts, preserving all signed bits.
    reg signed [20:0] part[0:127];
    reg signed [20:0] snapshot[0:127];
    wire push = mul_valid && advance && mul_last;
    generate for (idx=0; idx<128; idx=idx+1) begin: accum
        localparam integer SEL = (idx%64)/L;
        wire signed [20:0] term = sums[(idx/64)*L+idx%L];
        wire signed [20:0] combined = mul_first ? term : part[idx] + term;
        wire hit = bank == 4'(SEL);
        always @(posedge clk) begin
            if (mul_valid && advance && hit) part[idx] <= combined;
            if (push) snapshot[idx] <= hit ? combined : part[idx];
            else if (folding) snapshot[idx] <= snapshot[(idx/64)*64+(idx+4)%64];
        end
    end endgenerate

    // Only eight shifters: native W8 scale offsets are constant for each
    // 32-token segment. Do not round between segments. Shifts > 16 drop.
    wire [3:0] read_index = complete ? result_index : cursor;
    generate for (idx=0; idx<8; idx=idx+1) begin: scale
        reg signed [47:0] totals[0:15];
        wire [5:0] shift = {1'b0,fold_da[(idx/4)*5 +: 5]} +
                           (weight ? {1'b0,weight_exp[(idx%4)*5 +: 5]} : 6'd0);
        wire signed [20:0] small_sum = snapshot[(idx/4)*64+idx%4];
        wire signed [47:0] wide = {{27{small_sum[20]}},small_sum};
        wire signed [47:0] addend = shift > 16 ? 48'sd0 : wide <<< (6'd16-shift);
        wire signed [47:0] old = totals[read_index];
        always @(posedge clk)
            if (folding) totals[cursor] <= fold_first ? addend : old + addend;
        assign result[idx*48 +: 48] = old;
    end endgenerate

    assign result_valid = clean_boundary && live && complete && retired == 5'(BANKS) && !drained;
    assign done_valid = clean_boundary && live && drained;
    // Publication eligibility freezes at the final private-result handshake.
    // A later CPU reset cannot rewrite a held CQ. The owner checks the tag.
    assign done_cancel = killed;
    assign done_tag = tag;

    always @(posedge clk) begin
        if (cold_reset) begin
            busy <= 0;
            fault <= 0;
            mul_valid <= 0;
            folding <= 0;
            killed <= 0;
        end else if (mem_error || (wr_retired && (!live || (written==retired && !wr_fire))) ||
                     (rsp_valid && (!live || (pending==0 && !rd_fire)))) begin
            fault <= 1;
        end else if (cmd_valid && cmd_ready) begin
            busy <= 1;
            killed <= 0;
            complete <= 0;
            drained <= 0;
            tag <= cmd_tag;
            count <= length;
            tail <= tail_base;
            value <= append;
            project <= projection;
            meta_sent <= 0;
            meta_got <= 0;
            meta_count <= 5'd4 + length[11:7];
            written <= (SHARED && projection) ? 5'(BANKS) : 0;
            retired <= (SHARED && projection) ? 5'(BANKS) : 0;
            loaded <= 0;
            issued <= 0;
            taken <= 0;
            tx <= 0;
            rx <= 0;
            pending <= 0;
            result_index <= 0;
            mul_valid <= 0;
            folding <= 0;
        end else if (live) begin
            if (!drained && (cpu_reset || cancel)) killed <= 1;
            if (act_valid && act_ready) begin
                to_send[loaded[0]] <= incoming & ~local_tail;
                to_use[loaded[0]] <= incoming | local_tail;
                a[loaded[0]] <= prob;
                da[loaded[0]] <= offsets;
                lo[loaded[0]] <= page0;
                hi[loaded[0]] <= page1;
                loaded <= loaded + 1;
            end
            if (wr_fire) written <= written + 1;
            if (wr_retired) retired <= retired + 1;
            if (meta && rd_fire) meta_sent <= meta_sent + 1;
            if (meta && rsp_fire) begin
                if (meta_got >= 4) begin
                    for (integer j=0;j<64;j=j+1)
                        exponent[4'(meta_got-4)][j*5 +: 5] <= rsp_data[j*8 +: 5];
                end
                meta_got <= meta_got + 1;
            end
            if ((rd_fire && !meta) || (can_read && tx_empty)) begin
                to_send[issued[0]] <= send_next;
                if (tx_end) begin
                    issued <= issued + 1;
                    tx <= 0;
                end else tx <= tx + 1;
            end
            pending <= pending + 7'(rd_fire) - 7'(rsp_fire);
            if (advance) mul_valid <= take;
            if (take) begin
                mul_first <= rx < 6'(BANKS);
                mul_last <= rx_end;
                to_use[taken[0]] <= use_next;
                seg_first <= taken == 0;
                seg_last <= rx_last;
                mul_da <= da[taken[0]];
                mul_block <= taken[5:2];
                bank <= 4'(32'(rx)%BANKS);
                if (rx_end) begin
                    taken <= taken+1;
                    rx <= 0;
                end else rx <= rx + 1;
            end
            if (push) begin
                folding <= 1;
                fold_da <= mul_da;
                weight_exp <= exponent[mul_block];
                fold_first <= seg_first;
                fold_last <= seg_last;
                cursor <= 0;
            end else if (folding) begin
                weight_exp <= weight_exp >> 20;
                if (cursor == 15) begin
                    folding <= 0;
                    if (fold_last) complete <= 1;
                end
                cursor <= cursor + 1;
            end
            if (result_valid && result_ready) begin
                if (result_index==15) drained <= 1;
                result_index <= result_index + 1;
            end
            if (done_valid && done_ready) busy <= 0;
        end
    end
endmodule
