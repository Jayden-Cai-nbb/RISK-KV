// Little-endian fixtures from tools/v2/balance_vectors.py.
#pragma once
#include <array>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <vector>
#include <cstring>

inline void require(bool condition, const std::string &reason) {
    if (!condition) throw std::runtime_error(reason);
}

struct Case {
    uint8_t corpus, step, slot, layer, head;
    uint16_t n;
    std::vector<int8_t> p, v;
    std::vector<uint8_t> shift;
    std::array<int64_t, 256> expected;
    int groups() const { return (n + 31) / 32; }
    size_t byte(int width, int t, int channel) const {
        return t/16 * 1024 + channel/width * 16 * width + t%16 * width + channel%width;
    }
};

inline std::vector<Case> load_cases(const char* path) {
    std::ifstream f(path, std::ios::binary);
    auto load = [&](void* ptr, size_t bytes) {
        f.read(static_cast<char*>(ptr), bytes);
        require(f.good(), "Missing or truncated PV vectors");
    };
    uint32_t size;
    load(&size, 4);
    require(size == 128, "Wrong case count");
    std::vector<Case> cases(size);
    for (Case &c: cases) {
        load(&c.corpus, 1); load(&c.step, 1); load(&c.slot, 1);
        load(&c.layer, 1); load(&c.head, 1); load(&c.n, 2);
        require(c.n > 0 && c.n <= 8192 && c.corpus < 4, "Bad PV header");
        c.p.resize(c.n * 2); c.shift.resize(2 * c.groups()); c.v.resize(c.n * 128);
        load(c.p.data(), c.p.size());
        load(c.shift.data(), c.shift.size());
        load(c.v.data(), c.v.size());
        load(c.expected.data(), sizeof(c.expected));
    }
    require(f.peek() == EOF, "Trailing payload");
    return cases;
}
