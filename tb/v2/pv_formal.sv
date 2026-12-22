// Bounded safety harness. Arbitrary response, reset, grant, cancellation and
// backpressure sequences. Arithmetic is checked separately by Verilator.
module pv_formal (
    input wire clk, cpu_reset, cancel, grant, ready, response, retired,
    input wire out_ready, pop, error, submit,
    input wire [31:0] identity,
    output reg saw_success, saw_cancel, saw_fault
);
    reg active;
    wire start, offer, store, done, killed, result, fault, resp_ready;
    wire [31:0] owner;
    rkv_pv_stream #(.W(64), .LOOKAHEAD(1), .FORWARD(1), .ZERO_SKIP(1), .SHARED(1)) dut (
        .clk, .cold_reset(!active), .cpu_reset, .cancel, .cmd_valid(submit), .lease_ok(grant),
        .cmd_ready(start), .cmd_tag(identity), .projection(1'b0), .scale_ready(1'b1),
        .length(14'd2), .tail_base(26'd0), .append(512'd0),
        .act_valid(1'b1), .prob({64{8'd1}}), .offsets(10'b0), .page0(26'd0), .page1(26'd16),
        .req_valid(offer), .req_ready(ready), .req_write(store), .rsp_valid(response),
        .rsp_ready(resp_ready), .rsp_data(512'd0), .wr_retired(retired), .mem_error(error),
        .result_valid(result), .result_ready(out_ready), .done_valid(done),
        .done_cancel(killed), .done_tag(owner), .done_ready(pop), .fault
    );
    reg busy, sent, acked, issued, received, abort_seen, prior_fault, blocked, status;
    reg [31:0] tag;
    reg [4:0] words;
    wire open = submit && start;
    wire wr = offer && ready && store;
    wire rd = offer && ready && !store;
    always @(posedge clk) begin
        active <= 1;
        if (!active) begin
            busy<=0; prior_fault<=0; blocked<=0;
            saw_success<=0; saw_cancel<=0; saw_fault<=0;
        end else begin
            if (open) begin
                assert(grant && !busy && !fault && !cpu_reset && !cancel);
                busy<=1; sent<=0; acked<=0; issued<=0; received<=0;
                abort_seen<=0; tag<=identity; words<=0;
            end
            if (busy) begin
                assert(owner==tag && !start);
                if (words<16 && (cpu_reset || cancel)) abort_seen<=1;
            end
            if (wr) begin assert(busy && !sent); sent<=1; end
            if (rd) begin assert(busy && sent && !issued); issued<=1; end
            if (response && resp_ready) received<=1;
            if (retired && (sent || wr)) acked<=1;
            if (result || done) begin
                assert(busy && sent && acked && issued && received && !fault);
                assert(!retired && !response && !error);
            end
            if (result && out_ready) begin
                assert(words < 16);
                words <= words + 1;
            end
            if (done) begin
                assert(words==16 && killed==abort_seen);
                if (blocked) assert(killed==status);
                if (pop) begin
                    busy<=0;
                    if (killed) saw_cancel<=1;
                    else saw_success<=1;
                end
            end
            if (error || retired || response) assert(!open && !done);
            if (fault) begin
                assert(!open && !offer && !result && !done);
                saw_fault<=1;
            end
            if (prior_fault) assert(fault);
            status<=killed;
            blocked<=done && !pop;
            prior_fault<=fault;
        end
    end
endmodule
