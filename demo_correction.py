#!/usr/bin/env python3
"""
Question 2 demonstration: processing a corrected file.

Builds a fresh demo database (q2_demo.db - the main msi.db is not touched),
imports the four original monthly files, then:
  1. applies the correction with a simulated failure halfway  -> nothing saved
  2. applies the correction properly                          -> 1 updated, 1 new, 1 rejected
  3. submits the same correction again                        -> nothing changes
and prints counts and totals after each step.

Usage:
    python demo_correction.py [correction_file]
"""

import sys
from pathlib import Path

import msi_import as m

HERE = Path(__file__).resolve().parent
DEMO_DB = HERE / "q2_demo.db"
MONTHLY_FILES = ["jul_revised.csv", "aug_revised.csv", "sep_revised.csv", "oct_revised.csv"]
DEFAULT_FIXTURE = HERE / "fixtures" / "oct_2025_correction_TEST.csv"
REASON = "Program officer correction to Oct-25 (test fixture)"
WATCH = ["5249", "0977", "2160"]   # the three facilities in the fixture
TOTAL = " + ".join(m.SERVICE_COLUMNS)


def snapshot(conn, label):
    q = lambda sql, *a: conn.execute(sql, a).fetchone()[0]
    snap = {
        "Step": label,
        "Oct records": q("SELECT COUNT(*) FROM service_record WHERE period='2025-10'"),
        "Oct facilities": q("SELECT COUNT(DISTINCT facility_id) FROM service_record WHERE period='2025-10'"),
        "Oct total services": q(f"SELECT SUM({TOTAL}) FROM service_record WHERE period='2025-10'"),
        "All records": q("SELECT COUNT(*) FROM service_record"),
        "All services": q(f"SELECT SUM({TOTAL}) FROM service_record"),
        "History rows": q("SELECT COUNT(*) FROM change_history"),
    }
    for fid in WATCH:
        row = conn.execute(f"SELECT implanon, depo, {TOTAL} AS total FROM service_record "
                           "WHERE facility_id=? AND period='2025-10'", (fid,)).fetchone()
        snap[fid] = "not stored" if row is None else \
            f"impl={row['implanon']} depo={row['depo']} total={row['total']}"
    return snap


def main():
    fixture = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_FIXTURE
    missing = [f for f in MONTHLY_FILES if not (HERE / f).exists()]
    if missing:
        print("Copy the original data files into this folder first. Missing: " + ", ".join(missing))
        return 1

    if DEMO_DB.exists():
        DEMO_DB.unlink()
    conn = m.connect(DEMO_DB)
    print(f"Demo database: {DEMO_DB}\nCorrection file: {fixture}\n")

    for f in MONTHLY_FILES:
        m.import_file(conn, HERE / f)
    snaps = [snapshot(conn, "0. Before correction")]

    print("=" * 70 + "\nSTEP 1: correction with a simulated failure after 2 records written")
    m.print_batch(m.import_file(conn, fixture, REASON, mode="correction", fail_after=2))
    snaps.append(snapshot(conn, "1. After failed attempt"))

    print("\n" + "=" * 70 + "\nSTEP 2: correction applied")
    m.print_batch(m.import_file(conn, fixture, REASON, mode="correction"))
    snaps.append(snapshot(conn, "2. After correction"))

    print("\n" + "=" * 70 + "\nSTEP 3: same correction file submitted again")
    m.print_batch(m.import_file(conn, fixture, REASON, mode="correction"))
    snaps.append(snapshot(conn, "3. After resubmission"))

    print("\n" + "=" * 70 + "\nBEFORE AND AFTER")
    cols = list(snaps[0].keys())
    rows = [{c: (f"{s[c]:,}" if isinstance(s[c], int) else s[c]) for c in cols} for s in snaps]
    m.print_table(rows, cols[:7])
    print()
    m.print_table(rows, ["Step", *WATCH])

    print("\n" + "=" * 70 + "\nCHANGE HISTORY (how the previous value and reason stay traceable)")
    m.print_table([dict(r) for r in conn.execute(
        "SELECT facility_id, period, field, old_value, new_value, batch_id, source_file,"
        " source_row, reason FROM change_history ORDER BY change_id")])

    print("\nREJECTED ROWS FROM THE CORRECTION FILE")
    m.print_table([dict(r) for r in conn.execute(
        "SELECT batch_id, source_row, facility_id, reason FROM rejected_record"
        " WHERE source_file=? ORDER BY batch_id", (fixture.name,))])

    print("\nIMPORT LOG FOR THE CORRECTION FILE")
    m.print_table([dict(r) for r in conn.execute(
        "SELECT batch_id, mode, status, inserted, updated, unchanged, rejected, error_message"
        " FROM import_batch WHERE source_file=? ORDER BY batch_id", (fixture.name,))])
    return 0


if __name__ == "__main__":
    sys.exit(main())
