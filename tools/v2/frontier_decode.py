"""GQA decode for [time, K/V, batch, 8 heads, 128] Qwen3 BF16 cache."""
import torch
import triton
import triton.language as tl


@triton.jit
def _partial(Q, KV, Out, LSE, length, stride_b, stride_h, B: tl.constexpr,
             PART: tl.constexpr, TILE: tl.constexpr):
    # One Q head and a nonempty subrange. Unnormalized sums never leave the CTA.
    head, part = tl.program_id(0), tl.program_id(1)
    d = tl.arange(0, 128)
    q = tl.load(Q + head // 16 * stride_b + head % 16 * stride_h + d).to(tl.float32)
    acc = tl.full((128,), 0., tl.float32)
    peak = -float("inf")
    denom = 0.
    for j in range(0, PART, TILE):
        t = part * PART + j + tl.arange(0, TILE)
        offset = (t[:, None] * (16 * B) + head // 2) * 128 + d[None, :]
        k = tl.load(KV + offset, mask=t[:, None] < length, other=0.).to(tl.float32)
        v = tl.load(KV + offset + B * 1024, mask=t[:, None] < length, other=0.).to(tl.float32)
        score = tl.sum(k * q[None, :], 1) * (1.44269504089 / 11.313708499)
        score = tl.where(t < length, score, -float("inf"))
        new_peak = tl.maximum(peak, tl.max(score, 0))
        retain = tl.exp2(peak - new_peak)
        p = tl.exp2(score - new_peak)
        denom = denom * retain + tl.sum(p, 0)
        acc = acc * retain + tl.sum(p[:, None] * v, 0)
        peak = new_peak
    row = part * B * 16 + head
    tl.store(Out + row * 128 + d, acc / denom)
    tl.store(LSE + row, peak + tl.log2(denom))


@triton.jit
def _merge(Out, LSE, Y, count, B: tl.constexpr, WIDTH: tl.constexpr):
    head = tl.program_id(0)
    part, d = tl.arange(0, WIDTH), tl.arange(0, 128)
    row = part * B * 16 + head
    x = tl.load(LSE + row, mask=part < count, other=-float("inf"))
    w = tl.exp2(x - tl.max(x, 0))
    y = tl.load(Out + row[:, None] * 128 + d[None, :], mask=part[:, None] < count, other=0.)
    tl.store(Y + head * 128 + d, tl.sum(y * w[:, None], 0) / tl.sum(w, 0))


def split_decode(q, slot):
    b, _, _, d = q.shape
    n = slot.shape[0]
    size = 128 if n <= 2048 else (256 if n <= 8192 else 512)
    parts = triton.cdiv(n, size)
    partial = torch.empty((parts, b * 16, d), device=q.device, dtype=torch.float32)
    lse = torch.empty((parts, b * 16), device=q.device, dtype=torch.float32)
    y = torch.empty(q.shape, device=q.device, dtype=q.dtype)
    _partial[(b * 16, parts)](q, slot, partial, lse, n, q.stride(0), q.stride(1), b, size, 32)
    _merge[(b * 16,)](partial, lse, y, parts, b, triton.next_power_of_2(parts))
    return y
