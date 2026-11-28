"""Full-model W1 rows with native greedy output and a per-slot device feedback word."""
from opentpu import language as ol
from opentpu.llm import qwen3
from npu_generating_pool import MirrorGreedy


@ol.jit
def w1_rows(model, rows, input_tokens, emit, slot, message_index):
    model.compact_queries = len(rows) > ol.mxu_columns()
    if emit:
        last = len(rows) - 1
        sink = MirrorGreedy(model, last, qwen3.head_rows_chunk(1))
        model.lm_sinks = [sink]
        qwen3.qwen3_rows.fn(model, rows, [last], 256, input_tokens)
        token=sink.greedy.token()
        ol.store(model.gen.out[slot:slot + 1],token)
        if message_index is not None:
            ol.store(model.gen.out[message_index:message_index + 1],token)
    else:
        qwen3.qwen3_rows.fn(model, rows, [], 256, input_tokens)
