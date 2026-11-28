// Fall-through ordered fork. A B transaction has one tag, but each channel
// may transfer its half as soon as its private request queue has credit.
module rkv_b_fork #(parameter int DEPTH=4)(
    input logic clk,rst,valid,we,swap,
    input logic [24:0] address,input logic [1023:0] data,input logic [31:0] mask,
    input logic [1:0] credit,
    output logic ready,output logic [1:0] take,half_we,
    output logic [1:0][24:0] half_addr,output logic [1:0][511:0] half_data,
    output logic [1:0][15:0] half_mask
);
    localparam int A=$clog2(DEPTH);
    initial if(DEPTH<2 || (DEPTH&(DEPTH-1)))$fatal(1,"power-of-two fork depth required");
    typedef struct packed {logic we,swap;logic [24:0] address;logic [1023:0] data;logic [31:0] mask;} entry_t;
    entry_t q[DEPTH],incoming;
    logic [A:0] tail,head[2],used[2];
    logic [1:0] advance;
    assign incoming='{we:we,swap:swap,address:address,data:data,mask:mask};
    assign ready=used[0]<DEPTH && used[1]<DEPTH;
    for(genvar c=0;c<2;c++)begin
        assign used[c]=tail-head[c];
        wire present=used[c]!=0 || (valid && ready);
        entry_t e;assign e=used[c]!=0 ? q[head[c][A-1:0]] : incoming;
        wire upper=c[0]^e.swap;
        assign half_we[c]=e.we;assign half_addr[c]=e.address;
        assign half_data[c]=upper ? e.data[1023:512] : e.data[511:0];
        assign half_mask[c]=!e.we ? 16'd0 : upper ? e.mask[31:16] : e.mask[15:0];
        wire needed=!e.we || |half_mask[c];
        assign take[c]=present && needed && credit[c];
        assign advance[c]=present && (!needed || credit[c]);
        always_ff @(posedge clk) if(rst) head[c]<='0;else if(advance[c])head[c]<=head[c]+1'b1;
    end
    always_ff @(posedge clk) begin
        if(rst)tail<='0;
        else if(valid && ready)begin q[tail[A-1:0]]<=incoming;tail<=tail+1'b1;end
    end
endmodule
