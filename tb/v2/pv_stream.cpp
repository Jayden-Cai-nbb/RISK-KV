// Closed loop producer, byte-strobed paged memory, ordered returns and ACT consumer.
#include "Vrkv_pv_stream.h"
#include "pv_cases.hpp"
#include <algorithm>
#include <deque>
#include <memory>
#include <string>
#include <sstream>

using DUT = Vrkv_pv_stream;
using Beat = std::array<uint8_t, 64>;
struct Event { unsigned due, line; Beat data; uint64_t mask; };
struct Setting { const char *name; unsigned latency, credits, busy_pct; };
static constexpr Setting experiments[] = {
    {"ideal",1,64,0}, {"local",8,16,10}, {"shallow",8,4,10},
    {"far",32,16,10}, {"deep",32,64,10}, {"contended",8,16,50}
};

static void tick(DUT &d) {
    d.clk=1; d.eval(); d.clk=0; d.eval();
}

static void reset(DUT &d) {
    d.projection=0; d.scale_ready=1;
    d.cold_reset=1; d.cpu_reset=d.cancel=d.mem_error=d.wr_retired=0;
    d.cmd_valid=d.act_valid=d.req_ready=d.rsp_valid=d.result_ready=d.done_ready=0;
    tick(d); d.cold_reset=0; d.eval();
}

static bool skip_zero=false;

static unsigned random_at(unsigned i) {
    i ^= i >> 16; i *= 0x7feb352d; i ^= i >> 15; i *= 0x846ca68b; return i ^ (i>>16);
}

static uint32_t page(int p) {
    return 16 * ((p * 317 + 13) % 521);  // noncontiguous 16-token frames
}

