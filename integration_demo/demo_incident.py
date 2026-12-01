#!/usr/bin/env python3
"""
Question 3 demonstration: a paginated import that times out and retries.

  python integration_demo/demo_incident.py

Part A reproduces the incident with the faulty loader.
Part B recovers: finds duplicates and quarantines the extra copies.
Part C runs the fixed loader against the same failure, then reruns it.
Everything runs in memory against a mock API - no live system.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mock_api import MockPaginatedAPI          # noqa: E402
import loaders as L                            # noqa: E402


def count(conn, sql):
    return conn.execute(sql).fetchone()[0]


def line(title):
    print("\n" + "=" * 72 + f"\n{title}\n" + "=" * 72)


def main():
    # ---------------------------------------------------------------- A
    line("A. FAULTY LOADER - page 2 times out once (reproduces the incident)")
    api = MockPaginatedAPI(total=800, page_size=500, timeouts={2: 1})
    conn = L.new_connection()
    status = L.naive_import(api, conn)
    print("API requests  :", api.calls)
    print("Job status    :", status)
    rows = count(conn, "SELECT COUNT(*) FROM naive_records")
    unique = count(conn, "SELECT COUNT(DISTINCT source_id) FROM naive_records")
    print(f"Source records: {len(api.records)}")
    print(f"Rows stored   : {rows}   distinct source IDs: {unique}   extra rows: {rows - unique}")
    print("Rows by attempt and page (evidence):")
    for attempt, page, n in conn.execute("SELECT attempt, page, COUNT(*) FROM naive_records "
                                         "GROUP BY attempt, page ORDER BY attempt, page"):
        print(f"   attempt {attempt}, page {page}: {n} rows")
    dup_ids = count(conn, "SELECT COUNT(*) FROM (SELECT source_id FROM naive_records "
                          "GROUP BY source_id HAVING COUNT(*) > 1)")
    rng = conn.execute("SELECT MIN(source_id), MAX(source_id) FROM (SELECT source_id FROM naive_records "
                       "GROUP BY source_id HAVING COUNT(*) > 1)").fetchone()
    print(f"Source IDs stored twice: {dup_ids} ({rng[0]} to {rng[1]} = exactly page 1)")

    # ---------------------------------------------------------------- B
    line("B. RECOVERY - quarantine extra copies, keep the first copy of each record")
    result = L.find_and_quarantine_duplicates(conn)
    print("Result        :", result)
    print("Rows left     :", count(conn, "SELECT COUNT(*) FROM naive_records"),
          "| distinct IDs:", count(conn, "SELECT COUNT(DISTINCT source_id) FROM naive_records"),
          "| in quarantine (not deleted):", count(conn, "SELECT COUNT(*) FROM quarantine"))

    # ---------------------------------------------------------------- C
    line("C. FIXED LOADER - same timeout on page 2")
    api = MockPaginatedAPI(total=800, page_size=500, timeouts={2: 1})
    conn = L.new_connection()
    run = L.safe_import(api, conn, run_id="run-1")
    print("API requests  :", api.calls, " <- page 1 fetched once; retry resumed at page 2")
    print("Run result    :", run)
    print("Rows stored   :", count(conn, "SELECT COUNT(*) FROM records"))

    line("C2. FIXED LOADER - page 2 keeps timing out (retries used up)")
    api = MockPaginatedAPI(total=800, page_size=500, timeouts={2: 5})
    conn2 = L.new_connection()
    run = L.safe_import(api, conn2, run_id="run-2")
    print("Run result    :", run)
    print("Checkpoint    :", conn2.execute("SELECT job, run_id, last_page_committed FROM checkpoint").fetchone())
    print("Resume later (API healthy again):")
    api.timeouts = {}
    run = L.safe_import(api, conn2, run_id="run-2")
    print("Run result    :", run)
    print("API requests  :", api.calls)

    line("C3. FIXED LOADER - whole job run again (idempotent)")
    api = MockPaginatedAPI(total=800, page_size=500)
    run = L.safe_import(api, conn, run_id="run-3")
    print("Run result    :", run)
    print("Rows stored   :", count(conn, "SELECT COUNT(*) FROM records"), "(still 800, no duplicates)")


if __name__ == "__main__":
    main()
