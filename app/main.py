"""FastAPI application.

Endpoints:
    POST /terms/batch   — submit a list of terms, get back a job_id
    GET  /job/{job_id}  — poll completion: status, total, completed, pct
    GET  /metrics       — aggregate stats: jobs run, terms processed, avg sec/term
"""
import uuid
from contextlib import asynccontextmanager

import asyncpg
from fastapi import FastAPI, HTTPException

from app.database import create_pool, init_schema
from app.models import BatchRequest, BatchResponse, JobStatus, Metrics
from app.tasks import process_term


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.pool = await create_pool()
    await init_schema(app.state.pool)
    yield
    await app.state.pool.close()


app = FastAPI(title="QazTermBench", lifespan=lifespan)


# ── POST /terms/batch ──────────────────────────────────────────────────────────

@app.post("/terms/batch", response_model=BatchResponse)
async def submit_batch(request: BatchRequest):
    pool: asyncpg.Pool = app.state.pool

    async with pool.acquire() as conn:
        async with conn.transaction():
            job_id = await conn.fetchval(
                """
                INSERT INTO jobs (total_terms, status)
                VALUES ($1, 'queued')
                RETURNING id
                """,
                len(request.terms),
            )

            term_ids = []
            for term in request.terms:
                term_id = await conn.fetchval(
                    """
                    INSERT INTO terms (job_id, term, domain)
                    VALUES ($1, $2, $3)
                    RETURNING id
                    """,
                    job_id,
                    term.term,
                    term.domain,
                )
                term_ids.append(str(term_id))

    # Dispatch outside the DB transaction so Celery workers don't race
    # against rows that haven't been committed yet.
    for term_id in term_ids:
        process_term.delay(term_id)

    return BatchResponse(job_id=str(job_id))


# ── GET /job/{job_id} ──────────────────────────────────────────────────────────

@app.get("/job/{job_id}", response_model=JobStatus)
async def get_job(job_id: str):
    pool: asyncpg.Pool = app.state.pool

    try:
        uid = uuid.UUID(job_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid job_id format")

    row = await pool.fetchrow(
        "SELECT id, status, total_terms, completed_terms FROM jobs WHERE id = $1",
        uid,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")

    pct = (row["completed_terms"] / row["total_terms"] * 100) if row["total_terms"] > 0 else 0.0

    return JobStatus(
        job_id=str(row["id"]),
        status=row["status"],
        total=row["total_terms"],
        completed=row["completed_terms"],
        pct=round(pct, 1),
    )


# ── GET /metrics ───────────────────────────────────────────────────────────────

@app.get("/metrics", response_model=Metrics)
async def get_metrics():
    pool: asyncpg.Pool = app.state.pool

    row = await pool.fetchrow(
        """
        SELECT
            COUNT(DISTINCT j.id)                                                  AS jobs_run,
            COUNT(t.id) FILTER (WHERE t.status = 'done')                         AS terms_processed,
            AVG(
                EXTRACT(EPOCH FROM (t.completed_at - t.started_at))
            ) FILTER (WHERE t.status = 'done' AND t.started_at IS NOT NULL)      AS avg_sec
        FROM jobs j
        LEFT JOIN terms t ON t.job_id = j.id
        """
    )

    return Metrics(
        jobs_run=row["jobs_run"] or 0,
        terms_processed=row["terms_processed"] or 0,
        avg_sec_per_term=round(float(row["avg_sec"]), 3) if row["avg_sec"] else None,
    )
