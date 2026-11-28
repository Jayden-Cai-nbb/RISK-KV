// Passive counters sampled in half-open core-clock intervals. The CPU executes
// the same image in every run; sampling does not issue any device transactions.
module w1_restore_monitor (
    input logic clk,resetn,workflow_start,workflow_finish,accept,cq_valid,
    input logic [1:0] op,
    input logic [31:0] cq_tag,
    input logic bus_valid,bus_ready,
    input logic [4:0] bus_word,
    input logic segment_valid,segment_ready,copy_accept,copy_vertical,
    input logic request_accept,request_write,source_read,flush_complete,
    input logic [31:0] request_addr,
    input logic [127:0] request_mask,
    input logic [1:0] data_take,
    input logic [1:0][63:0] data_mask,
    input logic [63:0] instructions,retired_reads,retired_writes
);
    localparam int INSNS=0, STATUS_WAIT=1, SEGMENT_WAIT=2, OTHER_WAIT=3, MMIO=4,
        SHAPES=5, SEGMENTS=6, DESCS=7, VERTICAL=8, SRC=9, RMW=10, WRITES=11,
        STROBES=12, FENCES=13, NATIVE_R=14, NATIVE_W=15, FEED_IDLE=16, METRICS=17;
    localparam logic [63:0] BASIS=64'hcbf29ce484222325, PRIME=64'h100000001b3;
    logic [63:0] total[METRICS], at_accept[METRICS], at_start[METRICS],digest;
    logic restoring,cq_q;
    assign total[INSNS]=instructions;
    assign total[NATIVE_R]=retired_reads;
    assign total[NATIVE_W]=retired_writes;
    wire wait_bus=bus_valid && !bus_ready;
    wire transfer=bus_valid && bus_ready;
    wire [7:0] strobed_bytes=(data_take[0] ? 8'($countones(data_mask[0])) : 0)
                             +(data_take[1] ? 8'($countones(data_mask[1])) : 0);
    function automatic logic [63:0] mix(input logic [63:0] h,word);
        return (h^word)*PRIME;
    endfunction
    always_ff @(posedge clk) begin
        if(!resetn) begin
            cq_q<=0;restoring<=0;digest<=BASIS;
            for(int i=STATUS_WAIT;i<=FENCES;i++) total[i]<=0;
            total[FEED_IDLE]<=0;
        end else begin
            cq_q<=cq_valid;
            if(wait_bus) case(bus_word)
                9: total[STATUS_WAIT]<=total[STATUS_WAIT]+1;
                19: total[SEGMENT_WAIT]<=total[SEGMENT_WAIT]+1;
                default: total[OTHER_WAIT]<=total[OTHER_WAIT]+1;
            endcase
            if(transfer) begin
                total[MMIO]<=total[MMIO]+1;
                if(bus_word==18) total[SHAPES]<=total[SHAPES]+1;
            end
            if(segment_valid && segment_ready) total[SEGMENTS]<=total[SEGMENTS]+1;
            if(segment_ready && !segment_valid) total[FEED_IDLE]<=total[FEED_IDLE]+1;
            if(copy_accept) begin
                total[DESCS]<=total[DESCS]+1;
                if(copy_vertical) total[VERTICAL]<=total[VERTICAL]+1;
            end
            if(|data_take) total[STROBES]<=total[STROBES]+64'(strobed_bytes);
            if(flush_complete) total[FENCES]<=total[FENCES]+1;
            if(restoring && request_accept) begin
                digest<=mix(mix(mix(mix(digest,64'(request_addr)),64'(request_write)),request_mask[63:0]),request_mask[127:64]);
                if(request_write) total[WRITES]<=total[WRITES]+1;
                else if(source_read) total[SRC]<=total[SRC]+1;
                else total[RMW]<=total[RMW]+1;
            end
            if(workflow_start) begin
                for(int i=0;i<METRICS;i++) at_start[i]<=total[i];
            end
            if(accept) begin
                for(int i=0;i<METRICS;i++) at_accept[i]<=total[i];
                restoring<=op==2;digest<=BASIS;
            end
            if(cq_valid && !cq_q) begin
                $write("W1_PROFILE %0d",cq_tag);
                for(int i=0;i<METRICS;i++) $write(" %0d",total[i]-at_accept[i]);
                $display(" %0d",digest);$fflush();restoring<=0;
            end
            if(workflow_finish) begin
                $write("W1_FIRMWARE");
                for(int i=0;i<METRICS;i++) $write(" %0d",total[i]-at_start[i]);
                $display("");$fflush();
            end
        end
    end
endmodule
