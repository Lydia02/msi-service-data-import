"""
Two ways to load the mock API into SQLite, plus a duplicate clean-up.

naive_import  - reproduces the incident: appends each page, commits per page,
                restarts from page 1 on a retry, and reports "Success" because
                the last request worked.
find_and_quarantine_duplicates - recovery: moves extra copies to a quarantine
                table (nothing is deleted) and keeps one copy of each record.
safe_import   - the fix: unique key + upsert (idempotent), a saved checkpoint so
                a retry resumes after the last committed page, page + checkpoint
                committed together, and "complete" only when counts reconcile.
"""

import json
import sqlite3
from datetime import datetime, timezone

from mock_api import ApiTimeout


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# =============================================================================
# The faulty integration (reproduces the incident)
# =============================================================================

def naive_import(api, conn, max_attempts=3):
    conn.execute("""CREATE TABLE IF NOT EXISTS naive_records (
        row_id INTEGER PRIMARY KEY AUTOINCREMENT,
        source_id TEXT, payload TEXT, attempt INTEGER, page INTEGER, loaded_at TEXT)""")
    for attempt in range(1, max_attempts + 1):
        try:
            page = 1                                   # BUG: always starts at page 1
            while True:
                data = api.get_page(page)
                for r in data["records"]:              # BUG: plain INSERT, no unique key
                    conn.execute("INSERT INTO naive_records (source_id, payload, attempt, page,"
                                 " loaded_at) VALUES (?,?,?,?,?)",
                                 (r["source_id"], json.dumps(r, sort_keys=True), attempt, page, now()))
                conn.commit()                          # BUG: each page committed on its own
                if page >= data["total_pages"]:
                    return "Success"                   # BUG: only checks the last request
                page += 1
        except ApiTimeout:
            continue                                   # retry from the beginning
    return "Failed"


# =============================================================================
# Recovery: find duplicates without deleting legitimate records
# =============================================================================

def find_and_quarantine_duplicates(conn):
    """For each source_id stored more than once, keep the FIRST copy (lowest row_id).
    Extra copies with an identical payload are moved to quarantine.
    Extra copies whose payload differs are only flagged - a person must decide."""
    conn.execute("CREATE TABLE IF NOT EXISTS quarantine AS SELECT *, '' AS reason "
                 "FROM naive_records WHERE 0")
    dupes = conn.execute("""
        SELECT r.row_id, r.source_id, r.payload, k.keep_id, kept.payload
        FROM (SELECT source_id, MIN(row_id) AS keep_id            -- IDs stored more than once,
              FROM naive_records GROUP BY source_id               -- and which copy to keep
              HAVING COUNT(*) > 1) k
        JOIN naive_records r    ON r.source_id = k.source_id AND r.row_id <> k.keep_id
        JOIN naive_records kept ON kept.row_id = k.keep_id
        ORDER BY r.row_id""").fetchall()
    moved, flagged = 0, []
    with conn:
        for row_id, source_id, payload, keep_id, keep_payload in dupes:
            if payload == keep_payload:
                conn.execute("INSERT INTO quarantine SELECT *, ? FROM naive_records WHERE row_id=?",
                             (f"duplicate of row {keep_id}", row_id))
                conn.execute("DELETE FROM naive_records WHERE row_id=?", (row_id,))
                moved += 1
            else:
                flagged.append(source_id)
    return {"duplicate_copies_found": len(dupes), "moved_to_quarantine": moved,
            "flagged_for_review": flagged}


# =============================================================================
# The fixed integration
# =============================================================================

SAFE_SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    source_id TEXT PRIMARY KEY,           -- unique key: a record can only exist once
    payload   TEXT NOT NULL,
    run_id    TEXT NOT NULL,
    loaded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS checkpoint (
    job TEXT PRIMARY KEY, run_id TEXT, last_page_committed INTEGER, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS run_log (
    run_id TEXT PRIMARY KEY, status TEXT, pages_expected INTEGER, pages_committed INTEGER,
    source_total INTEGER, rows_for_run INTEGER, retries INTEGER, detail TEXT
);
"""


def safe_import(api, conn, run_id, job="mock_api", max_retries_per_page=3):
    conn.executescript(SAFE_SCHEMA)
    row = conn.execute("SELECT run_id, last_page_committed FROM checkpoint WHERE job=?",
                       (job,)).fetchone()
    # Resume an unfinished run from its checkpoint; a finished run starts a new pass.
    if row and row[0] == run_id:
        page = row[1] + 1
    else:
        page = 1
    retries, total_pages, source_total = 0, None, None

    while total_pages is None or page <= total_pages:
        for attempt in range(1, max_retries_per_page + 1):
            try:
                data = api.get_page(page)
                break
            except ApiTimeout:
                retries += 1
        else:  # retries used up: stop, keep the checkpoint, report INCOMPLETE
            return _finish(conn, run_id, "INCOMPLETE", total_pages, page - 1, source_total, retries,
                           f"page {page} failed {max_retries_per_page} times; resume from checkpoint")
        total_pages, source_total = data["total_pages"], data["total_records"]
        with conn:  # page rows and checkpoint commit together, or not at all
            for r in data["records"]:
                conn.execute("INSERT INTO records (source_id, payload, run_id, loaded_at) VALUES (?,?,?,?)"
                             " ON CONFLICT(source_id) DO UPDATE SET payload=excluded.payload,"
                             " run_id=excluded.run_id, loaded_at=excluded.loaded_at",
                             (r["source_id"], json.dumps(r, sort_keys=True), run_id, now()))
            conn.execute("INSERT INTO checkpoint (job, run_id, last_page_committed, updated_at)"
                         " VALUES (?,?,?,?) ON CONFLICT(job) DO UPDATE SET run_id=excluded.run_id,"
                         " last_page_committed=excluded.last_page_committed, updated_at=excluded.updated_at",
                         (job, run_id, page, now()))
        page += 1

    # Reconcile before calling it complete.
    rows_for_run = conn.execute("SELECT COUNT(*) FROM records WHERE run_id=?", (run_id,)).fetchone()[0]
    total_rows = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
    ok = rows_for_run == source_total and total_rows == source_total
    detail = f"source {source_total}, rows for run {rows_for_run}, rows in table {total_rows}"
    return _finish(conn, run_id, "COMPLETE" if ok else "MISMATCH", total_pages, total_pages,
                   source_total, retries, detail)


def _finish(conn, run_id, status, pages_expected, pages_committed, source_total, retries, detail):
    rows_for_run = conn.execute("SELECT COUNT(*) FROM records WHERE run_id=?", (run_id,)).fetchone()[0]
    with conn:
        conn.execute("INSERT OR REPLACE INTO run_log VALUES (?,?,?,?,?,?,?,?)",
                     (run_id, status, pages_expected, pages_committed, source_total, rows_for_run,
                      retries, detail))
    return dict(zip(["run_id", "status", "pages_expected", "pages_committed", "source_total",
                     "rows_for_run", "retries", "detail"],
                    [run_id, status, pages_expected, pages_committed, source_total, rows_for_run,
                     retries, detail]))


def new_connection(path=":memory:"):
    return sqlite3.connect(path)
