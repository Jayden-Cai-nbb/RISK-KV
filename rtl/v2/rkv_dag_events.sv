// Four independently released tool messages and sixteen variable-length application sinks.
// Configuration and published data are indexed through the existing physical mailbox.
module rkv_dag_events (
    input logic clk,cold_reset,arm,cfg_open,running,engine_cq,input logic [31:0] epoch,
    input logic inject_valid,input logic [31:0] inject_tasks,
    input logic host_valid,host_write,input logic [4:0] host_word,input logic [31:0] host_wdata,
    output logic [31:0] host_rdata,output logic host_error,can_arm,
    input logic cpu_valid,input logic [3:0] cpu_word,cpu_strb,input logic [31:0] cpu_wdata,
    output logic cpu_ready,cpu_error,output logic [31:0] cpu_rdata,
    output logic workflow_begin,workflow_finish,started,finished,output logic [31:0] finish_code,
    output logic [3:0] available,shown,output logic [15:0] published,output logic [63:0] ticks,start_tick,finish_tick
);
    // Host words 0..4 load tool data. 5 releases manual events, 6/7 selects
    // an epoch and queues task cancellation/retry, 8..14 read published sinks.
    logic [1:0] loading,selected;
    logic [2:0] row_limit;
    logic [3:0] enabled,sealed;
    logic timed;
    logic [31:0] delay_cycles[4],cancel_events,host_epoch;
    logic [7:0] length[4],index_token;
    (* ram_style="block" *) logic [31:0] tool_ram[512];
    (* ram_style="block" *) logic [31:0] sink_ram[8192];
    logic [31:0] tool_read,sink_read;
    logic [3:0] sink_id,view_id;
    logic [9:0] sink_length[16],sink_count,view_index;
    logic [63:0] sink_tick[16],tool_tick[4];
    logic sink_active;
    logic [4:0] task_count;
    wire wr=cpu_strb==15,rd=cpu_strb==0;
    wire cpu_take=cpu_valid && cpu_ready && !cpu_error;
    wire host_store=host_valid && host_write && !host_error;
    wire [15:0] task_bits=16'((17'd1<<task_count)-1'b1);
    wire [31:0] signals={task_bits,task_bits};
    assign can_arm=row_limit>=1 && row_limit<=4 && (sealed&enabled)==enabled;
    assign workflow_begin=cpu_take && wr && cpu_word==0;
    assign workflow_finish=cpu_take && wr && cpu_word==2;
    always_comb begin
        host_rdata=0;host_error=0;
        case(host_word)
            0:begin host_rdata={30'd0,loading};host_error=host_write && (!cfg_open || host_wdata>=4);end
            1:begin host_rdata=delay_cycles[loading];host_error=host_write && (!cfg_open || sealed[loading]);end
            2:begin host_rdata={24'd0,length[loading]};host_error=host_write && (!cfg_open || sealed[loading] ||
                    length[loading]>=128 || host_wdata>=151936);end
            3:begin host_rdata={28'd0,sealed};host_error=host_write && (!cfg_open || sealed[loading] || host_wdata!=32'(length[loading]));end
            4:begin host_rdata={23'd0,timed,enabled,1'b0,row_limit};host_error=host_write && (!cfg_open || (host_wdata & ~32'h1f7)!=0 ||
                    host_wdata[2:0]==0 || host_wdata[2:0]>4);end
            5:begin host_rdata={24'd0,shown,available};host_error=host_write && (!running || !started || finished || timed ||
                    host_epoch!=epoch || host_wdata==0 || (host_wdata & ~{28'd0,(enabled & ~shown)})!=0);end
            6:begin host_rdata=host_epoch;host_error=host_write && host_wdata!=epoch;end
            7:begin host_rdata=cancel_events;host_error=host_write && (!running || !started || finished || host_epoch!=epoch ||
                    host_wdata==0 || (host_wdata & ~signals)!=0 || (|(host_wdata[31:16]&host_wdata[15:0])) ||
                    (|(host_wdata & (cancel_events|{cancel_events[15:0],cancel_events[31:16]}))));end
            8:begin host_rdata={28'd0,view_id};host_error=host_write && host_wdata>=16;end
            9:begin host_rdata={22'd0,view_index};host_error=host_write && host_wdata>=512;end
            10:begin host_rdata={16'd0,published};host_error=host_write;end
            11:begin host_rdata={22'd0,sink_length[view_id]};host_error=host_write || !published[view_id];end
            12:begin host_rdata=sink_read;host_error=host_write || !published[view_id] || view_index>=sink_length[view_id];end
            13,14:begin host_rdata=host_word==13 ? sink_tick[view_id][31:0] : sink_tick[view_id][63:32];host_error=host_write || !published[view_id];end
            15,16:begin host_rdata=host_word==15 ? start_tick[31:0] : start_tick[63:32];host_error=host_write || !started;end
            17,18:begin host_rdata=host_word==17 ? finish_tick[31:0] : finish_tick[63:32];host_error=host_write || !finished;end
            19:begin host_rdata=finish_code;host_error=host_write;end
            20,21:begin host_rdata=host_word==20 ? tool_tick[view_id[1:0]][31:0] : tool_tick[view_id[1:0]][63:32];
                host_error=host_write || view_id>=4 || !shown[view_id[1:0]];end
            default:host_error=1;
        endcase
    end
    always_comb begin
        cpu_ready=1;cpu_rdata=0;cpu_error=!running || !(rd || wr);
        case(cpu_word)
            0:cpu_error|=!wr || started || cpu_wdata==0 || cpu_wdata>16;
            1:begin cpu_rdata={28'd0,available};cpu_error|=!rd;end
            2:cpu_error|=!wr || finished || ((!started || sink_active) && cpu_wdata==32'h600d0002);
            3:begin cpu_rdata={29'd0,row_limit};cpu_error|=!rd;end
            4:cpu_error|=!wr || !started || finished || sink_active || cpu_wdata>=task_count || published[cpu_wdata[3:0]];
            5:cpu_error|=!wr || !sink_active || sink_count>=512 || cpu_wdata>=151936;
            6:cpu_error|=!wr || !sink_active || cpu_wdata!=32'(sink_count);
            7:cpu_error|=!wr || (cpu_wdata & ~32'(available))!=0;
            8:begin cpu_rdata=cancel_events;cpu_error|=!rd;end
            9:cpu_error|=!wr || (cpu_wdata & ~cancel_events)!=0;
            10:begin cpu_ready=cpu_error || !rd || |available || |cancel_events || engine_cq;cpu_error|=!rd;end
            11:cpu_error|=!wr || cpu_wdata>=4 || !shown[cpu_wdata[1:0]];
            12:begin cpu_rdata={24'd0,length[selected]};cpu_error|=!rd || !shown[selected];end
            13:begin cpu_rdata=tool_read;cpu_error|=!rd || !shown[selected] || index_token>=length[selected];end
            14:cpu_error|=!wr || !shown[selected] || cpu_wdata>=length[selected];
            default:cpu_error=1;
        endcase
    end
    logic [3:0] released_now;
    always_comb begin
        released_now=0;
        for(int i=0;i<4;i++)if(running && started && !finished && enabled[i] && !shown[i] && timed &&
             ticks-start_tick>=64'(delay_cycles[i]))released_now[i]=1;
        if(host_store && host_word==5)released_now|=host_wdata[3:0];
    end
    // RAM contents are hidden behind valid lengths and published bits across an ARM.
    wire [1:0] tool_addr_id=(cpu_take && wr && cpu_word==11) ? cpu_wdata[1:0] : selected;
    wire [6:0] tool_addr_index=(cpu_take && wr && cpu_word==14) ? cpu_wdata[6:0] : index_token[6:0];
    wire [3:0] sink_addr_id=(host_store && host_word==8) ? host_wdata[3:0] : view_id;
    wire [8:0] sink_addr_index=(host_store && host_word==9) ? host_wdata[8:0] : view_index[8:0];
    always_ff @(posedge clk)begin
        tool_read<=tool_ram[{tool_addr_id,tool_addr_index}];
        sink_read<=sink_ram[{sink_addr_id,sink_addr_index}];
        if(host_store && host_word==2)tool_ram[{loading,length[loading][6:0]}]<=host_wdata;
        if(cpu_take && wr && cpu_word==5)sink_ram[{sink_id,sink_count[8:0]}]<=cpu_wdata;
    end
    always_ff @(posedge clk)begin
        if(cold_reset)begin
            ticks<=0;row_limit<=0;enabled<=0;timed<=0;sealed<=0;loading<=0;host_epoch<=0;view_id<=0;view_index<=0;
            for(int i=0;i<4;i++)begin length[i]<=0;delay_cycles[i]<=0;end
        end else begin
            ticks<=ticks+1'b1;
            if(host_store)case(host_word)
                0:begin loading<=host_wdata[1:0];length[host_wdata[1:0]]<=0;delay_cycles[host_wdata[1:0]]<=0;sealed[host_wdata[1:0]]<=0;end
                1:delay_cycles[loading]<=host_wdata;
                2:length[loading]<=length[loading]+1'b1;
                3:sealed[loading]<=1;
                4:begin row_limit<=host_wdata[2:0];enabled<=host_wdata[7:4];timed<=host_wdata[8];end
                6:host_epoch<=host_wdata;
                8:view_id<=host_wdata[3:0];
                9:view_index<=host_wdata[9:0];
                default:;
            endcase
        end
        if(cold_reset || arm)begin
            started<=0;finished<=0;shown<=0;available<=0;published<=0;cancel_events<=0;finish_code<=0;
            task_count<=0;sink_active<=0;sink_count<=0;selected<=0;index_token<=0;sink_id<=0;start_tick<=0;finish_tick<=0;
        end else begin
            shown<=shown|released_now;
            available<=(available|released_now)&~(cpu_take && wr && cpu_word==7 ? cpu_wdata[3:0] : 4'd0);
            cancel_events<=(cancel_events & ~(cpu_take && wr && cpu_word==9 ? cpu_wdata : 32'd0)) |
                           (host_store && host_word==7 ? host_wdata : 32'd0) | (inject_valid ? inject_tasks : 32'd0);
            for(int i=0;i<4;i++)if(released_now[i])tool_tick[i]<=ticks;
            if(cpu_take && wr)case(cpu_word)
                0:begin started<=1;start_tick<=ticks;task_count<=cpu_wdata[4:0];end
                2:begin finished<=1;finish_tick<=ticks;finish_code<=cpu_wdata;end
                4:begin sink_id<=cpu_wdata[3:0];sink_count<=0;sink_active<=1;end
                5:sink_count<=sink_count+1'b1;
                6:begin sink_active<=0;sink_length[sink_id]<=sink_count;sink_tick[sink_id]<=ticks;published[sink_id]<=1;end
                11:selected<=cpu_wdata[1:0];
                14:index_token<=cpu_wdata[7:0];
                default:;
            endcase
        end
    end
endmodule