static void run(DUT &d, const Case &c, unsigned tag, int half, int width, bool forward,
                Setting cfg, unsigned seed, int kill, std::ostream &out, int64_t *return_sum=nullptr, const uint8_t *scales=nullptr) {
    const bool project=scales!=nullptr;
    const unsigned meta=project ? 4+c.n/128 : 0;
    if (project) forward=false;
    const unsigned base=16*521;
    d.projection=project;
    const int last=c.n-1, start=half*64;
    std::vector<Beat> mem(base+meta);
    for (auto &x:mem) x.fill(0x9d);
    for(unsigned m=0;m<meta;m++) {
        unsigned offset=m<4?half*256+m*64:512+(m-4)*128+half*64;
        std::memcpy(mem[base+m].data(),scales+offset,64);
    }
    for (int t=0;t<last+int(project);t++) for (int k=0;k<64;k++) {
        const size_t off=c.byte(width,t,k);
        mem[page(t/16)+(off%1024)/64][off%64]=c.v[128*t+start+k];
    }
    std::vector<Beat> original(mem);
    std::vector<bool> read(mem.size());
    std::deque<Event> rq, wq;
    // A rejected, unleased command must not start even if the previous owner retired.
    d.cmd_valid=1; d.cmd_tag=tag; d.length=c.n; d.tail_base=project?base:page(last/16); d.lease_ok=0;
    std::memcpy(d.append.data(),c.v.data()+128*last+start,64);
    d.wr_retired=d.rsp_valid=d.cancel=d.cpu_reset=d.done_ready=0;
    d.eval(); require(!d.cmd_ready && !d.req_valid,"Unleased command accepted");
    d.lease_ok=1; d.eval(); require(d.cmd_ready && !d.fault,"Controller not reusable");
    tick(d); d.cmd_valid=0;
    unsigned reads=0,writes=0,bytes=0,received=0,group=0,beat=0,stall=0,credit=0,starved=0;
    unsigned scale_lines=0;
    unsigned last_retire=0,first_output=0,completion_wait=0;
    bool held=false,held_result=false,kill_sent=false;
    Event offer{};
    std::array<uint32_t,12> result{};
    bool write=false;
    for (unsigned time=1;time<1000000;time++) {
        const auto rnd=random_at(seed ^ (tag*0x91e10da5) ^ time);
        d.act_valid=group<unsigned(c.groups());
        if (d.act_valid) {
            std::memset(d.prob.data(),0x55,64);  // invalid coefficients must be ignored
            for (int h=0;h<2;h++)
                std::memcpy(reinterpret_cast<int8_t*>(d.prob.data())+h*32,c.p.data()+h*c.n+group*32,
                            std::min(32u,c.n-group*32));
            d.offsets=c.shift[group] | (c.shift[group+c.groups()]<<5);
            d.page0=page(group*2); d.page1=page(group*2+1);
        }
        d.wr_retired=!wq.empty() && time>=wq.front().due;
        if (d.wr_retired) {
            auto &w=wq.front();
            for (int i=0;i<64;i++) if ((w.mask>>i)&1) mem[w.line][i]=w.data[i];
            wq.pop_front(); last_retire=time;
        }
        const bool no_credit=rq.size()+wq.size()>=cfg.credits;
        d.req_ready=!no_credit && rnd%100>=cfg.busy_pct;
        d.rsp_valid=!rq.empty() && time>=rq.front().due;
        if (d.rsp_valid) std::memcpy(d.rsp_data.data(),rq.front().data.data(),64);
        d.scale_ready=(rnd%9)!=0;
        d.result_ready=cfg.busy_pct==0 || (rnd>>8)%10!=0;
        d.done_ready=(kill==0) || completion_wait>=3;
        d.cancel=0; d.cpu_reset=(kill==3 && completion_wait>0);
        if ((kill==1 || kill==2) && !kill_sent && !wq.empty()) {
            d.cancel=kill==1; d.cpu_reset=kill==2; kill_sent=true;
        }
        d.eval();
        require(!d.fault && !d.cmd_ready && d.done_tag==tag,"Owner lost or protocol fault");
        if (held) {
            require(d.req_valid && d.req_write==write && d.req_line==offer.line,"Changed offer");
            if (write) require(d.req_strb==offer.mask && !std::memcmp(d.req_data.data(),offer.data.data(),64),
                               "Changed write under backpressure");
        }
        if (held_result)
            require(d.result_valid && !std::memcmp(d.result.data(),result.data(),48),"Changed result");
        held_result=d.result_valid && !d.result_ready;
        if (held_result) std::memcpy(result.data(),d.result.data(),48);
        if (d.scale_valid && d.scale_ready) {
            require(project && scale_lines<4 && !std::memcmp(d.scale_data.data(),scales+half*256+scale_lines*64,64),
                    "Wrong output scale");
            scale_lines++;
        }
        if (d.act_ready && d.act_valid) group++;
        if (d.rsp_ready && !d.rsp_valid) starved++;
        if (d.rsp_valid && d.rsp_ready) {rq.pop_front(); received++;}
        held=d.req_valid && !d.req_ready;
        if (held) {
            stall++; credit+=no_credit; write=d.req_write;
            offer.line=d.req_line; offer.mask=d.req_strb;
            std::memcpy(offer.data.data(),d.req_data.data(),64);
        } else if (d.req_valid) {
            unsigned line=d.req_line;
            require(line<mem.size(),"Out of pool");
            if (d.req_write) {
                require(!project,"Weight memory modified");
                unsigned due=time+cfg.latency+(kill ? 127 : 0);
                Event e{due,line,{},d.req_strb};
                require(e.mask!=0,"Empty write");
                std::memcpy(e.data.data(),d.req_data.data(),64);
                for(int j=0;j<64;j++) if ((e.mask>>j)&1) {
                    bool found=false;
                    for(int ch=0;ch<64;ch++) {
                        size_t off=c.byte(width,last,ch);
                        if(page(last/16)*64+off%1024==line*64+j) {
                            require(e.data[j]==uint8_t(c.v[128*last+start+ch]),"Wrong appended data");
                            found=true; break;
                        }
                    }
                    require(found,"Nonprivate byte written"); bytes++;
                }
                wq.push_back(e); writes++;
            } else {
                for (const auto &w:wq) require(w.line!=line,"Read before physical write retirement");
                require(!read[line],"Duplicate read"); read[line]=true;
                rq.push_back({time+cfg.latency,line,mem[line],0}); reads++;
            }
        }
        if (d.result_valid) {
            require(wq.empty() && rq.empty() && received==reads,"Exposed output before drain");
            if (!first_output) first_output=time;
            if (d.result_ready) {
                auto *buf=reinterpret_cast<uint8_t*>(d.result.data());
                for (int j=0;j<8;j++) {
                    int64_t x=0;
                    std::memcpy(&x,buf+j*6,6);
                    if (x&(1LL<<47)) x-=1LL<<48;
                    unsigned pos=j/4*128+start+beat*4+j%4;
                    if (return_sum) return_sum[pos]=x;
                    else if (x!=c.expected[pos])
                        throw std::runtime_error("Incorrect PV at "+std::to_string(pos)+" got "+
                            std::to_string(x)+" expected "+std::to_string(c.expected[pos]));
                }
                beat++;
            }
        }
        if (d.done_valid) {
            if (kill==4) {
                // Same-cycle error must suppress a transfer even before fault is latched.
                d.done_ready=1;
                d.mem_error=1;
                d.eval();
                require(!d.done_valid,"Successful CQ transfer raced with memory error");
                tick(d);
                d.mem_error=0;
                d.cpu_reset=1;
                tick(d);
                require(d.fault && !d.cmd_ready && !d.done_valid,"Recovery lost quarantine");
                return;
            }
            completion_wait++;
            require(scale_lines==(project?4u:0u) && beat==16 && bytes==(project?0u:64u) && group==unsigned(c.groups()),"Incomplete command");
            require(bool(d.done_cancel)==kill_sent && kill_sent==(kill==1 || kill==2),"Cancel or CPU reset lost");
            if (d.done_ready) {
                for (int ch=0;ch<64;ch++) {
                    size_t off=c.byte(width,last,ch);
                    original[page(last/16)+(off%1024)/64][off%64]=c.v[128*last+start+ch];
                }
                require(original==mem,"Collateral write or incomplete append");
                const int t=width==1?16:64/width;
                unsigned expected_reads=((c.n-forward+t-1)/t)*t;
                if (skip_zero) {
                    expected_reads=0;
                    for (int j=0;j<last+int(project);j++) {
                        bool need=false;
                        for (int q=0;q<2;q++)
                            need |= c.p[c.n*q+j]!=0 && c.shift[c.groups()*q+j/32]<=16;
                        auto off=c.byte(width,j,0);
                        require(read[page(j/16)+(off%1024)/64]==need,"Wrong sparse sector set");
                        expected_reads+=need;
                    }
                }
                require(writes==(project?0u:unsigned(t)) && reads==expected_reads+meta,"Unexpected traffic");
                if (kill) require(last_retire>=128 && first_output>last_retire,"Late retirement lost");
                tick(d);
                out<<cfg.name<<','<<seed<<','<<tag<<','<<int(c.corpus)<<','<<int(c.step)<<','
                   <<int(c.slot)<<','<<int(c.layer)<<','<<int(c.head)<<','<<half<<','<<c.n<<','
                   <<time<<','<<writes<<','<<reads<<','<<stall<<','<<credit<<','<<starved<<','
                   <<last_retire<<','<<first_output<<','<<kill<<'\n';
                return;
            }
        }
        tick(d);
    }
    throw std::runtime_error("Command timeout");
}

