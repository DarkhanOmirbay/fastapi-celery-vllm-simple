#!/usr/bin/env python3
"""Run once to create the PostgreSQL schema.

Usage:
    cd qaztermBench
    python scripts/init_db.py
"""
import asyncio
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from app.database import create_pool, init_schema


async def main():
    pool = await create_pool()
    await init_schema(pool)
    await pool.close()
    print("Schema created successfully.")


if __name__ == "__main__":
    asyncio.run(main())
