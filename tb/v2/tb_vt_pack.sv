// Replay real byte destinations in original order and independently check every
// enabled output byte. Synthetic conflicts follow the two measured commands.
module tb_vt_pack #(parameter integer LINES=2, BANK_BIT=10);
    localparam integer N=229376;
    reg clk=0, cold_reset=1, in_valid=0, wr_ready=0, wr_retired=0, wr_error=0, done_ready=0;
    wire in_ready, wr_valid, done_valid, fault;
    wire [31:0] wr_addr;
    wire [511:0] wr_data;
    wire [63:0] wr_strb;
    reg [40:0] stream [0:N+3];
    reg [40:0] stim;
    wire [31:0] in_addr = stim[39:8];
    wire [7:0] in_byte = stim[7:0];
    wire in_last = stim[40];
    rkv_vt_pack #(.LINES(LINES), .BANK_BIT(BANK_BIT)) dut(.*);
    always #5 clk = ~clk;

    integer i, b, cycle=0, sent=0, commands=0, writes=0, bytes=0, ticks=0;
    integer pending=0, late=0, direct=0;
    reg [31:0] rng=32'h74401234;
    reg [63:0] mask [0:1];
    reg [511:0] gold [0:1];
    reg [25:0] tag [0:1];
    reg [607:0] held;
    reg stalled=0, closed=0, consumed=0, prior_done=0;
    string path;
    initial begin
        if (!$value$plusargs("TRACE=%s",path)) $fatal(1,"Missing TRACE");
        $readmemh(path,stream,0,N-1);
        // Evict a partial line, revisit it, then drain two banks.
        stream[N]   = {1'b0,32'h05,8'ha1};
        stream[N+1] = {1'b0,32'h85,8'hb2};
        stream[N+2] = {1'b0,32'h06,8'hc3};
        stream[N+3] = {1'b1,32'h47f,8'hd4};
        mask[0]=0; mask[1]=0;
        repeat(3) @(negedge clk);
        cold_reset=0;
        while (commands<3) begin
            rng={rng[30:0],rng[31]^rng[21]^rng[1]^rng[0]};
            if (!in_valid || consumed) begin
                in_valid=(sent<N+4 && rng[4:2]!=0);
                if (in_valid) stim=stream[sent];
            end
            wr_ready=(rng[1:0]!=0);
            done_ready=(rng[8:7]==0);
            wr_retired=(pending==1 || (wr_valid && wr_ready && !closed && rng[14:12]==0));
            @(posedge clk);
            cycle=cycle+1;
            if (cycle>1000000 || fault) $fatal(1,"Unexpected fault or timeout");
            if (stalled && (!wr_valid || held!=={wr_addr,wr_data,wr_strb})) $fatal(1,"Changed offer");
            if (prior_done && !done_valid) $fatal(1,"Lost completion");
            stalled=wr_valid && !wr_ready;
            held={wr_addr,wr_data,wr_strb};
            prior_done=done_valid && !done_ready;
            consumed=in_valid && in_ready;
            if (closed && in_ready) $fatal(1,"Reopened before consumption");
            if (consumed) begin
                b=LINES==2 && in_addr[BANK_BIT];
                if (mask[b]!=0 && tag[b]!==in_addr[31:6]) $fatal(1,"Overwrote dirty line");
                mask[b][in_addr[5:0]]=1;
                gold[b][in_addr[5:0]*8 +: 8]=in_byte;
                tag[b]=in_addr[31:6];
                sent=sent+1;
                if (in_last) closed=1;
            end
            if (pending>0) begin
                if (wr_valid || in_ready || done_valid) $fatal(1,"Premature retirement");
                pending=pending-1;
            end
            if (wr_valid && wr_ready) begin
                b=LINES==2 && wr_addr[BANK_BIT];
                if (wr_addr[5:0]!=0 || tag[b]!==wr_addr[31:6] || mask[b]!==wr_strb || !wr_strb)
                    $fatal(1,"Address or mask mismatch");
                for (i=0;i<64;i=i+1) if (wr_strb[i]) begin
                    if (gold[b][i*8 +: 8]!==wr_data[i*8 +: 8]) $fatal(1,"Wrong byte");
                    bytes=bytes+1;
                end
                writes=writes+1;
                mask[b]=0;
                if (closed) begin pending=127; late=late+1; end
                else if (wr_retired) direct=direct+1;
                else pending=1+rng[11:9];
            end
            if (done_valid) begin
                if (!closed || mask[0]!=0 || mask[1]!=0 || pending) $fatal(1,"Early completion");
                if (done_ready) begin
                    commands=commands+1;
                    closed=0;
                    if (commands==2) begin
                        ticks=cycle;
                        if (sent!=N || bytes!=N || direct==0 || late<2) $fatal(1,"Incomplete replay");
                        $display("TRACE lines=%0d cycles=%0d bytes=%0d writes=%0d immediate=%0d late=%0d",
                                 LINES,ticks,bytes,writes,direct,late);
                    end
                end
            end
            @(negedge clk);
        end
        if (bytes!=N+4) $fatal(1,"Conflict drain failed");
        in_valid=0;
        wr_retired=1;
        repeat (3) @(negedge clk);
        if (!fault || done_valid || in_ready) $fatal(1,"Unexpected retirement not quarantined");
        $display("PASS");
        $finish;
    end
endmodule
