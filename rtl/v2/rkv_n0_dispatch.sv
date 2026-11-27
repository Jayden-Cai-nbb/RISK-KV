// Single-issue backend for trusted immutable programs. Only whole-chain cold reset clears it.
module rkv_n0_dispatch #(
    parameter int unsigned IMEM_WORDS = 32768,
    parameter int unsigned VOCAB = 151936,
    parameter int unsigned LOGIT_ROWS = 4
) (
    input  logic clk, cold_reset,
    input  logic [31:0] program_base, program_limit, logits_base,
    input  logic cmd_valid,
    output logic cmd_ready,
    input  logic [31:0] cmd_tag, cmd_addr, cmd_insns, cmd_logits_addr,
    input  logic cmd_slot, cmd_logits_valid,
    input  logic [31:0] cmd_args [8],
    output logic cq_valid,
    input  logic cq_ready,
    output logic [31:0] cq_tag, cq_logits_addr,
    output logic cq_slot, cq_logits_valid,
    output logic [1:0] cq_status, // 0 success, 1 invalid descriptor, 2 compute error
    input  logic loader_busy, npu_halted, npu_error, fabric_idle, fabric_error,
    output logic loader_start, npu_reset, launch, isolated,
    output logic [31:0] loader_addr, loader_count, npu_args [8]
);
    typedef enum logic [2:0] {IDLE, LOAD, WAIT_BUSY, WAIT_END, DRAIN, ARM, RUN, RESPONSE} state_t;
    state_t state;
    logic loaded, quiet_q, compute_failed;
    logic [1:0] arm_count;
    logic output_ok;
    // A loader request fetches whole 128-byte beats (four 32-byte instructions).
    wire [63:0] fetch_bytes = (({32'd0,cmd_insns} + 64'd3) >> 2) << 7;
    wire code_ok = cmd_addr[6:0] == 0 && cmd_addr >= program_base &&
                   cmd_insns != 0 && cmd_insns <= IMEM_WORDS/8 &&
                   {32'd0,cmd_addr} + fetch_bytes <= {32'd0,program_limit};
    always_comb begin
        output_ok = !cmd_logits_valid && cmd_logits_addr == 0;
        for (int unsigned i = 0; i < LOGIT_ROWS; i++)
            if (cmd_logits_valid && {32'd0,cmd_logits_addr} == {32'd0,logits_base} + 64'(i)*VOCAB*4 &&
                {32'd0,cmd_logits_addr} + 64'(VOCAB)*4 <= {32'd0,program_base})
                output_ok = 1'b1;
    end
    wire quiet = fabric_idle && !loader_busy && !fabric_error;
    wire drained = quiet && quiet_q;
    assign cmd_ready = !cold_reset && state == IDLE && drained && !isolated;
    assign loader_start = state == LOAD && !cold_reset && !fabric_error && !isolated;
    assign npu_reset = cold_reset || state != RUN;
    assign cq_valid = state == RESPONSE;

    always_ff @(posedge clk) begin
        if (cold_reset) begin
            state <= IDLE;
            loaded <= 0; quiet_q <= 0; compute_failed <= 0; isolated <= 0;
            launch <= 0; arm_count <= 0; loader_addr <= 0; loader_count <= 0;
            cq_tag <= 0; cq_slot <= 0; cq_status <= 0; cq_logits_valid <= 0; cq_logits_addr <= 0;
            for (int i=0; i<8; i++) npu_args[i] <= 0;
        end else begin
            quiet_q <= quiet;
            launch <= 0;
            if (fabric_error) isolated <= 1;
            case (state)
                IDLE: if (cmd_valid && cmd_ready) begin
                    cq_tag <= cmd_tag;
                    cq_slot <= cmd_slot;
                    cq_status <= 0;
                    cq_logits_addr <= 0;
                    cq_logits_valid <= 0;
                    arm_count <= 0;
                    compute_failed <= 0;
                    if (!code_ok || !output_ok) begin
                        cq_status <= 1;
                        state <= RESPONSE;
                    end else begin
                        cq_logits_addr <= cmd_logits_addr;
                        cq_logits_valid <= cmd_logits_valid;
                        for (int i=0; i<8; i++) npu_args[i] <= cmd_args[i];
                        if (loaded && loader_addr == cmd_addr && loader_count == cmd_insns)
                            state <= ARM;
                        else begin
                            loaded <= 0;
                            loader_addr <= cmd_addr;
                            loader_count <= cmd_insns;
                            state <= LOAD;
                        end
                    end
                end
                LOAD: if (loader_start) state <= WAIT_BUSY;
                WAIT_BUSY: if (loader_busy) state <= WAIT_END;
                WAIT_END: if (!loader_busy) state <= DRAIN;
                DRAIN: if (drained && !isolated) begin
                    loaded <= 1;
                    state <= ARM;
                end
                ARM: if (drained && !isolated) begin
                    if (arm_count == 2) begin state <= RUN; launch <= 1; end
                    else arm_count <= arm_count + 1'b1;
                end
                RUN: begin
                    if (npu_error) compute_failed <= 1;
                    if (npu_halted && drained && !isolated) begin
                        if (compute_failed || npu_error) begin
                            cq_status <= 2; cq_logits_valid <= 0; cq_logits_addr <= 0;
                        end
                        state <= RESPONSE;
                    end
                end
                RESPONSE: if (cq_ready) state <= IDLE;
                default: isolated <= 1;
            endcase
        end
    end
endmodule
