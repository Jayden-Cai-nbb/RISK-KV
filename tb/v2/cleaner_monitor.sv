// MB05. Count from accepted start to first sampled done_valid, excluding the caller's ACK wait.
`timescale 1ns/1ps
module cleaner_monitor (
    input logic clk, cold_reset, start_valid, start_ready, full_object, done_valid,
    input logic [63:0] reads_retired, writes_retired
);
    longint unsigned cycle = 0;
    logic measuring = 0;
    logic full;
    longint unsigned start_cycle, initial_reads, initial_writes;
    always @(posedge clk) begin
        cycle <= cycle + 1;
        if (cold_reset)
            measuring <= 0;
        else if (start_valid && start_ready) begin
            measuring <= 1;
            full <= full_object;
            start_cycle <= cycle;
            initial_reads <= reads_retired;
            initial_writes <= writes_retired;
        end else if (measuring && done_valid) begin
            measuring <= 0;
            $display("MB05_DONE %0d %0d %0d %0d %0d", cycle, full, cycle-start_cycle,
                     reads_retired-initial_reads, writes_retired-initial_writes);
        end
    end
endmodule

bind rkv_m1_cleaner cleaner_monitor mb05 (.*);
