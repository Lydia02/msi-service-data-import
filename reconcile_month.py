#!/usr/bin/env python3
"""
Independent reconciliation of one monthly total (Question 4).

This script does NOT use msi_import.py. It reads the raw CSV on its own, adds up
every service value present, works out which rows should be excluded using its own
simple checks, and compares "raw total - excluded" with what the database stored.

Usage:
    python reconcile_month.py oct_revised.csv 2025-10
"""

import csv
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

SERVICES = ["iud", "ius", "implanon", "jadelle", "depo", "sayana", "norist"]


def number(text):
    text = text.strip()
    return int(text) if text.isdigit() else None


def row_total(row):
    """Sum of the service values that are present (blanks add nothing)."""
    return sum(number(row[c]) or 0 for c in SERVICES)


def exclusion_reason(row):
    fid, name = row["orgunitid"].strip(), row["orgunitname"].strip()
    if not fid.isdigit() or name in ("", "#N/A"):
        return "Invalid facility ID or name (#N/A)"
    values = [row[c].strip() for c in SERVICES]
    if all(v == "" for v in values):
        return "All seven service values blank"
    if any(v == "" for v in values):
        return "Some service values blank (IUD/IUS)"
    if any(number(v) is None for v in values):
        return "Service value not a whole number"
    return None


def main(csv_path, period, db_path="msi.db"):
    with open(csv_path, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))

    raw_total = sum(row_total(r) for r in rows)
    excluded = defaultdict(lambda: [0, 0])          # reason -> [rows, services]
    clean = []
    for r in rows:
        reason = exclusion_reason(r)
        if reason:
            excluded[reason][0] += 1
            excluded[reason][1] += row_total(r)
        else:
            clean.append(r)

    # Same facility ID more than once in the month with different data -> excluded.
    ids = Counter(r["orgunitid"].strip() for r in clean)
    for r in clean[:]:
        if ids[r["orgunitid"].strip()] > 1:
            excluded["Facility ID used by two facilities"][0] += 1
            excluded["Facility ID used by two facilities"][1] += row_total(r)
            clean.remove(r)

    expected_rows = len(clean)
    expected_total = sum(row_total(r) for r in clean)

    conn = sqlite3.connect(db_path)
    total_sql = " + ".join(SERVICES)
    db_rows, db_total = conn.execute(
        f"SELECT COUNT(*), SUM({total_sql}) FROM service_record WHERE period=?", (period,)).fetchone()

    print(f"Independent reconciliation: {Path(csv_path).name} vs database period {period}\n")
    print(f"{'':45}{'Rows':>8}{'Services':>12}")
    print(f"{'Raw file (all values present)':45}{len(rows):>8,}{raw_total:>12,}")
    for reason, (n, s) in sorted(excluded.items(), key=lambda kv: -kv[1][0]):
        print(f"{'  less: ' + reason:45}{-n:>8,}{-s:>12,}")
    print(f"{'Expected in database':45}{expected_rows:>8,}{expected_total:>12,}")
    print(f"{'Actually in database':45}{db_rows:>8,}{db_total:>12,}")
    ok = (expected_rows, expected_total) == (db_rows, db_total)
    print(f"{'Difference':45}{db_rows - expected_rows:>8,}{db_total - expected_total:>12,}")
    print("\nRESULT:", "RECONCILED - database matches the source after exclusions" if ok else "DOES NOT RECONCILE")
    return 0 if ok else 1


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1], sys.argv[2], *(sys.argv[3:4])))
