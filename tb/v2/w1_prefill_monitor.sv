// Optional passive observer. Regions are byte addresses from the deployed model
// allocator; the native address is de-interleaved by the same physical backing
// model that independently counts retired reads.
module w1_prefill_monitor (
    input logic clk,resetn,accept,cq_valid,
    input logic [31:0] tag,
    input logic npu_run,mxu_more,mxu_pop,chunk_ready,scale_ready,row_credit,
    input logic issue_wait_b,issue_wait_a,bq_full0,bq_full1,tmem_mxu_deny,
    input logic [1:0] native_read,native_stall,
    input logic [25:0] beat0,beat1,
    input logic mxu_b_take,
    input logic [25:0] mxu_b_beat
);
    localparam int RUN=0,DEMAND=1,ADVANCE=2,CHUNK_WAIT=3,SCALE_WAIT=4,DRAIN_WAIT=5,
        ISSUE_B=6,ISSUE_A=7,BQ_FULL=8,BQ_ASYMMETRIC=9,TM_DENY=10,PORT_STALL=11,CHANNEL_STALL=12,
        MATRIX=13,SCALES=14,STATIC=15,OTHER=16,MATRIX_CHUNKS=17,OTHER_CHUNKS=18,N=19;
    longint unsigned counts[N];
    byte unsigned region[];
    bit enabled,owned,cq_q;
    initial begin
        string path;
        int fd,n,kind;
        int unsigned base,size;
        if($value$plusargs("weight_map=%s",path)) begin
            region=new[1<<25];  // 2 GiB / 64 B, default category zero
            fd=$fopen(path,"r");
            if(!fd || $fscanf(fd,"%d",n)!=1 || n<1) $fatal(1,"missing weight regions");
            for(int i=0;i<n;i++) begin
                if($fscanf(fd,"%h %h %d",base,size,kind)!=3 || kind<1 || kind>3 || size==0 ||
                   ((base|size)&63)!=0 || 64'(base)+64'(size)>64'h80000000)
                    $fatal(1,"invalid weight region %0d",i);
                for(int unsigned b=base>>6;b<((base+size)>>6);b++) begin
                    if(region[b]!=0) $fatal(1,"overlapping weight regions");
                    region[b]=8'(kind);
                end
            end
            $fclose(fd);enabled=1;
        end
    end
    always @(posedge clk) if(enabled && resetn) begin
        int k0,k1;
        cq_q<=cq_valid;
        if(accept) begin
            if(owned) $fatal(1,"prefill monitor overlap");
            for(int i=0;i<N;i++) counts[i]=0;
            owned<=1;
        end
        if(owned && npu_run) begin
            counts[RUN]++;
            if(mxu_more) begin
                counts[DEMAND]++;
                if(mxu_pop) counts[ADVANCE]++;
                else if(!chunk_ready) counts[CHUNK_WAIT]++;
                else if(!scale_ready) counts[SCALE_WAIT]++;
                else if(!row_credit) counts[DRAIN_WAIT]++;
                else $fatal(1,"unclassified MXU bubble");
            end else if(mxu_pop) $fatal(1,"MXU advances without demand");
            if(issue_wait_b) begin
                counts[ISSUE_B]++;
                if(bq_full0 || bq_full1) counts[BQ_FULL]++;
                if(bq_full0 ^ bq_full1) counts[BQ_ASYMMETRIC]++;
            end
            if(issue_wait_a) counts[ISSUE_A]++;
            if(tmem_mxu_deny) counts[TM_DENY]++;
            if(mxu_b_take) begin
                if(region[mxu_b_beat]==1) counts[MATRIX_CHUNKS]++;
                else counts[OTHER_CHUNKS]++;
            end
        end
        if(|native_read) begin
            if(!owned) $fatal(1,"unowned native read");
            k0=native_read[0] ? int'(region[beat0]) : -1;
            k1=native_read[1] ? int'(region[beat1]) : -1;
            for(int k=0;k<4;k++)
                counts[k==0 ? OTHER : MATRIX+k-1]+=64'(k0==k)+64'(k1==k);
        end
        if(owned && (|native_stall)) begin
            counts[PORT_STALL]++;
            counts[CHANNEL_STALL]+=64'(native_stall[0])+64'(native_stall[1]);
        end
        if(cq_valid && !cq_q) begin
            if(!owned || (|native_read) || npu_run) $fatal(1,"invalid prefill counter boundary");
            $write("W1_NPU %0d",tag);
            for(int i=0;i<N;i++) $write(" %0d",counts[i]);
            $display("");$fflush();owned<=0;
        end
    end
endmodule
