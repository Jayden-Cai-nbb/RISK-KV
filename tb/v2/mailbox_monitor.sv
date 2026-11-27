// MB07. Sample the same positive edge as the host RAM and lifecycle controller.
`timescale 1ns/1ps
module mailbox_monitor (
    input logic clk, cold_reset, host_write, cmd_valid, cmd_ready, cq_valid, ack_valid,
    input logic [15:0] host_addr,
    input logic [31:0] host_wdata, cmd_op, cq_op, cq_status
);
    import rkv_m1_layout_pkg::*;
    longint unsigned cycle = 0;
    logic previous_cq = 0;
    logic [31:0] action = 0;
    logic [31:0] serial = 0;
    longint unsigned ring_cycle = 0;
    always @(posedge clk) begin
        cycle <= cycle + 1;
        if (cold_reset) begin
            previous_cq <= 0;
            serial <= 0;
            action <= 0;
        end else begin
            previous_cq <= cq_valid;
            if (host_write && host_addr == 16'(MAILBOX_BASE + 4 * MB_ACTION))
                action <= host_wdata;
            if (host_write && host_addr == 16'(MAILBOX_BASE + 4 * MB_DOORBELL)) begin
                serial <= host_wdata;
                ring_cycle <= cycle;
                $display("MB07_RING %0d %0d %0d", cycle, host_wdata, action);
            end
            if (cmd_valid && cmd_ready) begin
                if (serial == 0 || action != 1) $fatal(1, "MB07 unmatched submit");
                $display("MB07_SUBMIT %0d %0d %0d %0d", cycle, serial, cmd_op, cycle-ring_cycle);
            end
            if (cq_valid && !previous_cq)
                $display("MB07_CQ %0d %0d %0d %0d", cycle, serial, cq_op, cq_status);
            if (ack_valid)
                $display("MB07_ACK_ATTEMPT %0d %0d %0d", cycle, serial, cycle-ring_cycle);
        end
    end
endmodule

bind rkv_m1_cpu mailbox_monitor mb07 (
    .clk(clk), .cold_reset(cold_reset), .host_write(host_valid && !host_ready && host_wstrb == 4'hf),
    .host_addr(host_addr), .host_wdata(host_wdata), .cmd_valid(cmd_valid), .cmd_ready(cmd_ready),
    .cmd_op(cmd_op), .cq_valid(cq_valid), .cq_op(cq_op), .cq_status(cq_status), .ack_valid(ack_valid)
);
