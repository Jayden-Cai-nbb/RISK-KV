module tb_b_fork;
    bit clk;always #1 clk=~clk;
    logic rst=1,valid=0,we,swap,ready;
    logic [24:0] address;logic [1023:0] data;logic [31:0] mask;
    logic [1:0] credit,take,half_we;logic [1:0][24:0] half_addr;
    logic [1:0][511:0] half_data;logic [1:0][15:0] half_mask;
    rkv_b_fork dut(.*);
    typedef struct packed {logic we;logic [24:0] addr;logic [511:0] data;logic [15:0] mask;} half_t;
    half_t reference[2][$];int sent,taken[2],cycles;bit accepted;
    initial begin
        repeat(4)@(negedge clk);rst=0;
        while(sent<2048 || reference[0].size() || reference[1].size() || dut.used[0] || dut.used[1])begin
            if(!valid || accepted)begin
                valid=sent<2048;
                we=sent%3!=0;swap=sent[0];address=sent;
                case(sent%5)
                    0:mask=32'hffffffff;1:mask=32'h0000aaaa;2:mask=32'haaaa0000;3:mask=0;default:mask=32'h00ffff00;
                endcase
                for(int i=0;i<32;i++)data[i*32+:32]=sent*32+i;
            end
            credit[0]=(cycles%21)<17;credit[1]=(cycles%31)>12;
            @(posedge clk);accepted=valid && ready;
            if(accepted)begin
                for(int c=0;c<2;c++)begin
                    logic upper;half_t x;upper=c[0]^swap;
                    x.we=we;x.addr=address;x.data=data[512*upper+:512];x.mask=we ? mask[16*upper+:16] : 0;
                    if(!we || |x.mask)reference[c].push_back(x);
                end
                sent++;
            end
            for(int c=0;c<2;c++)if(take[c])begin
                half_t x;if(!credit[c] || !reference[c].size())$fatal(1,"unreserved half");
                x=reference[c].pop_front();
                if(x!={half_we[c],half_addr[c],half_data[c],half_mask[c]})$fatal(1,"lost or reordered half");
                taken[c]++;
            end
            cycles++;if(cycles>15000)$fatal(1,"fork made no progress");@(negedge clk);
        end
        $display("B_FORK_PASS %0d %0d %0d %0d",sent,taken[0],taken[1],cycles);$finish;
    end
endmodule
