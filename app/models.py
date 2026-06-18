from pydantic import BaseModel
from typing import List, Optional


class TermInput(BaseModel):
    term: str
    domain: str


class BatchRequest(BaseModel):
    terms: List[TermInput]


class BatchResponse(BaseModel):
    job_id: str


class JobStatus(BaseModel):
    job_id: str
    status: str       # queued | processing | done
    total: int
    completed: int
    pct: float        # 0.0 – 100.0


class Metrics(BaseModel):
    jobs_run: int
    terms_processed: int
    avg_sec_per_term: Optional[float]
