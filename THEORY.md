# Theory — How and Why This Architecture Works

This document explains the concepts behind every technology choice in QazTermBench.

---

## The Problem

You have 300,000 terms. Each needs two LLM calls. A single sequential loop would take:

```
300,000 terms × 2 calls × 3s/call = 1,800,000s = 20 days
```

The goal of this architecture is to reduce that to hours by doing work in parallel at every layer.

---

## vLLM

### What it is

vLLM is an LLM inference server. You load a model once and serve it over an OpenAI-compatible HTTP API. The key word is **serve** — the model stays in GPU memory permanently, accepting thousands of requests without reloading.

### Why not just use the HuggingFace `transformers` library directly?

```python
# Naive approach — works, but terrible for throughput
model = AutoModelForCausalLM.from_pretrained("SmolLM2")
for term in terms:
    output = model.generate(input)  # one at a time, GPU mostly idle
```

The GPU processes tokens in parallel within a single forward pass. If you only send one request at a time, most of that parallelism is wasted. vLLM fixes this.

### Continuous Batching

Traditional batching: collect N requests, run them together, return all results. Problem: fast requests must wait for slow ones in the same batch.

**Continuous batching** (vLLM's approach): requests join and leave the batch dynamically. As soon as one sequence finishes generating, the next waiting request fills that slot — the GPU is never idle between requests.

```
Time →
Req A: [prompt][token1][token2][token3]
Req B:          [prompt][token1]
Req C:                   [prompt][token1][token2][token3][token4]
Req D:                            joins as soon as A finishes
```

This is why sending 10 requests at once to vLLM is faster than sending them one by one — it batches them together automatically.

### KV Cache

During generation, the model computes key-value attention matrices for every token. These are expensive. vLLM caches them in a **paged KV cache** (inspired by OS virtual memory), so tokens already computed don't need recomputation.

### Prefix Caching

If many requests share the same prefix (e.g., a system prompt), vLLM computes the KV cache for that prefix **once** and reuses it for all requests. In QazTermBench Phase 4, every term shares the same ~200-token expert system prompt — vLLM caches it after the first request, and subsequent requests skip recomputing those 200 tokens entirely.

```
Without prefix caching:  [system_prompt_tokens + term_tokens] × N requests
With prefix caching:     [system_prompt_tokens] × 1 + [term_tokens] × N requests
```

For 300,000 terms with a 200-token shared prompt: ~60 million tokens saved.

### vLLM vs Ollama

| | vLLM | Ollama |
|---|---|---|
| Continuous batching | ✅ | ❌ |
| Prefix caching | ✅ | ❌ |
| OpenAI-compatible API | ✅ | ✅ |
| Easy local setup | harder | easier |
| Production throughput | high | low |

Ollama is great for development. vLLM is what you use when throughput matters.

---

## Celery

### What it is

Celery is a distributed task queue. You define functions as **tasks**, put them in a **queue** (Redis), and **workers** pick them up and execute them.

```
Your code         Redis (broker)      Worker process
-----------       --------------      --------------
task.delay()  →   [task_id, args]  →  execute task()
                  [task_id, args]  →  execute task()
                  [task_id, args]  →  execute task()
```

### Why not just use threads or asyncio directly?

```python
# This works for 10 terms
import asyncio
results = await asyncio.gather(*[process(t) for t in terms])

# This breaks for 300,000 terms:
# - Everything runs in one process, one machine
# - If the process crashes, all work is lost
# - No retry logic, no monitoring, no visibility
```

Celery gives you:
- **Persistence**: tasks survive process crashes (they're in Redis until acknowledged)
- **Distribution**: workers can run on multiple machines
- **Retries**: automatic retry with backoff on failure
- **Monitoring**: Flower dashboard shows every task in real time

### `task_acks_late=True`

By default, Celery acknowledges (removes) a task from the queue the moment a worker **receives** it. If the worker crashes mid-execution, the task is lost.

With `task_acks_late=True`, acknowledgment happens only after the task **completes**. A worker crash re-queues the task automatically.

### `worker_prefetch_multiplier=1`

By default, each worker pre-fetches multiple tasks from the queue before starting. This means fast tasks pile up on one worker while others are idle.

Setting it to `1` means each worker takes exactly one task at a time — fair distribution, especially important when tasks have variable duration (LLM calls can vary 1s–30s).

### Concurrency

Celery workers use a **prefork** pool by default — multiple OS processes, not threads. Each process has its own Python interpreter and memory space. On a machine with 10 cores, `--concurrency=10` runs 10 processes simultaneously, each making independent LLM calls.

```
Worker (MainProcess)
├── ForkPoolWorker-1  → process_term(id_1)  → POST /v1/chat/completions
├── ForkPoolWorker-2  → process_term(id_2)  → POST /v1/chat/completions
├── ForkPoolWorker-3  → process_term(id_3)  → POST /v1/chat/completions
...
└── ForkPoolWorker-10 → process_term(id_10) → POST /v1/chat/completions
```

All 10 requests hit vLLM simultaneously — vLLM batches them together.

---

## Redis

Redis serves two roles here:

**Broker** — stores the task queue. Workers `BLPOP` (blocking list pop) to wait for new tasks. When a task is dispatched, it's pushed to the list. This is Redis as a message bus.

**Result backend** — stores task return values and status. Celery uses this to let callers check if a task succeeded or failed.

Why Redis instead of RabbitMQ (the other common Celery broker)?

- Simpler to run (one Docker container)
- Fast enough for most workloads
- Already needed for other things (caching, sessions, etc.)
- RabbitMQ has stronger delivery guarantees but more operational complexity

---

## PostgreSQL: `FOR UPDATE SKIP LOCKED`

This is one of the most important patterns in the codebase.

### The problem it solves

When 10 Celery workers all start simultaneously and receive tasks, there's a small window where two workers might try to process the same term. The message broker (Redis) prevents this in theory, but at-least-once delivery means duplicates are possible under failure conditions.

### How it works

```sql
SELECT term, domain
FROM   terms
WHERE  id = %s AND status = 'pending'
FOR UPDATE SKIP LOCKED
```

`FOR UPDATE` acquires a row-level lock. Only one transaction can hold it at a time.

`SKIP LOCKED` is the key: instead of waiting for the lock (which would cause workers to queue up), a worker that finds the row already locked **skips it immediately** and returns 0 rows.

```
Worker A: SELECT ... FOR UPDATE SKIP LOCKED → gets lock, processes term
Worker B: SELECT ... FOR UPDATE SKIP LOCKED → row locked, 0 rows → returns early
```

No deadlock. No double-processing. No waiting.

This pattern is used in production queue implementations everywhere. PostgreSQL itself recommends it as a way to build job queues.

### Atomic job completion counter

```sql
UPDATE jobs
SET
    completed_terms = completed_terms + 1,
    status = CASE
        WHEN completed_terms + 1 >= total_terms THEN 'done'
        ELSE 'processing'
    END
WHERE id = %s
```

This single `UPDATE` atomically increments the counter and flips the job to `done` when the last term finishes. No separate `SELECT` needed — no race condition where two workers both check, both see `completed = total - 1`, and both try to mark the job done.

---

## asyncio.gather — Parallel LLM Calls

Each term requires two LLM calls: etymology and definition. Sequentially:

```
term → [etymology: 2s] → [definition: 2s] → total: 4s
```

With `asyncio.gather`:

```
term → [etymology: 2s]   → total: 2s
     → [definition: 2s]  ↗
```

```python
eth_resp, def_resp = await asyncio.gather(
    client.post("/v1/chat/completions", json=etymology_payload),
    client.post("/v1/chat/completions", json=definition_payload),
)
```

`asyncio.gather` sends both HTTP requests simultaneously. The async event loop switches between them while waiting for responses — no OS threads needed, no blocking. Both requests arrive at vLLM at the same time and get batched together.

For 300,000 terms: this alone halves the total LLM compute time.

### Why `asyncio.run()` inside a Celery task?

Celery workers use synchronous Python (prefork). The `_call_llm_async` function is `async`. To run it from sync code:

```python
etymology, definition = asyncio.run(_call_llm_async(term, domain))
```

`asyncio.run()` creates a new event loop, runs the coroutine to completion, and returns. It's the standard way to call async code from sync context.

---

## The Job State Machine

```
[created]
    │
    ▼
 queued         ← job created, tasks dispatched to Redis
    │
    ▼ (first task starts)
processing      ← at least one term is being processed
    │
    ▼ (completed_terms == total_terms)
  done          ← all terms finished (success or final failure)
```

Terms follow a parallel state machine:

```
pending → processing → done
                    ↘ failed → (retry) → processing → done
                                       → (final retry exhausted) → failed
```

The critical invariant: **every term must eventually reach `done` or `failed`**, and when `completed_terms == total_terms`, the job reaches `done`. The failure handling code ensures even permanently failed terms increment the counter.

---

## Why Separate Venvs?

vLLM has extremely specific dependency requirements (PyTorch version, CUDA/Metal bindings, etc.). FastAPI and Celery are general-purpose libraries with flexible dependencies. Mixing them risks version conflicts that are nearly impossible to debug.

```
~/.venv-vllm-metal/    ← vLLM + PyTorch + Metal bindings
qaztermBench/.venv/    ← FastAPI + Celery + asyncpg + httpx
```

They communicate over HTTP — completely decoupled. In production, they'd run on different machines entirely.

---

## Scaling to Production

Switch `LLM_BASE_URL` from `localhost:8000` to the GPU server address:

```
# Development
LLM_BASE_URL=http://localhost:8000      # Mac Mini with Apple Silicon

# Production
LLM_BASE_URL=http://vm-tesla03:8000     # A100 server
```

Nothing else changes. The Celery workers, FastAPI, and PostgreSQL don't know or care what machine runs the LLM.

For 300,000 terms on an A100:
- vLLM throughput: ~500–1000 tokens/sec
- avg response: ~0.3s/call → ~0.3s/term (parallel calls)
- 300,000 terms: ~25 hours at 1 worker, ~3 hours at 10 workers

The bottleneck shifts from the LLM to Celery worker count and PostgreSQL write throughput — both easily scaled horizontally.
