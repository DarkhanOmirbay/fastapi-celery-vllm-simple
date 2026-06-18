"""Database helpers.

asyncpg  → used by FastAPI (async endpoints).
psycopg2 → used by Celery tasks (sync workers).
Both read the same DATABASE_URL env var.
"""
import os
import asyncpg
import psycopg2
import psycopg2.extras
from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://qaztermBench:secret@localhost:5432/qaztermBench",
)

# ── Schema ─────────────────────────────────────────────────────────────────────

CREATE_SCHEMA_SQL = """
CREATE EXTENSION IF NOT EXISTS "pgcrypto";

CREATE TABLE IF NOT EXISTS jobs (
    id              UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    status          VARCHAR(20) NOT NULL DEFAULT 'queued',
    total_terms     INT         NOT NULL,
    completed_terms INT         NOT NULL DEFAULT 0,
    created_at      TIMESTAMPTZ DEFAULT NOW(),
    completed_at    TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS terms (
    id           UUID         PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id       UUID         NOT NULL REFERENCES jobs(id),
    term         VARCHAR(500) NOT NULL,
    domain       VARCHAR(100) NOT NULL,
    status       VARCHAR(20)  NOT NULL DEFAULT 'pending',
    etymology    TEXT,
    definition   TEXT,
    error        TEXT,
    started_at   TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    created_at   TIMESTAMPTZ  DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_terms_job_id ON terms(job_id);
CREATE INDEX IF NOT EXISTS idx_terms_status  ON terms(status);
"""

# ── asyncpg pool (FastAPI) ──────────────────────────────────────────────────────

async def create_pool() -> asyncpg.Pool:
    return await asyncpg.create_pool(DATABASE_URL, min_size=2, max_size=10)


async def init_schema(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        await conn.execute(CREATE_SCHEMA_SQL)

# ── psycopg2 connection (Celery tasks) ─────────────────────────────────────────

def get_sync_conn() -> psycopg2.extensions.connection:
    return psycopg2.connect(DATABASE_URL, cursor_factory=psycopg2.extras.DictCursor)
