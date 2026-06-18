# QazTermBench

A Kazakh term batch analysis benchmarker. Submit a batch of terms via REST API, process them in parallel with Celery workers, call an LLM for etymology and definition, and monitor throughput live.

Built as a study project to learn the production infrastructure behind high-throughput LLM pipelines — directly reusable as QazTermUP batch processing infrastructure.

---

## Architecture

```
bench.py / any HTTP client
        │
        ▼
┌───────────────┐     ┌───────────────┐
│  FastAPI :8080│────▶│  PostgreSQL   │
│  POST /batch  │     │  jobs + terms │
│  GET  /job/id │     └───────────────┘
│  GET  /metrics│
└───────┬───────┘
        │ task.delay()
        ▼
┌───────────────┐     ┌───────────────┐
│     Redis     │────▶│ Celery Worker │
│  task broker  │     │  (10 procs)   │
└───────────────┘     └───────┬───────┘
                              │ asyncio.gather()
                              │ (2 parallel calls/term)
                              ▼
                      ┌───────────────┐
                      │  vLLM :8000   │
                      │  SmolLM2-1.7B │
                      └───────────────┘
```

**Request flow:**
1. `POST /terms/batch` → creates a job + terms in PostgreSQL, dispatches one Celery task per term
2. Celery worker picks up each task → locks the term row (`FOR UPDATE SKIP LOCKED`)
3. Fires **two parallel LLM calls** via `asyncio.gather` (etymology + definition simultaneously)
4. Writes results back to PostgreSQL, atomically increments job counter
5. `GET /job/{job_id}` → polls completion percentage

---

## Prerequisites

