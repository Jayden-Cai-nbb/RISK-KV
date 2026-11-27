/* Isolated RV32I transport experiment. All fields are uncached 32-bit MMIO.
 * The destination has the same native head layout as the source. */
#include <stdint.h>

enum { OFFSET, SUBMIT, CONSUME, MODE, MATCHED, SAVED, HEAD_COUNT, FINISH };
static volatile uint32_t *const port = (volatile uint32_t *)0x41000000u;
enum { TILE = 256, DIM = 128, HEAD_BYTES = TILE * (2 * DIM + 8) };

static void fail(void) {
    port[FINISH] = UINT32_MAX;
    for (;;) { }
}

static inline uint32_t emit(uint32_t prior, uint32_t offset, uint32_t length_and_flag) {
    /* Prepare the following offset while the previous operation still owns its work.
     * A read blocks until that operation's completion; status zero and tag must both match. */
    port[OFFSET] = offset;
    if (prior && port[CONSUME] != (prior << 2))
        fail();
    port[SUBMIT] = length_and_flag;
    return prior + 1;
}

int main(void) {
    uint32_t mode = port[MODE];
    uint32_t match = port[MATCHED], saved = port[SAVED], heads = port[HEAD_COUNT];
    if (mode > 2 || match == 0 || match > saved || saved > TILE || heads == 0 || heads > 28*8)
        fail();
    uint32_t valid = mode == 0 ? saved : match;
    uint32_t tag = 0, base = 0;
    for (uint32_t h = 0; h < heads; ++h, base += HEAD_BYTES) {
        tag = emit(tag, base, valid*DIM);
        tag = emit(tag, base+TILE*DIM, valid*4);
        uint32_t vt = base + TILE*(DIM+4);
        if (mode == 0 || (mode == 1 && valid == TILE)) {
            tag = emit(tag, vt, TILE*DIM);
        } else if (mode == 1) {
            for (uint32_t lane = 0; lane < DIM; ++lane)
                tag = emit(tag, vt + lane*TILE, valid);
        } else {
            tag = emit(tag, vt, UINT32_C(0x80000000) | valid);
        }
        tag = emit(tag, base+TILE*(2*DIM+4), valid*4);
    }
    if (port[CONSUME] != (tag << 2))
        fail();
    port[FINISH] = tag;
    return 0;
}
