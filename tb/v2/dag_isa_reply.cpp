#include <cstdint>
#include <cstdio>
#include <cstdlib>

extern "C" unsigned int dag_isa_word() {
    unsigned int word = 0;
    if (std::scanf("%x", &word) != 1) std::abort();
    return word;
}