- Python 3.12+
- [uv](https://docs.astral.sh/uv/) package manager
- Docker (for Redis + PostgreSQL)
- [vllm-metal](https://github.com/Blaizzy/vllm-metal) installed in a separate venv at `~/.venv-vllm-metal`

---

## Installation

```bash
cd qaztermBench

# Create venv and install dependencies
uv venv
uv pip install -r requirements.txt

# Copy config
cp .env.example .env

# Start infrastructure
docker compose up -d

# Create database schema
uv run python scripts/init_db.py
```

---

## Running

Open **4 separate terminals**, all from the `qaztermBench/` directory.

**Terminal 1 — Infrastructure** (run once, stays in background):
```bash
docker compose up -d
```

**Terminal 2 — FastAPI server:**
```bash
uv run uvicorn app.main:app --port 8080
```

**Terminal 3 — Celery worker:**
```bash
uv run celery -A app.tasks worker --loglevel=info
```
> Restart this terminal any time you edit `app/tasks.py` — workers don't hot-reload.

**Terminal 4 — vLLM inference server:**
```bash
source ~/.venv-vllm-metal/bin/activate
vllm serve HuggingFaceTB/SmolLM2-1.7B-Instruct
```
Wait for `Application startup complete.` before running benchmarks.

**Run a batch:**
```bash
uv run python scripts/bench.py --count 20
```

---

## Configuration

`.env` file (copy from `.env.example`):

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | `postgresql://qaztermBench:secret@localhost:5432/qaztermBench` | PostgreSQL connection |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis broker |
| `LLM_BASE_URL` | `http://localhost:8000` | vLLM or Ollama server |
| `LLM_MODEL` | `HuggingFaceTB/SmolLM2-1.7B-Instruct` | Model name (must match what `vllm serve` loaded) |

> **Check the model name:** `curl http://localhost:8000/v1/models` — the `id` field must match `LLM_MODEL` exactly.

---

## API

### `POST /terms/batch`
Submit a list of terms for processing.

```bash
curl -X POST http://localhost:8080/terms/batch \
  -H "Content-Type: application/json" \
  -d '{
    "terms": [
      {"term": "photosynthesis", "domain": "biology"},
      {"term": "catalyst",       "domain": "chemistry"}
    ]
  }'
```
```json
{"job_id": "7de6b0b0-..."}
```

### `GET /job/{job_id}`
Poll job progress.

```bash
curl http://localhost:8080/job/7de6b0b0-...
```
```json
{"job_id": "7de6b0b0-...", "status": "processing", "total": 2, "completed": 1, "pct": 50.0}
```

Job statuses: `queued → processing → done`

### `GET /metrics`
Aggregate stats across all jobs.

```bash
curl http://localhost:8080/metrics
```
```json
{"jobs_run": 3, "terms_processed": 49, "avg_sec_per_term": 2.341}
```

---

## Phases

The project is structured in 4 progressive phases. Each phase teaches a specific concept.

### Phase 1 — Skeleton (default)
Each term sleeps 0.5s instead of calling the LLM. Verifies the full pipeline works without any LLM complexity.

**Active in** `app/tasks.py`:
```python
# Phase 1 active
time.sleep(0.5)
etymology, definition = None, None
```

Expected output: `avg_sec_per_term ≈ 0.5s`

---

### Phase 2 — Real LLM calls
Each term fires two parallel LLM calls via `asyncio.gather`.

**To activate**, edit `app/tasks.py` and swap the blocks:
```python
# Comment out Phase 1:
# time.sleep(0.5)
# etymology, definition = None, None

# Uncomment Phase 2:
if random.random() < 0.05:
    raise ValueError("Simulated LLM timeout")  # tests retry logic

etymology, definition = asyncio.run(_call_llm_async(term, domain))
```

Restart the Celery worker after editing. Expected output: `avg_sec_per_term ≈ 2–5s` depending on model.

The 5% random failure demonstrates Celery's retry mechanism (`max_retries=3`, `default_retry_delay=10s`). Jobs complete even when some terms fail on final retry.

---

### Phase 3 — Batch tuning
Vary worker concurrency and measure throughput. Fill in the table:

```bash
# 1 worker process
uv run celery -A app.tasks worker --loglevel=info --concurrency=1

# 4 worker processes
uv run celery -A app.tasks worker --loglevel=info --concurrency=4

# Run benchmark each time
uv run python scripts/bench.py --count 100
```

| concurrency | terms/min | avg_sec/term | notes |
|---|---|---|---|
| 1 | ? | ? | baseline |
| 4 | ? | ? | |
| 8 | ? | ? | default |
| 16 | ? | ? | OOM? |

---

### Phase 4 — Prefix caching
Add a shared system prompt (~200 tokens) to every LLM call and compare vLLM vs Ollama throughput. vLLM caches the KV state of the shared prefix — subsequent requests skip recomputing it.

The system prompt constant is already defined in `app/tasks.py` (`KAZAKH_EXPERT_SYSTEM_PROMPT`). Wire it in manually and benchmark:

```bash
# vLLM — prefix caching ON by default
vllm serve HuggingFaceTB/SmolLM2-1.7B-Instruct

# Ollama — no prefix caching
# LLM_BASE_URL=http://localhost:11434
```

Expected: ~30–40% faster on vLLM after the first batch (cache warm-up).

---

## Monitoring

**Celery Flower dashboard** — live task monitor:
```bash
uv run celery -A app.tasks flower --port=5555
# → http://localhost:5555
```

**PostgreSQL — inspect data directly:**
```bash
docker exec -it qaztermBench-postgres-1 psql -U qaztermBench qaztermBench
```

```sql
-- Job progress
SELECT id, status, completed_terms, total_terms FROM jobs ORDER BY created_at DESC LIMIT 5;

-- Term results
SELECT term, domain, etymology, definition FROM terms WHERE status = 'done' LIMIT 10;

-- Status breakdown
SELECT status, COUNT(*) FROM terms GROUP BY status;

-- Reset stuck terms (if worker crashed mid-processing)
UPDATE terms SET status = 'pending', started_at = NULL WHERE status = 'processing';
```

---

## Project Structure

```
qaztermBench/
├── app/
│   ├── main.py         # FastAPI — POST /terms/batch, GET /job/{id}, GET /metrics
│   ├── tasks.py        # Celery task — Phase 1/2 toggle, LLM calls, retry logic
│   ├── database.py     # asyncpg pool (FastAPI) + psycopg2 (Celery) + schema SQL
│   ├── models.py       # Pydantic request/response schemas
│   └── celery_app.py   # Celery + Redis configuration
├── scripts/
│   ├── bench.py        # Load tester — submits batch, polls, prints throughput
│   └── init_db.py      # Creates PostgreSQL schema (run once)
├── docker-compose.yml  # Redis + PostgreSQL
├── requirements.txt
└── .env.example
```

---

## Key Concepts Demonstrated

| Concept | Where |
|---|---|
| Celery task dispatch | `main.py` → `process_term.delay()` |
| Redis as message broker | `celery_app.py` |
| `FOR UPDATE SKIP LOCKED` | `tasks.py` — prevents double-processing |
| `asyncio.gather` parallel LLM calls | `tasks.py` → `_call_llm_async()` |
| Atomic job completion counter | `tasks.py` → `UPDATE jobs SET completed_terms + 1` |
| Job state machine | PostgreSQL: `queued → processing → done` |
| Retry with backoff | `@celery_app.task(max_retries=3, default_retry_delay=10)` |
| Graceful final failure | `tasks.py` — counts failed terms so job reaches `done` |
| OpenAI-compatible LLM API | `tasks.py` → `POST /v1/chat/completions` |

## Installation
1. tutorial:https://medium.com/@alexagriffith/running-vllm-hello-world-on-a-mac-9ea03fba7ec6
2. vllm:https://vllm.ai/