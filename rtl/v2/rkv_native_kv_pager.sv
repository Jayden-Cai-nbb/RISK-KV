// Two-channel native bridge for the four-slot W1/W2 image. Ordinary reads can
// issue every cycle. Before using the shared page walker, drain older physical
// transactions and finish any split command/data handshake. Only the virtual
// sector completion is visible to the NPU's native retirement counters.
module rkv_native_kv_pager #(
    parameter int P=16,REGISTER_MAP=0,FAST_READS=0,LEASE_CHECK=0,parameter logic [31:0] FIRST_KV=32'h011ac400,LAYER_STRIDE=32'h01356000,
    parameter logic [31:0] POOL_BASE=32'h60000000
)(
    input logic clk,cold_reset,input logic [1:0] mode,input logic cache_enable,input logic [3:0] active_writers,
    input logic cfg_valid,output logic cfg_ready,cfg_error,input logic [1:0] cfg_op,cfg_slot,input logic [31:0] cfg_gen,
    input logic [9:0] cfg_length,cfg_floor,cfg_frame,input logic [6:0] cfg_page,input logic cfg_private,output logic [9:0] cfg_frame_refs,
    output logic idle,fault,
    input logic [1:0] s_cvalid,s_cwe,s_wvalid,input logic [1:0][24:0] s_caddr,
    input logic [1:0][511:0] s_wdata,input logic [1:0][63:0] s_wmask,
    output logic [1:0] s_cready,s_wready,s_rvalid,output logic [1:0][511:0] s_rdata,output logic [1:0][15:0] s_wdone,
    output logic [1:0] m_cvalid,m_cwe,m_wvalid,output logic [1:0][24:0] m_caddr,
    output logic [1:0][511:0] m_wdata,output logic [1:0][63:0] m_wmask,
    input logic [1:0] m_cready,m_wready,m_rvalid,input logic [1:0][511:0] m_rdata,input logic [1:0][15:0] m_wdone
);
    localparam int REC=135168,SLOT_BYTES=8*REC;
    typedef struct packed {logic kv;logic [1:0] slot;logic [7:0] group_id;logic [17:0] offset;} route_t;
    function automatic logic [31:0] linear(input logic [24:0] beat,input bit channel);
        return {beat,(channel ^ (^beat)),6'd0};
    endfunction
    function automatic route_t locate(input logic [31:0] addr);
        route_t r;
        int unsigned delta,layer_idx,within_layer,within_slot;
        r='0;delta=addr-FIRST_KV;layer_idx=delta/LAYER_STRIDE;within_layer=delta%LAYER_STRIDE;
        within_slot=within_layer%SLOT_BYTES;
        if(addr>=FIRST_KV && layer_idx<28 && within_layer<4*SLOT_BYTES)begin
            r.kv=1;r.slot=2'(within_layer/SLOT_BYTES);r.group_id=8'(layer_idx*8+within_slot/REC);
            r.offset=18'(within_slot%REC);
        end
        return r;
    endfunction
    typedef enum logic [1:0] {DIRECT,PAGE_ISSUE,PAGE_ACTIVE} phase_t;
    typedef enum logic [1:0] {CHILD_IDLE,CHILD_SEND,CHILD_WAIT,CHILD_RETURN} child_t;
    phase_t phase;child_t child;
    logic [1:0] cmd_full,data_full,is_write,cmd_sent,data_sent,offered,ordinary_done,logical_done,wanted;
    logic [1:0][24:0] beat_addr;
    logic [1:0][511:0] data_q;logic [1:0][63:0] mask_q;
    route_t routes[2];
    logic [1:0][1:0] probe_slot;logic [1:0][7:0] probe_group;logic [1:0][17:0] probe_offset;
    logic [1:0] probe_zero,probe_one,probed,zero_read,direct_read,zero_return,direct_read_take;
    logic [1:0][31:0] probe_address,forward_address;
    logic [1:0][15:0] direct_reads,direct_writes,previous_done,done_delta;
    logic [31:0] generations[4],page_tag;
    logic owner,turn,selected,child_channel,child_write,child_cmd_sent,child_data_sent,child_error;
    logic [31:0] child_addr;
    logic [511:0] child_wdata,child_rdata;
    logic [63:0] child_strobes;
    logic walker_cfg_ready,walker_error,walker_ready,walker_response,walker_ack;
    logic [1:0] walker_status,walker_slot;
    logic [31:0] walker_gen,walker_tag;
    logic [511:0] walker_data,req_wdata;
    logic req_valid,req_ready,req_write,return_ready;
    logic [31:0] req_addr;
    logic [63:0] req_strobes;
    wire no_physical=(direct_reads=='0 && direct_writes=='0 && m_rvalid==0 && done_delta=='0);
    wire configure_idle=phase==DIRECT && cmd_full==0 && data_full==0 && no_physical && !fault;
    assign idle=configure_idle && !cold_reset;
    assign cfg_ready=idle && walker_cfg_ready;
    assign cfg_error=walker_error;
    for(genvar c=0;c<2;c++)begin
        assign probe_slot[c]=routes[c].slot;assign probe_group[c]=routes[c].group_id;assign probe_offset[c]=routes[c].offset;
        assign done_delta[c]=m_wdone[c]-previous_done[c];
        assign wanted[c]=cmd_full[c] && routes[c].kv && mode!=0 && (is_write[c] ? data_full[c] :
                         (!FAST_READS || (probed[c] && !zero_read[c] && !direct_read[c])));
        assign direct_read_take[c]=direct_read[c] && phase==DIRECT && m_cvalid[c] && m_cready[c];
    end
    assign selected=wanted[turn] ? turn : !turn;
    wire take_page=phase==DIRECT && |wanted && no_physical && cmd_sent==0 && data_sent==0 && offered==0 && !fault;
    assign logical_done=(walker_response && walker_ack && walker_status==0) ? (2'b01<<owner) : 0;
    assign walker_ack=phase==PAGE_ACTIVE && walker_response && walker_slot==routes[owner].slot &&
                      walker_gen==generations[routes[owner].slot] && walker_tag==page_tag && child==CHILD_IDLE;
    rkv_paged_reader #(.P(P),.WRITE_CAPABLE(1),.REGISTER_MAP(REGISTER_MAP),.PROBE_READS(FAST_READS),.LEASE_CHECK(LEASE_CHECK)) walk(.clk,.cold_reset,.cfg_frame_refs,
        .cfg_valid(cfg_valid && configure_idle),.cfg_ready(walker_cfg_ready),.cfg_error(walker_error),.cfg_op,.cfg_slot,.cfg_gen,
        .cfg_floor,.cfg_length,.cfg_page,.cfg_frame,.cfg_private,
        .cmd_valid(phase==PAGE_ISSUE),.cmd_ready(walker_ready),.mapped(mode==2),.cache_enable,.trim_linear(1'b1),
        .cmd_slot(routes[owner].slot),.cmd_gen(generations[routes[owner].slot]),.cmd_tag(page_tag),
        .cmd_group(routes[owner].group_id),.cmd_offset(routes[owner].offset),.cmd_write(is_write[owner]),
        .cmd_wdata(data_q[owner]),.cmd_wstrb(mask_q[owner]),.cancel_valid(1'b0),.cancel_slot('0),.cancel_gen('0),.cancel_tag('0),.cancel_take(),
        .rsp_valid(walker_response),.rsp_slot(walker_slot),.rsp_status(walker_status),.rsp_gen(walker_gen),.rsp_tag(walker_tag),.rsp_data(walker_data),
        .ack_valid(walker_ack),.ack_slot(routes[owner].slot),.ack_gen(generations[routes[owner].slot]),.ack_tag(page_tag),.ack_take(),
        .mem_req_valid(req_valid),.mem_req_ready(req_ready),.mem_req_addr(req_addr),.mem_req_write(req_write),.mem_req_wdata(req_wdata),
        .mem_req_wstrb(req_strobes),.mem_rsp_valid(child==CHILD_RETURN),.mem_rsp_error(child_error),.mem_rsp_data(child_rdata),.mem_rsp_ready(return_ready),
        .probe_slot,.probe_group,.probe_offset,.probe_zero,.probe_one,.probe_address);
    assign req_ready=phase==PAGE_ACTIVE && child==CHILD_IDLE && !fault;
    wire [31:0] physical_addr=(mode==2) ? POOL_BASE+req_addr : linear(beat_addr[owner],owner);

    always_comb begin
        m_cvalid=0;m_wvalid=0;m_cwe=0;m_caddr=beat_addr;m_wdata=data_q;m_wmask=mask_q;
        ordinary_done=0;zero_return=0;s_rvalid=0;s_rdata=m_rdata;
        if(phase==DIRECT)begin
            for(int c=0;c<2;c++)s_rvalid[c]=m_rvalid[c] && direct_reads[c]!=0 && !fault;
            for(int c=0;c<2;c++)begin
                if(FAST_READS && cmd_full[c] && zero_read[c] && !fault && direct_reads[c]==0 && !m_rvalid[c])begin
                    s_rvalid[c]=1;s_rdata[c]='0;ordinary_done[c]=1;zero_return[c]=1;
                end else if(cmd_full[c] && (!routes[c].kv || mode==0 || direct_read[c]) && (!is_write[c] || data_full[c]) &&
                   (!fault || offered[c] || cmd_sent[c] || data_sent[c]) && (wanted==0 || offered[c] || cmd_sent[c] || data_sent[c]))begin
                    if(direct_read[c])m_caddr[c]=forward_address[c][31:7];
                    m_cwe[c]=is_write[c];m_cvalid[c]=!cmd_sent[c];m_wvalid[c]=is_write[c] && !data_sent[c];
                    ordinary_done[c]=(cmd_sent[c] || (m_cvalid[c] && m_cready[c])) &&
                        (!is_write[c] || data_sent[c] || (m_wvalid[c] && m_wready[c]));
                end
            end
        end else begin
            if(child==CHILD_SEND)begin
                m_caddr[child_channel]=child_addr[31:7];m_cwe[child_channel]=child_write;
                m_cvalid[child_channel]=!child_cmd_sent;m_wvalid[child_channel]=child_write && !child_data_sent;
                m_wdata[child_channel]=child_wdata;m_wmask[child_channel]=child_strobes;
            end
            if(logical_done[owner] && !is_write[owner])begin s_rvalid[owner]=1;s_rdata[owner]=walker_data;end
        end
        s_cready=(!cold_reset && !fault && !(cfg_valid && cfg_ready)) ? (~cmd_full | ordinary_done | logical_done) : 0;
        s_wready=(!cold_reset && !fault && !(cfg_valid && cfg_ready)) ? (~data_full | ((ordinary_done|logical_done)&is_write)) : 0;
    end

    always_ff @(posedge clk)begin
        if(cold_reset)begin
            phase<=DIRECT;child<=CHILD_IDLE;cmd_full<=0;data_full<=0;cmd_sent<=0;data_sent<=0;offered<=0;direct_reads<='0;direct_writes<='0;
            previous_done<='0;s_wdone<='0;owner<=0;turn<=0;page_tag<=0;fault<=0;is_write<=0;probed<=0;zero_read<=0;direct_read<=0;
            for(int s=0;s<4;s++)generations[s]<=0;
        end else begin
            previous_done<=m_wdone;
            if(cfg_valid && cfg_ready && !cfg_error && cfg_op==0)generations[cfg_slot]<=cfg_gen;
            for(int c=0;c<2;c++)begin
                if(FAST_READS && cmd_full[c] && routes[c].kv && !is_write[c] && mode!=0 && !probed[c])begin
                    logic [31:0] phys;
                    phys=mode==2 ? POOL_BASE+probe_address[c] : linear(beat_addr[c],1'(c));
                    probed[c]<=1;zero_read[c]<=probe_zero[c];
                    // Direct forwarding retains native return order only on the original channel.
                    direct_read[c]<=probe_one[c] && !phys[31] && phys[5:0]==0 && ((phys[6] ^ (^phys[31:7]))==1'(c));
                    forward_address[c]<=phys;
                end
                if(phase==DIRECT)begin
                    direct_reads[c]<=direct_reads[c]+16'(m_cvalid[c] && m_cready[c] && !m_cwe[c])-16'(m_rvalid[c]);
                    direct_writes[c]<=direct_writes[c]+16'(m_cvalid[c] && m_cready[c] && m_cwe[c])-done_delta[c];
                    s_wdone[c]<=s_wdone[c]+done_delta[c];
                    if((m_rvalid[c] && direct_reads[c]==0) || done_delta[c]>direct_writes[c])fault<=1;
                    if(m_cvalid[c] && m_cready[c])cmd_sent[c]<=1;
                    if(m_wvalid[c] && m_wready[c])data_sent[c]<=1;
                    if((m_cvalid[c] && !m_cready[c]) || (m_wvalid[c] && !m_wready[c]))offered[c]<=1;
                end
                if(ordinary_done[c] || logical_done[c])begin
                    cmd_full[c]<=0;cmd_sent[c]<=0;data_sent[c]<=0;offered[c]<=0;
                    if(is_write[c])data_full[c]<=0;
                end
                if(s_cready[c] && s_cvalid[c])begin
                    route_t dest;
                    dest=locate(linear(s_caddr[c],1'(c)));
                    cmd_full[c]<=1;is_write[c]<=s_cwe[c];beat_addr[c]<=s_caddr[c];routes[c]<=dest;
                    probed[c]<=0;zero_read[c]<=0;direct_read[c]<=0;
                    if(linear(s_caddr[c],1'(c))>=POOL_BASE || mode==3 || (dest.kv && s_cwe[c] && !active_writers[dest.slot]))fault<=1;
                end
                if(s_wvalid[c] && s_wready[c])begin data_full[c]<=1;data_q[c]<=s_wdata[c];mask_q[c]<=s_wmask[c];end
            end
            if(take_page)begin
                if(page_tag==32'hffffffff)fault<=1;
                else begin owner<=selected;turn<=!selected;page_tag<=page_tag+1;phase<=PAGE_ISSUE;end
            end
            if(phase==PAGE_ISSUE && walker_ready)phase<=PAGE_ACTIVE;
            if(phase==PAGE_ACTIVE && walker_response)begin
                if(!walker_ack || walker_status!=0)fault<=1;
                if(walker_ack)begin
                    if(walker_status==0 && is_write[owner])s_wdone[owner]<=s_wdone[owner]+1'b1;
                    phase<=DIRECT;
                end
            end
            case(child)
                CHILD_IDLE:if(req_valid && req_ready)begin
                    child_addr<=physical_addr;child_channel<=physical_addr[6] ^ (^physical_addr[31:7]);child_write<=req_write;
                    child_wdata<=req_wdata;child_strobes<=req_strobes;child_cmd_sent<=0;child_data_sent<=0;child_error<=0;
                    if(physical_addr[5:0]!=0 || physical_addr[31] || (mode==2 && physical_addr<POOL_BASE))begin
                        child_error<=1;child<=CHILD_RETURN;
                    end else child<=CHILD_SEND;
                end
                CHILD_SEND:begin
                    if(m_cvalid[child_channel] && m_cready[child_channel])child_cmd_sent<=1;
                    if(m_wvalid[child_channel] && m_wready[child_channel])child_data_sent<=1;
                    if((child_cmd_sent || m_cready[child_channel]) && (!child_write || child_data_sent || m_wready[child_channel]))
                        child<=CHILD_WAIT;
                end
                CHILD_WAIT:if(child_write ? done_delta[child_channel]!=0 : m_rvalid[child_channel])begin
                    child_rdata<=m_rdata[child_channel];child<=CHILD_RETURN;
                end
                CHILD_RETURN:if(return_ready)child<=CHILD_IDLE;
            endcase
            if(phase!=DIRECT && (m_rvalid!=(child==CHILD_WAIT && !child_write && m_rvalid[child_channel] ? 2'b01<<child_channel : 0) ||
                done_delta[!child_channel]!=0 || (done_delta[child_channel]!=0 &&
                (child!=CHILD_WAIT || !child_write || done_delta[child_channel]!=1))))fault<=1;
        end
    end
endmodule
