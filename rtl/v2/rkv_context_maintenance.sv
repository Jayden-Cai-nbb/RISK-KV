// Restore a committed prefix from the other physical slot, or scrub a whole private slot.
// W1 uses the pinned Qwen3 layer/head layout with two 256-position VT tiles per head.
module rkv_context_maintenance #(
    parameter int unsigned LAYERS=28, HEADS=8, CAP=512, DIM=128, TILE=256
) (
    input logic clk,cold_reset,fabric_error,
    input logic [31:0] first_kv,layer_stride,
    // Platform selection: automatic 2-D, firmware flat, or firmware 2-D.
    input logic [1:0] restore_mode,
    input logic segment_valid,
    input logic [31:0] segment_offset,segment_shape,
    output logic segment_ready,
    input logic start_valid,start_slot,start_scrub,cancel_pending,
    input logic [31:0] start_length,
    output logic start_ready,done_valid,failed,isolated,
    input logic done_ready,
    output logic flush_req,
    input logic flush_ack,
    output logic req_valid,req_write,rsp_ready,
    input logic req_ready,rsp_valid,rsp_error,
    output logic [31:0] req_addr,
    output logic [1023:0] req_data,
    output logic [127:0] req_mask,
    input logic [1023:0] rsp_data
);
    localparam int HEAD_BYTES=CAP*(2*DIM+8), SLOT_BYTES=HEADS*HEAD_BYTES;
    typedef enum logic [2:0] {IDLE,COPY_ISSUE,COPY_WAIT,ZERO_ISSUE,ZERO_WAIT,FENCE,DONE} state_t;
    typedef enum logic [2:0] {K,KS,VT0,VT1,VS} field_t;
    state_t state;
    field_t field;
    logic slot;
    logic [1:0] mode;
    logic [31:0] origin,lane;
    logic [31:0] length,layer,head,layer_addr,head_offset,zero_offset;
    wire [31:0] dest=layer_addr+(slot ? SLOT_BYTES : 0);
    wire [31:0] source=layer_addr+(slot ? 0 : SLOT_BYTES);
    logic [31:0] off,bytes;
    logic vertical;
    always_comb begin
        vertical=0; off=0; bytes=0;
        case(field)
            K:   bytes=length*DIM;
            KS:  begin off=CAP*DIM; bytes=length*4; end
            VT0: begin off=CAP*(DIM+4); vertical=length<TILE; bytes=vertical ? length : DIM*TILE; end
            VT1: begin off=CAP*(DIM+4)+DIM*TILE; vertical=length<CAP; bytes=vertical ? length-TILE : DIM*TILE; end
            VS:  begin off=CAP*(2*DIM+4); bytes=length*4; end
            default: ;
        endcase
    end
    logic copy_ready,copy_done,copy_isolated,cv,cw,cr;
    logic [1:0] copy_status;
    logic [31:0] ca;
    logic [1023:0] cd;
    logic [127:0] cm;
    wire copying=state==COPY_ISSUE || state==COPY_WAIT;
    wire software=mode!=0;
    wire flat_rows=mode==1 && vertical;
    wire [31:0] relative_offset=layer_addr-origin+head_offset+off+(flat_rows ? lane*TILE : 0);
    wire expected_2d=vertical && !flat_rows;
    wire match_segment=segment_offset==relative_offset && segment_shape=={expected_2d,bytes[30:0]};
    assign segment_ready=software && state==COPY_ISSUE && copy_ready && !cancel_pending;
    wire [31:0] src_origin=origin+(slot ? 0 : SLOT_BYTES);
    wire [31:0] dst_origin=origin+(slot ? SLOT_BYTES : 0);
    wire issue_copy=state==COPY_ISSUE && (!software || (segment_valid && match_segment && !cancel_pending));
    rkv_kv_copy #(.HEAD_DIM(DIM),.TILE_BYTES(TILE)) copy (
        .clk,.cold_reset,.fabric_error,.src_base(source),.src_limit(source+SLOT_BYTES),
        .dst_base(dest),.dst_limit(dest+SLOT_BYTES),.cmd_valid(issue_copy),.cmd_ready(copy_ready),
        .cmd_vertical(software ? segment_shape[31] : vertical),.cmd_tag(32'd0),
        .cmd_src(software ? src_origin+segment_offset : source+head_offset+off),
        .cmd_dst(software ? dst_origin+segment_offset : dest+head_offset+off),
        .cmd_bytes(software ? {1'b0,segment_shape[30:0]} : bytes),
        .cq_valid(copy_done),.cq_ready(state==COPY_WAIT),.cq_tag(),.cq_status(copy_status),
        .isolated(copy_isolated),.clean_req_valid(cv),.clean_req_write(cw),.clean_req_ready(req_ready && copying),
        .clean_req_addr(ca),.clean_req_data(cd),.clean_req_mask(cm),.clean_rsp_ready(cr),
        .clean_rsp_valid(rsp_valid && copying),.clean_rsp_error(rsp_error),.clean_rsp_data(rsp_data));
    assign start_ready=state==IDLE && !isolated && !fabric_error;
    assign done_valid=state==DONE;
    assign flush_req=state==FENCE;
    assign req_valid=copying ? cv : state==ZERO_ISSUE;
    assign req_write=copying ? cw : 1'b1;
    assign req_addr=copying ? ca : dest+zero_offset;
    assign req_data=copying ? cd : '0;
    assign req_mask=copying ? cm : '1;
    assign rsp_ready=copying ? cr : state==ZERO_WAIT;
    always_ff @(posedge clk) begin
        if(cold_reset) begin
            state<=IDLE; field<=K; slot<=0; length<=0; layer<=0; head<=0; layer_addr<=0;
            head_offset<=0; zero_offset<=0; failed<=0; isolated<=0;mode<=0;origin<=0;lane<=0;
        end else begin
            if(fabric_error || copy_isolated) isolated<=1;
            case(state)
                IDLE: if(start_valid && start_ready) begin
                    slot<=start_slot; length<=start_length; layer_addr<=first_kv; layer<=0; head<=0;
                    head_offset<=0; zero_offset<=0; field<=K; lane<=0; origin<=first_kv; mode<=restore_mode;
                    failed<=!start_scrub && restore_mode==3;
                    state<=start_scrub ? ZERO_ISSUE : (restore_mode==3 ? FENCE : COPY_ISSUE);
                end
                COPY_ISSUE: begin
                    if(software && cancel_pending) state<=FENCE;
                    else if(software && segment_valid && segment_ready && !match_segment) begin
                        // A bad offset/shape cannot touch memory or publish a short restore.
                        failed<=1; state<=FENCE;
                    end else if(issue_copy && copy_ready) state<=COPY_WAIT;
                end
                COPY_WAIT: if(copy_done) begin
                    if(copy_status!=0) begin failed<=1; state<=FENCE; end
                    else if(cancel_pending) state<=FENCE;
                    else if(flat_rows && lane+1<DIM) begin lane<=lane+1;state<=COPY_ISSUE;end
                    else begin
                        lane<=0;state<=COPY_ISSUE;
                        case(field)
                            K: field<=KS;
                            KS: field<=VT0;
                            VT0: field<=length>TILE ? VT1 : VS;
                            VT1: field<=VS;
                            VS: begin
                                field<=K;
                                if(head+1==HEADS) begin
                                    head<=0;head_offset<=0;layer<=layer+1;layer_addr<=layer_addr+layer_stride;
                                    if(layer+1==LAYERS) state<=FENCE;
                                end else begin head<=head+1;head_offset<=head_offset+HEAD_BYTES; end
                            end
                            default: begin failed<=1;state<=FENCE;end
                        endcase
                    end
                end
                ZERO_ISSUE: if(req_ready) state<=ZERO_WAIT;
                ZERO_WAIT: if(rsp_valid) begin
                    if(rsp_error) begin failed<=1;isolated<=1;state<=DONE;end
                    else if(zero_offset+128==SLOT_BYTES) begin
                        zero_offset<=0;layer_addr<=layer_addr+layer_stride;layer<=layer+1;
                        state<=layer+1==LAYERS ? FENCE : ZERO_ISSUE;
                    end else begin zero_offset<=zero_offset+128;state<=ZERO_ISSUE;end
                end
                FENCE: if(flush_ack && !isolated && !fabric_error) state<=DONE;
                DONE: if(done_ready) state<=IDLE;
                default: isolated<=1;
            endcase
        end
    end
endmodule
