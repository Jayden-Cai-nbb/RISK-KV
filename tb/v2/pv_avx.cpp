// Exact signed P.V on a single AVX2 thread. Charge the append and scale fold.
// Each time slice is the same 16-token virtual page as in the RTL experiment.
#include "pv_cases.hpp"
#include <chrono>
#include <algorithm>
#include <immintrin.h>

using i64 = int64_t;
using Result = std::array<i64, 256>;

static inline __m256i extend(const int8_t* p) {
    return _mm256_cvtepi8_epi16(_mm_loadu_si128(reinterpret_cast<const __m128i*>(p)));
}

static inline int sum8(__m256i x) {
    __m128i v = _mm_add_epi32(_mm256_extracti128_si256(x, 1), _mm256_castsi256_si128(x));
    v = _mm_add_epi32(v, _mm_srli_si128(v, 8));
    return _mm_cvtsi128_si32(_mm_add_epi32(v, _mm_srli_si128(v, 4)));
}

template<int W, bool Skip=false> struct Buffer {
    const Case &c;
    const int n;
    std::vector<int8_t> p, v;
    size_t addr(int row, int ch) const {
        return (ch / 64)*(n*64) + c.byte(W, row, ch%64);
    }
    explicit Buffer(const Case &input) : c(input), n(32*c.groups()), p(n*2), v(n*128) {
        for (int i=0;i<2;i++) std::memcpy(&p[i*n], &c.p[i*c.n], c.n);
        for (int t=0;t<c.n-1;t++) for(int ch=0;ch<128;ch++) v[addr(t,ch)]=c.v[t*128+ch];
    }

    __attribute__((noinline)) void run(Result &res) {
        for (int k=0;k<128;k+=W) std::memcpy(&v[addr(c.n-1,k)], &c.v[128*(c.n-1)+k], W);
        res.fill(0);
        for (int begin=0;begin<n;begin+=32) {
            alignas(32) int partial[2][128];
            if constexpr (W==1) {
                // Dot two 16-position pages per output channel. Share V across the two queries.
                auto a=extend(&p[begin]), b=extend(&p[begin+16]);
                auto u=extend(&p[n+begin]), w=extend(&p[n+begin+16]);
                for (int ch=0;ch<128;ch++) {
                    auto l=extend(&v[addr(begin,ch)]), h=extend(&v[addr(begin+16,ch)]);
                    partial[0][ch]=sum8(_mm256_add_epi32(_mm256_madd_epi16(a,l),_mm256_madd_epi16(b,h)));
                    partial[1][ch]=sum8(_mm256_add_epi32(_mm256_madd_epi16(u,l),_mm256_madd_epi16(w,h)));
                }
            } else {
                // Two 8-bit time samples form an interleaved pair in each 32-bit lane.
                int selected[32], used=0;
                if constexpr (Skip) {
                    for (int i=begin;i<std::min(begin+32,int(c.n));i++)
                        if ((p[i]!=0 && c.shift[begin/32]<=16) ||
                            (p[i+n]!=0 && c.shift[c.groups()+begin/32]<=16)) selected[used++]=i;
                }
                for (int ch=0;ch<128;ch+=8) {
                    __m256i s0=_mm256_setzero_si256(),s1=s0;
                    for (int x=0;x<(Skip?used:std::min(32,int(c.n)-begin));x+=2) {
                        int j=Skip?selected[x]:begin+x;
                        int j2=Skip?(x+1<used?selected[x+1]:j):j+1;
                        const int8_t* ptr=&v[addr(j,ch)];
                        auto lo=_mm_loadl_epi64(reinterpret_cast<const __m128i*>(ptr));
                        auto hi=_mm_loadl_epi64(reinterpret_cast<const __m128i*>(&v[addr(j2,ch)]));
                        auto vv=_mm256_cvtepi8_epi16(_mm_unpacklo_epi8(lo,hi));
                        auto pair=[&](int k) {
                            unsigned l=uint16_t(int16_t(p[k]));
                            unsigned h=(j2==j)?0:uint16_t(int16_t(p[k+j2-j]));
                            return _mm256_set1_epi32(int(l | (h<<16)));
                        };
                        s0=_mm256_add_epi32(s0,_mm256_madd_epi16(pair(j),vv));
                        s1=_mm256_add_epi32(s1,_mm256_madd_epi16(pair(n+j),vv));
                    }
                    _mm256_store_si256(reinterpret_cast<__m256i*>(&partial[0][ch]), s0);
                    _mm256_store_si256(reinterpret_cast<__m256i*>(&partial[1][ch]), s1);
                }
            }
            for (int h=0;h<2;h++) {
                int shift=c.shift[h*c.groups()+begin/32];
                if (shift>16) continue;
                auto sh=_mm_cvtsi32_si128(16-shift);
                for (int k=0;k<128;k+=4) {
                    auto* dst=reinterpret_cast<__m256i*>(&res[128*h+k]);
                    auto group=_mm_load_si128(reinterpret_cast<const __m128i*>(&partial[h][k]));
                    auto term=_mm256_sll_epi64(_mm256_cvtepi32_epi64(group),sh);
                    _mm256_storeu_si256(dst,_mm256_add_epi64(_mm256_loadu_si256(dst), term));
                }
            }
        }
    }
};

template<int W, bool Skip>
static double sample(Buffer<W,Skip> &buf, int rounds) {
    using Clock=std::chrono::steady_clock;
    Result result;
    buf.run(result);
    require(result==buf.c.expected,"AVX2 mismatch");
    auto before=Clock::now();
    for (int r=0;r<rounds;r++) {
        buf.run(result);
        asm volatile("" : : "g"(result.data()) : "memory");
    }
    auto after=Clock::now();
    require(result==buf.c.expected,"AVX2 changed output");
    return std::chrono::duration<double,std::nano>(after-before).count()/rounds;
}

int main(int argc, char **argv) {
    require(argc==3,"pv_avx input output");
    auto cases=load_cases(argv[1]);
    std::ofstream out(argv[2]);
    out<<"case,corpus,n,rounds,sample,native_ns,stripe_ns,row_ns,skip_ns\n";
    unsigned key=0;
    for (auto &c:cases) {
        Buffer<1> a(c); Buffer<8> b(c); Buffer<64> d(c); Buffer<64,true> e(c);
        int rounds=std::max(8,8192/c.n);
        for (int i=0;i<15;i++) {
            double x[4]={};
            for (int j=0;j<4;j++) {
                int f=(i+j)%4;
                x[f]= f==0?sample(a,rounds):f==1?sample(b,rounds):f==2?sample(d,rounds):sample(e,rounds);
            }
            out<<key<<','<<int(c.corpus)<<','<<c.n<<','<<rounds<<','<<i<<','<<x[0]<<','<<x[1]<<','<<x[2]<<','<<x[3]<<'\n';
        }
        key++;
    }
    std::cout<<"PASS "<<cases.size()<<" cases x 15 repeats, 4 arms\n";
}
