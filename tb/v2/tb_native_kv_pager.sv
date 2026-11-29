`timescale 1ns/1ps
module tb_native_kv_pager #(parameter int REGISTER_MAP=0,FAST_READS=0,LEASE_CHECK=0);
    bit clk;always #1 clk=~clk;
    logic cold_reset=1,cache_enable=1,cfg_valid=0,cfg_ready,cfg_error,cfg_private=1,idle,fault;
    logic [1:0] mode=2,cfg_op,cfg_slot=0;logic [3:0] active_writers=1;
    logic [31:0] cfg_gen=1;logic [9:0] cfg_floor=0,cfg_length=1,cfg_frame=5;logic [6:0] cfg_page=0;
    logic [1:0] s_cvalid=0,s_cwe=0,s_wvalid=0,s_cready,s_wready,s_rvalid;
    logic [1:0][24:0] s_caddr;logic [1:0][511:0] s_wdata,s_rdata;logic [1:0][63:0] s_wmask;logic [1:0][15:0] s_wdone;
    logic [1:0] m_cvalid,m_cwe,m_wvalid,m_cready=3,m_wready=3,m_rvalid=0;
    logic [1:0][24:0] m_caddr;logic [1:0][511:0] m_wdata,m_rdata;logic [1:0][63:0] m_wmask;logic [1:0][15:0] m_wdone=0;
    logic [9:0] cfg_frame_refs;
    int rejected_maps=0,max_refs=0,held_config_cycles=0;
    rkv_native_kv_pager #(.REGISTER_MAP(REGISTER_MAP),.FAST_READS(FAST_READS),.LEASE_CHECK(LEASE_CHECK)) dut(.*);
    localparam int VIRTUAL=32'h011ac400,PHYSICAL=32'h60000000+5*946176,ORDINARY=32'h00004040;
    localparam logic [511:0] VALUE={16{32'h89abcdef}};
    function automatic bit ch(input int a);return a[6]^(^a[31:7]);endfunction
    function automatic int addr(input int c);return {m_caddr[c],(1'(c)^(^m_caddr[c])),6'd0};endfunction
    task automatic config_map(input int op);
        @(negedge clk);cfg_op=2'(op);cfg_valid=1;@(posedge clk);if(!cfg_ready || cfg_error)$fatal(1,"map refused");
        @(negedge clk);cfg_valid=0;
    endtask
    task automatic map_checked(input int s,p,f,priv,refs,input bit reject);
        @(negedge clk);cfg_slot=2'(s);cfg_page=7'(p);cfg_frame=10'(f);cfg_private=1'(priv);cfg_length=1;
        cfg_op=1;cfg_valid=1;
        @(posedge clk);if(!cfg_ready || cfg_error!=reject || cfg_frame_refs!=refs)
            $fatal(1,"frame lease slot=%d page=%d frame=%d refs=%d rejected=%d",s,p,f,cfg_frame_refs,cfg_error);
        if(cfg_error)rejected_maps++;
        if(cfg_frame_refs>max_refs)max_refs=cfg_frame_refs;
        @(negedge clk);cfg_valid=0;
    endtask
    task automatic command(input int a,input bit wr);
        bit c=ch(a);
        @(negedge clk);s_cvalid[c]=1;s_cwe[c]=wr;s_caddr[c]=25'(a>>7);
        do @(posedge clk);while(!s_cready[c]);
        @(negedge clk);s_cvalid[c]=0;
    endtask
    task automatic data(input int a);
        bit c=ch(a);
        @(negedge clk);s_wvalid[c]=1;s_wdata[c]=VALUE;s_wmask[c]='1;
        do @(posedge clk);while(!s_wready[c]);
        @(negedge clk);s_wvalid[c]=0;
    endtask
    int ordinary=0,physical_w=0,physical_r=0,write_data=0,response_count=0,cycles=0,fast=0,zero=0;
    always @(posedge clk)begin
        cycles++;if(cycles>5000)$fatal(1,"native ownership watchdog");
        for(int c=0;c<2;c++)begin
            if(m_cvalid[c] && m_cready[c])begin
                if(addr(c)==ORDINARY && !m_cwe[c])ordinary++;
                else if(addr(c)==PHYSICAL && m_cwe[c])physical_w++;
                else if(addr(c)==PHYSICAL && !m_cwe[c])physical_r++;
                else if(FAST_READS && addr(c)==32'h60000000+7*946176 && !m_cwe[c])fast++;
                else $fatal(1,"unowned physical command %h",addr(c));
            end
            if(m_wvalid[c] && m_wready[c])begin
                if(c!=ch(PHYSICAL) || m_wmask[c]!='1 || m_wdata[c]!=VALUE)$fatal(1,"wrong mapped payload");
                write_data++;
            end
            if(s_rvalid[c])begin
                if((response_count==0 && (c!=ch(ORDINARY) || s_rdata[c]!=512'd17)) ||
                   (response_count==1 && (c!=ch(VIRTUAL) || s_rdata[c]!=VALUE)) ||
                   (response_count==2 && (!FAST_READS || c!=ch(VIRTUAL) || s_rdata[c]!=101)) ||
                   (response_count==3 && (!FAST_READS || c!=ch(VIRTUAL) || s_rdata[c]!='0)) || response_count>3)$fatal(1,"wrong return owner");
                response_count++;
            end
            if(dut.zero_return[c])zero++;
        end
    end
    initial begin
        repeat(4)@(negedge clk);cold_reset=0;config_map(0);config_map(1);
        if(LEASE_CHECK)begin
            cfg_slot=1;config_map(0);
            map_checked(1,0,5,0,1,1); // another slot owns the frame for writing
            map_checked(0,0,5,0,1,0);
            map_checked(1,0,5,0,1,0);
            map_checked(1,1,5,0,2,0); // a second mapping in the same slot also counts
            map_checked(1,0,5,1,3,1);
            map_checked(1,0,6,1,0,0); // publish an independent COW destination
            map_checked(0,0,5,1,2,1);
            cfg_slot=1;cfg_gen=2;cfg_length=0;config_map(0);
            cfg_gen=1;map_checked(1,0,6,0,0,1); // stale generation after both references retired
            map_checked(0,0,5,1,1,0);
        end
        m_cready=0;command(ORDINARY,0);wait(m_cvalid[ch(ORDINARY)]);
        data(VIRTUAL);command(VIRTUAL,1);
        repeat(4)begin @(negedge clk);
            if(!m_cvalid[ch(ORDINARY)] || addr(ch(ORDINARY))!=ORDINARY)$fatal(1,"ordinary VALID withdrawn during page admission");
        end
        m_cready=3;wait(ordinary==1);@(negedge clk);cfg_valid=1;
        repeat(19)begin @(negedge clk);if(cfg_ready || physical_w || write_data || |s_wdone || fault)$fatal(1,"lost prior ordinary read");end
        cfg_valid=0;m_rdata[ch(ORDINARY)]=17;m_rvalid[ch(ORDINARY)]=1;
        @(posedge clk);@(negedge clk);m_rvalid=0;m_cready=0;
        wait(write_data==1);repeat(11)begin @(negedge clk);
            if(!m_cvalid[ch(PHYSICAL)] || addr(ch(PHYSICAL))!=PHYSICAL || m_wvalid[ch(PHYSICAL)] || physical_w)$fatal(1,"lost split child handshake");
        end
        m_cready=3;wait(physical_w==1);@(negedge clk);cfg_valid=1;
        if(LEASE_CHECK)begin cfg_op=0;cfg_gen=2;cfg_length=0;end
        repeat(127)begin @(negedge clk);if(cfg_ready || idle || |s_wdone || fault || (LEASE_CHECK && cfg_frame_refs!=1))
            $fatal(1,"reused physical page before wdone");
            if(cfg_valid && !cfg_ready)held_config_cycles++;
        end
        cfg_valid=0;cfg_gen=1;cfg_length=1;m_wdone[ch(PHYSICAL)]=1;wait(s_wdone[ch(VIRTUAL)]==1);
        command(VIRTUAL,0);wait(physical_r==1);@(negedge clk);cfg_valid=1;
        repeat(23)begin @(negedge clk);if(cfg_ready || response_count!=1 || fault)$fatal(1,"read still owns page");end
        cfg_valid=0;m_rdata[ch(PHYSICAL)]=VALUE;m_rvalid[ch(PHYSICAL)]=1;
        @(posedge clk);@(negedge clk);m_rvalid=0;wait(response_count==2);wait(idle);
        if(FAST_READS)begin
            cfg_frame=7;config_map(1);command(VIRTUAL,0);wait(fast==1);
            command(VIRTUAL+192,0);
            repeat(17)begin @(negedge clk);if(response_count!=2 || zero || cfg_ready)$fatal(1,"padding overtook an older physical read");end
            m_rdata[ch(VIRTUAL)]=101;m_rvalid[ch(VIRTUAL)]=1;@(posedge clk);@(negedge clk);m_rvalid=0;
            wait(response_count==4);wait(idle);
            if(fast!=1 || zero!=1 || fault)$fatal(1,"wrong direct or padding return");
            $display("NATIVE_FAST_READ_PASS %0d %0d %0d",fast,zero,response_count);
        end
        cfg_gen=2;cfg_length=0;config_map(0);
        if(LEASE_CHECK)begin
            if(cfg_frame_refs!=0)$fatal(1,"old page ownership survived the generation release");
            $display("NATIVE_PAGE_LEASE_PASS %0d %0d %0d %0d",max_refs,rejected_maps,held_config_cycles,cfg_frame_refs);
        end
        command(32'h60000000,0);wait(fault);repeat(5)@(negedge clk);
        if(physical_r!=1 || physical_w!=1 || write_data!=1 || ordinary!=1 || |s_cready || cfg_ready)$fatal(1,"physical bypass or duplicate retirement");
        $display("NATIVE_KV_PAGER_PASS %0d %0d %0d %0d %0d",ordinary,physical_w,physical_r,response_count,127);$finish;
    end
endmodule
