// Four pending scale-read addresses. The limit is fixed before a run; one
// entry reproduces the slice's registered A port. Reset with the same system
// reset as that port, so a kernel reset cannot discard an accepted read.
module rkv_scale_queue (
    input logic clk,sys_rst,input logic [2:0] limit,
    input logic in_valid,output logic in_ready,input logic [31:0] in_addr,
    output logic out_valid,input logic out_ready,output logic [31:0] out_addr,
    output logic [2:0] level
);
    logic [1:0] head,tail;
    logic [31:0] addr[4];
    assign out_valid=level!=0;
    assign out_addr=addr[head];
    wire pop=out_valid && out_ready;
    assign in_ready=level<limit || pop;
    wire push=in_valid && in_ready;
    always_ff @(posedge clk)begin
        if(sys_rst)begin head<=0;tail<=0;level<=0;end
        else begin
            if(push)begin addr[tail]<=in_addr;tail<=tail+1'b1;end
            if(pop)head<=head+1'b1;
            level<=level+3'(push)-3'(pop);
        end
    end
endmodule