// Binary lockstep. Only operands cross into RTL. Neither nominal sums nor
// expected result words are present on the request channel.
static int live(DUT &d, int width, bool forward) {
    reset(d);
    unsigned tag=0, weight_tag=0;
    std::cout.write("PV01",4).flush();
    for (;;) {
        Case c{};
        std::cin.read(reinterpret_cast<char*>(&c.n),2);
        require(std::cin.good(),"Incomplete live input");
        if (c.n==0) break;
        bool project=c.n>=32768;
        c.n &= 32767;
        require((!project && c.n<=256) || (project && c.n<=2048 && c.n%128==0), "Wrong native length");
        auto receive=[&](auto &values, int n) {
            values.resize(n);
            std::cin.read(reinterpret_cast<char*>(values.data()),n);
            require(std::cin.good(),"Truncated PV payload");
        };
        receive(c.p,2*c.n);
        receive(c.shift,2*c.groups());
        receive(c.v,128*c.n);
        std::vector<uint8_t> scales;
        if (project) receive(scales,512+c.n);
        unsigned &id=project?weight_tag:tag;
        std::array<int64_t,256> result{};
        std::ostringstream counters;
        for(int half=0;half<2;half++)
            run(d,c,++id,half,width,forward,experiments[1],7440,0,counters,result.data(),
                project ? scales.data() : nullptr);
        std::cout.write(reinterpret_cast<char*>(result.data()),sizeof(result));
        std::cout<<counters.str()<<std::flush;
    }
    return 0;
}

int main(int argc, char** argv) {
    Verilated::commandArgs(argc,argv);
    require(argc==6,"pv_stream vectors width forward output skip");
    skip_zero=std::stoi(argv[5]);
    if (std::string(argv[1])=="live") {
        auto model=std::make_unique<DUT>();
        return live(*model, std::stoi(argv[2]), std::stoi(argv[3]));
    }
    auto cases=load_cases(argv[1]);
    int width=std::stoi(argv[2]);
    bool forward=std::stoi(argv[3]);
    auto d=std::make_unique<DUT>();
    std::ofstream out(argv[4]);
    out<<"setting,seed,tag,corpus,step,slot,layer,head,half,n,cycles,writes,reads,stalls,credit,starved,last_retire,first_output,kill\n";
    reset(*d);
    unsigned tag=0;
    try {
        for(auto cfg:experiments) for(unsigned seed:{7440u,9119u,12907u}) {
            if (cfg.busy_pct==0 && seed!=7440) continue;
            tag=0;
            for (auto &c:cases) for(int half=0;half<2;half++)
                run(*d,c,++tag,half,width,forward,cfg,seed,0,out);
        }
        for(int kill:{1,2,3}) for(unsigned i:{0u,96u,103u,116u}) {
            run(*d,cases[i],++tag,0,width,forward,experiments[1],7440,kill,out);
            run(*d,cases[i],++tag,0,width,forward,experiments[1],7440,0,out);
        }
        run(*d,cases.front(),++tag,0,width,forward,experiments[1],7440,4,out);
        for (int fault=0;fault<3;fault++) {
            reset(*d);
            d->wr_retired=fault==0; d->rsp_valid=fault==1; d->mem_error=fault==2;
            d->cmd_valid=1; d->lease_ok=1; d->length=1;
            d->eval();
            require(!d->cmd_ready,"Accepted new owner on simultaneous protocol fault");
            tick(*d); d->cpu_reset=1; tick(*d);
            require(d->fault && !d->done_valid && !d->cmd_ready,"Fault escaped quarantine");
        }
        std::cout<<"PASS "<<width<<" "<<cases.size()<<" cases, six bus profiles, reset/cancel and faults\n";
    } catch (const std::exception &e) {
        std::cerr<<"FAIL tag="<<tag<<" "<<e.what()<<'\n';
        return 1;
    }
}
