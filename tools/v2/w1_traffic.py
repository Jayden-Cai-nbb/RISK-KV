"""Independent byte-layout and service-transaction oracle for a committed W1 prefix."""
from functools import lru_cache

MASK64 = (1 << 64) - 1
MASK128 = (1 << 128) - 1
BASIS = 0xcbf29ce484222325
PRIME = 0x100000001b3


def service_digest(prior, address, write, mask):
    for value in (address, int(write), mask & MASK64, mask >> 64):
        prior = ((prior ^ value) * PRIME) & MASK64
    return prior


@lru_cache(maxsize=256)
def prefix_traffic(source_ranges, destination_ranges, heads, dim, capacity, length, path):
    """Use the fixture's independent per-layer allocations, in native K/KS/VT/VS order."""
    if not 0 < length <= capacity or capacity % 256 or path not in ("flat", "strided", "auto"):
        raise ValueError("Invalid native prefix or restore path")
    head_bytes = capacity * (2 * dim + 8)
    result = dict(copy_descriptors=0, vertical_descriptors=0, source_reads=0, destination_rmw_reads=0,
                  copy_writes=0, native_read_beats=0, native_write_beats=0, strobed_write_bytes=0,
                  traffic_digest=BASIS)

    def descriptor(offset, size, rows=1):
        result["copy_descriptors"] += rows if path == "flat" else 1
        result["vertical_descriptors"] += int(rows > 1 and path != "flat")
        for row in range(rows):
            for chunk in range(0, size, 128):
                j = offset + 256*row + chunk
                n = min(128, size-chunk)
                strobes = (n+3)//4*4
                h = service_digest(result["traffic_digest"], source+j, False, MASK128)
                result["source_reads"] += 1
                if n % 4:
                    h = service_digest(h, destination+j, False, MASK128)
                    result["destination_rmw_reads"] += 1
                result["traffic_digest"] = service_digest(h, destination+j, True, (1 << strobes)-1)
                result["copy_writes"] += 1
                result["strobed_write_bytes"] += strobes
                result["native_write_beats"] += (strobes+63)//64

    for (source, src_bytes), (destination, dst_bytes) in zip(source_ranges, destination_ranges, strict=True):
        if src_bytes != dst_bytes or src_bytes != head_bytes*heads or (source | destination) % 128:
            raise ValueError("Unaligned or inconsistent native slot layout")
        for head in range(heads):
            base = head*head_bytes
            descriptor(base, length*dim)
            descriptor(base+capacity*dim, length*4)
            for first in range(0, length, 256):
                count = min(256, length-first)
                vt = base+capacity*(dim+4)+dim*first
                if count == 256:
                    descriptor(vt, 256*dim)
                else:
                    descriptor(vt, count, dim)
            descriptor(base+capacity*(2*dim+4), length*4)
    result["native_read_beats"] = 2*(result["source_reads"]+result["destination_rmw_reads"])
    return result


def expected_traffic(layout, slot, length, path):
    ranges = [tuple(map(tuple, ranges)) for ranges in layout["slots"]]
    return prefix_traffic(ranges[1-slot], ranges[slot], layout["kv_heads"], layout["head_dim"],
                          layout["capacity"], length, path)
