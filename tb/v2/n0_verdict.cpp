#include <cstdio>

// The Python checker reads the just-closed snapshots before permitting the next dispatch.
extern "C" int n0_host_verdict() {
    return std::getchar() == '+';
}
