#include "manager.h"
static manager state;
static event input;
#ifndef HW_BENCH
static uint32_t observed[OBS_WORDS];
#endif
static volatile uint32_t *const in=(volatile uint32_t*)0x10000000u;
static volatile uint32_t *const out=(volatile uint32_t*)0x20000000u;
int main(void){
    uint32_t count=in[0];
    for(uint32_t n=0;n<count;n++){
        for(uint32_t j=0;j<EVENT_WORDS;j++)((uint32_t*)&input)[j]=in[1+j];
        out[0]=n; /* interval starts after event snapshot has been copied */
        __asm__ volatile("fence iorw,iorw":::"memory");
        manager_event(&state,&input);
        __asm__ volatile("fence iorw,iorw":::"memory");
        out[1]=n; /* event handler + fences, no result serialization */
#ifndef HW_BENCH
        manager_observe(&state,observed);
        for(uint32_t j=0;j<OBS_WORDS;j++)out[64+j]=observed[j];
#endif
        out[2]=n; /* complete loop cost includes snapshot and output serialization */
    }
    out[3]=0x600dc001u;for(;;){}
}
