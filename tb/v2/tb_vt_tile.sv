module tb_vt_tile;
    reg clk=0, cold_reset=1, start_valid=0, in_valid=0, out_ready=0;
    reg [6:0] rows=0;
    wire start_ready, in_ready, out_valid, out_last;
    reg [511:0] in_data, expected, held;
    wire [511:0] out_data;
    rkv_vt_tile dut(.*);
    always #5 clk=~clk;

    string path;
    integer f, n, i, tile, inputs=0, outputs=0, cycle=0;
    reg [31:0] rng=32'hbeef7440;
    reg blocked=0;
    always @(posedge clk) begin
        cycle=cycle+1;
        if (cycle>10000) $fatal(1,"Timeout");
        if (blocked && (!out_valid || held!==out_data)) $fatal(1,"Unstable read");
        blocked=out_valid && !out_ready;
        held=out_data;
        rng<={rng[30:0],rng[31]^rng[21]^rng[1]^rng[0]};
    end

    initial begin
        if (!$value$plusargs("TRACE=%s",path)) $fatal(1,"Missing TRACE");
        f=$fopen(path,"r");
        if (!f) $fatal(1,"Missing file");
        repeat(3) @(negedge clk);
        cold_reset=0;
        rows=65;
        start_valid=1;
        @(negedge clk);
        if (start_ready || in_ready || out_valid) $fatal(1,"Oversize tile accepted");
        for (tile=0;tile<16;tile=tile+1) begin
            if ($fscanf(f,"%d",n)!=1) $fatal(1,"Missing count");
            rows=n;
            start_valid=1;
            @(posedge clk);
            if (!start_ready) $fatal(1,"Missing handshake");
            @(negedge clk);
            start_valid=0;
            for (i=0;i<n;i=i+1) begin
                if ($fscanf(f,"%h",in_data)!=1) $fatal(1,"Missing row");
                if (rng[2:1]==0) @(negedge clk);
                in_valid=1;
                @(posedge clk);
                if (!in_ready || start_ready || out_valid) $fatal(1,"Fill handshake");
                inputs=inputs+1;
                @(negedge clk);
                in_valid=0;
            end
            for (i=0;i<64;i=i+1) begin
                if ($fscanf(f,"%h",expected)!=1) $fatal(1,"Missing gold");
                do begin
                    out_ready=rng[2:1]!=0;
                    @(posedge clk);
                    if (!out_valid || in_ready || start_ready || out_last!==(i==63))
                        $fatal(1,"Read handshake");
                    if (out_data!==expected) $fatal(1,"Bad tile %0d channel %0d",tile,i);
                    @(negedge clk);
                end while (!out_ready);
                outputs=outputs+1;
                out_ready=0;
            end
        end
        if (inputs!=550 || outputs!=1024 || !start_ready) $fatal(1,"Incomplete tile stream");
        $display("TILE cycles=%0d inputs=%0d outputs=%0d",cycle,inputs,outputs);
        $display("PASS");
        $finish;
    end
endmodule
