"""Stage the adapter's optional admission and read-scheduling candidates in an isolated sim build."""
from pathlib import Path

from w1_rtl import check


def edit(text,old,new,count=1):
    check(text.count(old)==count,"Review changed source before applying diagnostic edit: "+old)
    return text.replace(old,new)


def scale_queue(src):
    old="""  assign a_rdy_i = !a_req || a_rdy;
  always_ff @(posedge clk) begin : pa_reg
    if (sys_rst) a_req <= 1'b0;
    else if (a_rdy_i) a_req <= mxu_areq;
    if (a_rdy_i && mxu_areq) a_addr <= mxu_aaddr;
  end : pa_reg"""
    new="""  int scale_slots=1;
  logic [2:0] scale_level;
  initial begin
    void'($value$plusargs("scale_slots=%d",scale_slots));
    if(scale_slots!=1 && scale_slots!=4)$fatal(1,"unsupported scale queue capacity");
  end
  rkv_scale_queue scale_queue(.clk,.sys_rst,.limit(3'(scale_slots)),.in_valid(mxu_areq),.in_ready(a_rdy_i),
    .in_addr(mxu_aaddr),.out_valid(a_req),.out_ready(a_rdy),.out_addr(a_addr),.level(scale_level));"""
    return edit(src.read_text(),old,new)


def adapter(src):
    # Physical arrays are sized for the largest build. The guarded queue limits
    # vary logical credit only; physical area comes from separate real routed OOC builds.
    s=edit(src.read_text(),"parameter int QD = 16,","parameter int QD = 64,")
    a="assign b_rdy = (qb_n[0] < QD) && (qb_n[1] < QD) && (bt_n < OD);"
    s=edit(s,a,"""int study_qa=16,study_qb=16,study_apf=32,study_credit=0,study_fork=0,study_reorder=0;
  initial begin
    void'($value$plusargs("qa=%d",study_qa));void'($value$plusargs("qb=%d",study_qb));
    void'($value$plusargs("apf=%d",study_apf));void'($value$plusargs("credit=%d",study_credit));
    void'($value$plusargs("fork=%d",study_fork));void'($value$plusargs("reorder=%d",study_reorder));
    if(study_qa<1 || study_qa>QD || study_qb<1 || study_qb>QD || study_apf<1 || study_apf>APF)
      $fatal(1,"invalid credits or prefetch length");
  end
  logic fork_ready;logic [1:0] fork_take,fork_we;
  logic [1:0][24:0] fork_addr;logic [1:0][511:0] fork_data;logic [1:0][15:0] fork_mask;
  wire [1:0] b_credit={qb_n[1]<study_qb,qb_n[0]<study_qb};
  assign b_rdy=(bt_n<OD) && (study_fork ? fork_ready : &b_credit);
  wire fork_swap=CHASH && b_par;
  rkv_b_fork #(.DEPTH(4)) splitter(.clk,.rst,.valid(study_fork && b_req && bt_n<OD),
    .we(b_we),.swap(fork_swap),.address(b_addr[29:5]),.data(b_wdata),.mask(b_wmask),
    .credit(b_credit),.ready(fork_ready),.take(fork_take),.half_we(fork_we),.half_addr(fork_addr),
    .half_data(fork_data),.half_mask(fork_mask));""")
    s=edit(s,"(qa_n[0] < QD) && (qa_n[1] < QD) && (ao_n < OD)",
           "(ao_n < OD) && (study_credit ? (a_reuse || a_hit || qa_n[a_ch]<study_qa) : (qa_n[0]<study_qa && qa_n[1]<study_qa))")
    s=edit(s,"qb_push[c] = b_take &&","qb_push[c] = study_fork ? fork_take[c] : b_take &&")
    for field,expr in (("we","b_we"),("m","b_addr[29:5]"),("data","b_wdata[512 * (c ^ b_sw) +: 512]"),
                       ("wmask","b_we ? b_wmask[16 * (c ^ b_sw) +: 16] : '0")):
        signal={"we":"we","m":"addr","data":"data","wmask":"mask"}[field]
        s=edit(s,f"qb_e[c].{field} = {expr};",f"qb_e[c].{field} = study_fork ? fork_{signal}[c] : {expr};")
    for old,new,n in (("AD - APF)","AD - study_apf)",1),("RNW'(APF - 1)","RNW'(study_apf - 1)",3),
                      ("(AW_ + 1)'(APF)","(AW_ + 1)'(study_apf)",1)):
        s=edit(s,old,new,n)
    s=edit(s,"assign b_rdy=", "logic [1:0] study_b_served;\n  assign b_rdy=")
    s=edit(s,"e_a ? S_A : e_wr ? S_WR", """(study_reorder && e_a && e_b && !ha[c].we && !hb[c].we &&
                         a_iss[c]!=0 && !e_wr && !e_ww && !study_b_served[c]) ? S_B : e_a ? S_A : e_wr ? S_WR""")
    s=edit(s,"// ------------------------------------------------------------------ merge","""for(genvar ch=0;ch<2;ch++) begin
      always_ff @(posedge clk) if(rst)study_b_served[ch]<=0;
      else if(ctk[ch] && src[ch]==S_A)study_b_served[ch]<=0;
      else if(ctk[ch] && src[ch]==S_B)study_b_served[ch]<=1;
  end
  // ------------------------------------------------------------------ merge""")
    return s


def backing(src):
    s=src.read_text()
    s=edit(s,"function automatic bit rnd_stall();","""int study_stall0=-1,study_stall1=-1,study_extra=0;
  initial begin
    void'($value$plusargs("stall0=%d",study_stall0));void'($value$plusargs("stall1=%d",study_stall1));
    void'($value$plusargs("late1=%d",study_extra));
  end
  function automatic bit rnd_stall(input int channel);""")
    s=edit(s,"($urandom % 100) < stall","($urandom % 100) < (channel ? (study_stall1<0 ? stall : study_stall1) : (study_stall0<0 ? stall : study_stall0))")
    s=edit(s,"rnd_stall()","rnd_stall(c)",4)
    s=edit(s,") + lat + ($urandom % 8);",") + lat + (c ? study_extra : 0) + ($urandom % 8);")
    return s
