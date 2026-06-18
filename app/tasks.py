"""Celery tasks.

Phase 1 (skeleton): each term sleeps 0.5s — verifies the pipeline without LLM.
Phase 2 (LLM):      two parallel calls per term via asyncio.gather.

Toggle by commenting/uncommenting the two blocks inside process_term().
"""
import os
import time
import asyncio
import random

import httpx

from app.celery_app import celery_app
from app.database import get_sync_conn
from dotenv import load_dotenv

load_dotenv()

LLM_BASE_URL = os.getenv("LLM_BASE_URL", "http://localhost:8000")
LLM_MODEL    = os.getenv("LLM_MODEL",    "HuggingFaceTB/SmolLM2-1.7B-Instruct")


# ── Phase 2: async LLM calls ───────────────────────────────────────────────────

async def _call_llm_async(term: str, domain: str) -> tuple[str, str]:
    """Send etymology + definition requests in parallel.

    asyncio.gather fires both HTTP requests at the same time.
    vLLM receives them together and batches them — roughly 2x faster than sequential.
    """
    etymology_payload = {
        "model": LLM_MODEL,
        "messages": [{"role": "user", "content": f"What is the etymology of '{term}'? One sentence only."}],
        "max_tokens": 80,
        "temperature": 0.3,
    }
    definition_payload = {
        "model": LLM_MODEL,
        "messages": [{"role": "user", "content": f"Define '{term}' in the domain of {domain}. One sentence only."}],
        "max_tokens": 100,
        "temperature": 0.3,
    }

    async with httpx.AsyncClient(base_url=LLM_BASE_URL, timeout=30) as client:
        eth_resp, def_resp = await asyncio.gather(
            client.post("/v1/chat/completions", json=etymology_payload),
            client.post("/v1/chat/completions", json=definition_payload),
        )

    eth_resp.raise_for_status()
    def_resp.raise_for_status()

    etymology  = eth_resp.json()["choices"][0]["message"]["content"].strip()
    definition = def_resp.json()["choices"][0]["message"]["content"].strip()
    return etymology, definition


# ── Celery task ────────────────────────────────────────────────────────────────

@celery_app.task(bind=True, max_retries=3, default_retry_delay=10)
def process_term(self, term_id: str) -> None:
    conn = get_sync_conn()
    try:
        with conn.cursor() as cur:
            # FOR UPDATE SKIP LOCKED — if two workers receive the same term_id,
            # the second one gets 0 rows and exits instead of double-processing.
            cur.execute(
                """
                SELECT term, domain
                FROM   terms
                WHERE  id = %s AND status = 'pending'
                FOR UPDATE SKIP LOCKED
                """,
                (term_id,),
            )
            row = cur.fetchone()
            if not row:
                return  # Already claimed by another worker.

            term, domain = row["term"], row["domain"]

            cur.execute(
                "UPDATE terms SET status = 'processing', started_at = NOW() WHERE id = %s",
                (term_id,),
            )
            conn.commit()

        # ── Phase 1: skeleton ──────────────────────────────────────────────────
        # Comment these two lines out and uncomment Phase 2 when vllm serve is running.
        # time.sleep(0.5)
        # etymology, definition = None, None

        # ── Phase 2: real LLM calls ────────────────────────────────────────────
        if random.random() < 0.05:
            raise ValueError("Simulated LLM timeout")  # 5% failure — tests retry logic
        
        etymology, definition = asyncio.run(_call_llm_async(term, domain))

        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE terms
                SET    status = 'done',
                       etymology    = %s,
                       definition   = %s,
                       completed_at = NOW()
                WHERE  id = %s
                RETURNING job_id
                """,
                (etymology, definition, term_id),
            )
            job_id = str(cur.fetchone()["job_id"])

            # Atomic counter — flips job to 'done' when the last term finishes.
            cur.execute(
                """
                UPDATE jobs
                SET
                    completed_terms = completed_terms + 1,
                    status = CASE
                        WHEN completed_terms + 1 >= total_terms THEN 'done'
                        ELSE 'processing'
                    END,
                    completed_at = CASE
                        WHEN completed_terms + 1 >= total_terms THEN NOW()
                        ELSE NULL
                    END
                WHERE id = %s
                """,
                (job_id,),
            )
            conn.commit()

    except Exception as exc:
        conn.rollback()
        is_final_failure = self.request.retries >= self.max_retries
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE terms SET status = 'failed', error = %s WHERE id = %s RETURNING job_id",
                    (str(exc)[:500], term_id),
                )
                row = cur.fetchone()
                if is_final_failure and row:
                    cur.execute(
                        """
                        UPDATE jobs
                        SET
                            completed_terms = completed_terms + 1,
                            status = CASE
                                WHEN completed_terms + 1 >= total_terms THEN 'done'
                                ELSE 'processing'
                            END,
                            completed_at = CASE
                                WHEN completed_terms + 1 >= total_terms THEN NOW()
                                ELSE NULL
                            END
                        WHERE id = %s
                        """,
                        (str(row["job_id"]),),
                    )
                conn.commit()
        except Exception:
            pass
        raise self.retry(exc=exc)

    finally:
        conn.close()
