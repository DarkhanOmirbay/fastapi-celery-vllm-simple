#!/usr/bin/env python3
"""Load tester — submits a batch of terms and polls until done.

Usage:
    python scripts/bench.py               # 20 terms
    python scripts/bench.py --count 100
"""
import argparse
import time

import httpx

BASE_URL = "http://localhost:8080"

TERM_POOL = [
    {"term": "photosynthesis", "domain": "biology"},
    {"term": "neuron",         "domain": "biology"},
    {"term": "catalyst",       "domain": "chemistry"},
    {"term": "osmosis",        "domain": "chemistry"},
    {"term": "mitosis",        "domain": "biology"},
    {"term": "ablation",       "domain": "medicine"},
    {"term": "biopsy",         "domain": "medicine"},
    {"term": "antigen",        "domain": "medicine"},
    {"term": "avalanche",      "domain": "geology"},
    {"term": "tectonics",      "domain": "geology"},
]


def run_bench(count: int) -> None:
    terms = (TERM_POOL * (count // len(TERM_POOL) + 1))[:count]

    print(f"Submitting {len(terms)} terms to {BASE_URL}/terms/batch ...")
    start = time.time()

    with httpx.Client(base_url=BASE_URL, timeout=30) as client:
        r = client.post("/terms/batch", json={"terms": terms})
        r.raise_for_status()
        job_id = r.json()["job_id"]
        print(f"Job created: {job_id}")

        while True:
            s = client.get(f"/job/{job_id}").json()
            print(f"\r  {s['completed']:>4}/{s['total']}  ({s['pct']:5.1f}%)  [{s['status']}]",
                  end="", flush=True)
            if s["status"] == "done":
                break
            time.sleep(1)

    elapsed = time.time() - start
    print(f"\n\nDone in {elapsed:.1f}s")
    print(f"  {len(terms) / elapsed:.2f} terms/sec  |  {len(terms) / elapsed * 60:.1f} terms/min")

    with httpx.Client(base_url=BASE_URL) as client:
        m = client.get("/metrics").json()
    print(f"\nMetrics (all jobs so far):")
    print(f"  jobs_run         : {m['jobs_run']}")
    print(f"  terms_processed  : {m['terms_processed']}")
    avg = m["avg_sec_per_term"]
    print(f"  avg_sec_per_term : {avg:.3f}s" if avg else "  avg_sec_per_term : n/a (Phase 1)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=20)
    parser.add_argument("--url",   type=str, default=BASE_URL)
    args = parser.parse_args()
    BASE_URL = args.url
    run_bench(args.count)
