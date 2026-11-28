`timescale 1ns/1ps
module tb_n0_rtl;
    import rkv_m1_layout_pkg::*;
    bit clk, clk_f;
    logic cold_reset=1, platform_error=0;
    logic cmd_valid=0, cq_ready=0, cmd_slot, cmd_logits_valid;
    logic [31:0] program_base, program_limit, logits_base, gf_base, scratch_end;
    logic [31:0] cmd_tag, cmd_addr, cmd_insns, cmd_logits_addr, cmd_args[8];
    logic cmd_ready, cq_valid, cq_slot, cq_logits_valid, isolated;
    logic [31:0] cq_tag, cq_logits_addr;
    logic [1:0] cq_status, n_cvalid, n_cready, n_cwe, n_wvalid, n_wready, n_rvalid;
    logic [1:0][24:0] n_caddr;
    logic [1:0][511:0] n_wdata, n_rdata;
    logic [1:0][63:0] n_wmask;
    logic [1:0][15:0] n_wdone;
    rkv_n0_backend dut (.service_valid(1'b0),.service_write(1'b0),.service_rsp_ready(1'b0),.flush_req(1'b0),
                        .service_addr('0),.service_data('0),.service_mask('0),.service_ready(),.service_rsp_valid(),
                        .service_rsp_error(),.service_rsp_data(),.flush_ack(),.drained(),.feedback_addr('0),
                        .feedback_word(),.feedback_store(),.*);
    otpu_native_mem #(.WORDS(CFG_DRAM_BYTES/4), .CHASH(1), .PHYS(0)) backing (
        .clk, .rst(cold_reset), .run_rst(dut.npu_reset), .n_cvalid, .n_cready, .n_cwe, .n_caddr,
        .n_wvalid, .n_wready, .n_wdata, .n_wmask, .n_rvalid, .n_rdata, .n_wdone, .dump(1'b0)
    );
    initial forever begin
        #5 clk_f = 0;
        #5 begin clk = ~clk; clk_f = 1; end
    end
    import "DPI-C" function int n0_host_verdict();
    string directory;
    int commands, span_count;
    localparam int MAX_SPANS = 28*8*4; // layer, KV head, K/KS/VT/VS before merging adjacent ranges
    int unsigned span_addr[2][MAX_SPANS], span_bytes[2][MAX_SPANS];
    int unsigned tag, slot, addr, insns, head, output_addr, args[8];
    longint unsigned cycle=0, accepted_at, load_at, launch_at, completed_at;
    longint unsigned reads_before, writes_before, cmd_stalls=0, stalls_before, write_bytes=0, bytes_before;
    int loads=0, launches=0, loads_before, launches_before;

    // An accepted native write owns one entire aligned beat. All authorized spans are beat aligned.
    function automatic bit writable(input int unsigned byte_addr);
        if (byte_addr < gf_base || (byte_addr >= logits_base && byte_addr < scratch_end))
            return 1;
        for (int i=0; i<span_count; i++)
            if (byte_addr >= span_addr[slot][i] && byte_addr < span_addr[slot][i]+span_bytes[slot][i])
                return 1;
        return 0;
    endfunction
    always @(posedge clk) begin
        int unsigned beat;
        cycle <= cycle+1;
        if (!cold_reset) begin
            if (isolated || dut.transport_error || dut.error)
                $fatal(1,"N0 failure tag=%0d cycle=%0d isolated=%b transport=%b compute=%b",
                       tag,cycle,isolated,dut.transport_error,dut.error);
            if (cycle-accepted_at > 100000000) $fatal(1,"N0 command watchdog tag=%0d",tag);
            if (cycle[19:0]==0) begin
                $display("N0_PROGRESS %0d %0d %0d",tag,cycle,dut.icount);
                $fflush();
            end
            cmd_stalls <= cmd_stalls + $countones(n_cvalid & ~n_cready);
            write_bytes <= write_bytes +
                ((n_wvalid[0] && n_wready[0]) ? $countones(n_wmask[0]) : 0) +
                ((n_wvalid[1] && n_wready[1]) ? $countones(n_wmask[1]) : 0);
            for (int ch=0; ch<2; ch++) if (n_cvalid[ch] && n_cready[ch] && n_cwe[ch]) begin
                beat = backing.lbeat(32'(n_caddr[ch]),ch);
                if (!writable(beat << 6))
                    $fatal(1,"N0 protected write tag=%0d slot=%0d address=%h cycle=%0d",tag,slot,beat<<6,cycle);
            end
            if (dut.loader_start) begin load_at <= cycle; loads <= loads+1; end
            if (dut.launch) begin
                launch_at <= cycle; launches <= launches+1;
                if (dut.loader_addr != addr || dut.loader_count != insns)
                    $fatal(1,"N0 loader descriptor mismatch");
                for (int i=0; i<8; i++) if (dut.npu_args[i] !== args[i])
                    $fatal(1,"N0 runtime argument mismatch: R%0d",8+i);
                for (int i=0; i<int'(insns)*8; i++)
                    if (dut.npu.compute.u_seq.u_imem.g_auto.mem[i/32][(i%32)*32 +: 32] !==
                        backing.rdw(int'(addr/4)+i)) $fatal(1,"N0 IMEM mismatch word=%0d",i);
            end
        end
    end
    task automatic write_range(input int fd, input int unsigned byte_addr, input int unsigned bytes);
        for (int unsigned i=0; i<bytes/4; i++)
            $fwrite(fd,"%u",backing.rdw(int'(byte_addr/4+i)));
    endtask
    task automatic snapshot(input string name, input int selected);
        int fd;
        fd=$fopen({directory,"/",name},"wb");
        if (fd==0) $fatal(1,"N0 cannot create snapshot %s",name);
        if (selected==2) write_range(fd,cq_logits_addr,VOCAB*4);
        else for (int i=0; i<span_count; i++) write_range(fd,span_addr[selected][i],span_bytes[selected][i]);
        $fclose(fd);
    endtask

    initial begin
        int fd, span_fd, fields;
        if (!$value$plusargs("dir=%s",directory)) $fatal(1,"N0 requires +dir");
        fd=$fopen({directory,"/commands.txt"},"r");
        span_fd=$fopen({directory,"/kv-spans.txt"},"r");
        if (!fd || !span_fd) $fatal(1,"N0 missing fixture");
        fields=$fscanf(fd,"%d %h %h %h %h %h",commands,program_base,program_limit,logits_base,gf_base,scratch_end);
        if (fields!=6 || commands<=0) $fatal(1,"N0 invalid header");
        if ($fscanf(span_fd,"%d",span_count)!=1 || span_count<1 || span_count>MAX_SPANS)
            $fatal(1,"N0 invalid KV range count");
        for (int s=0; s<2; s++) for (int i=0; i<span_count; i++)
            if ($fscanf(span_fd,"%h %h",span_addr[s][i],span_bytes[s][i])!=2) $fatal(1,"N0 KV range");
        $fclose(span_fd);
        repeat(5) @(negedge clk);
        cold_reset=0;
        for (int step=0; step<commands; step++) begin
            if ($fscanf(fd,"%d %d %h %d %d %h",tag,slot,addr,insns,head,output_addr)!=6)
                $fatal(1,"N0 incomplete command %0d",step);
            for (int i=0; i<8; i++) if ($fscanf(fd,"%h",args[i])!=1) $fatal(1,"N0 missing argument");
            while (!cmd_ready) @(negedge clk);
            loads_before=loads; launches_before=launches; accepted_at=cycle;
            reads_before=backing.n_rd[0]+backing.n_rd[1];
            writes_before=backing.n_wr[0]+backing.n_wr[1];
            bytes_before=write_bytes; stalls_before=cmd_stalls;
            cmd_tag=tag; cmd_slot=1'(slot); cmd_addr=addr; cmd_insns=insns;
            cmd_logits_valid=1'(head); cmd_logits_addr=output_addr; cmd_args=args; cmd_valid=1;
            @(negedge clk);
            cmd_valid=0; cmd_addr='1; cmd_insns=0; cmd_tag='1; cmd_slot=!cmd_slot;
            for (int i=0; i<8; i++) cmd_args[i]='1;
            while (!cq_valid) @(negedge clk);
            completed_at=cycle;
            if (launches-launches_before!=1 || cq_status!=0 || cq_tag!=tag || cq_slot!=1'(slot) ||
                cq_logits_valid!=1'(head) || cq_logits_addr!=output_addr || !dut.fabric_idle)
                $fatal(1,"N0 completion mismatch tag=%0d status=%0d",tag,cq_status);
            for (int ch=0; ch<2; ch++) begin
                if (dut.memory.read_accepted[ch]!=dut.memory.read_retired[ch] ||
                    dut.memory.read_retired[ch]!=backing.n_rd[ch] ||
                    dut.memory.write_accepted[ch]!=backing.n_wr[ch] ||
                    dut.memory.data_accepted[ch]!=backing.n_wr[ch] ||
                    dut.memory.write_retired[ch]!=backing.n_wr[ch])
                    $fatal(1,"N0 early completion on channel %0d",ch);
            end
            snapshot($sformatf("kv-%0d-0.bin",step),0);
            snapshot($sformatf("kv-%0d-1.bin",step),1);
            if (head) snapshot($sformatf("logits-%0d.bin",step),2);
            $display("N0_CHECK %0d %0d %0d %0d %0d %0d %0d %0d %0d %0d",step,accepted_at,
                     loads==loads_before ? 0 : load_at,launch_at,
                     completed_at,loads-loads_before,backing.n_rd[0]+backing.n_rd[1]-reads_before,
                     backing.n_wr[0]+backing.n_wr[1]-writes_before,write_bytes-bytes_before,cmd_stalls-stalls_before);
            $fflush();
            if (n0_host_verdict()!=1) $fatal(1,"N0 numerical check failed tag=%0d",tag);
            repeat(3) @(negedge clk);
            cq_ready=1;
            @(negedge clk); cq_ready=0;
        end
        $fclose(fd);
        $display("N0_RTL_PASS commands=%0d cycles=%0d",commands,cycle);
        $finish;
    end
endmodule
