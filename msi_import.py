#!/usr/bin/env python3
"""
MSI Nigeria - monthly facility service-delivery import prototype.

Imports monthly CSV files into a local SQLite database, validates every row,
keeps invalid rows aside (with source and reason) for review, prevents
duplicates on re-import, records every change, and produces summaries.

Standard library only (Python 3.9+). No third-party packages needed.

Usage (run `python msi_import.py --help` for details):
    python msi_import.py import jul_revised.csv aug_revised.csv sep_revised.csv oct_revised.csv
    python msi_import.py summary
    python msi_import.py export
    python msi_import.py trace 5249
    python msi_import.py correct fixtures/oct_2025_correction_TEST.csv --reason "..."
"""

import argparse
import csv
import hashlib
import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

# =============================================================================
# 1. VALIDATION RULES  -  change the rules here
# =============================================================================

# Columns every file must contain (compared case-insensitively, spaces trimmed).
REQUIRED_COLUMNS = [
    "periodname", "orgunitname", "orgunitid",
    "iud", "ius", "implanon", "jadelle", "depo", "sayana", "norist",
]

# The seven service columns. Their sum = total recorded services.
SERVICE_COLUMNS = ["iud", "ius", "implanon", "jadelle", "depo", "sayana", "norist"]

# Facility ID: digits only. It is ALWAYS handled as text, so "0011" stays "0011".
FACILITY_ID_PATTERN = re.compile(r"^\d+$")

# Period labels look like "Jul-25" or "Sept-25".
PERIOD_PATTERN = re.compile(r"^([A-Za-z]{3,4})-(\d{2})$")
MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7,
    "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}

# Text that means "no real value" (e.g. Excel lookup errors).
PLACEHOLDER_VALUES = {"#N/A", "N/A", "#REF!", "#VALUE!", "NULL", "NONE"}

# Service values above this are accepted but listed for a human to check.
HIGH_VALUE_THRESHOLD = 500

DEFAULT_DB = Path(__file__).resolve().with_name("msi.db")
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().with_name("output")


# =============================================================================
# 2. DATABASE  -  four tables
# =============================================================================

SCHEMA = """
-- One receipt per import attempt (successful or failed).
CREATE TABLE IF NOT EXISTS import_batch (
    batch_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    source_file   TEXT NOT NULL,
    mode          TEXT NOT NULL DEFAULT 'monthly',   -- monthly / correction
    file_sha256   TEXT NOT NULL,
    change_reason TEXT,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    status        TEXT NOT NULL,          -- completed / failed
    error_message TEXT,
    rows_read     INTEGER DEFAULT 0,
    inserted      INTEGER DEFAULT 0,      -- new records
    updated       INTEGER DEFAULT 0,      -- existing records whose values changed
    unchanged     INTEGER DEFAULT 0,      -- existing records, identical values
    rejected      INTEGER DEFAULT 0       -- invalid rows sent for review
);

-- Valid records. Record key = (facility_id, period): one row per facility per month.
CREATE TABLE IF NOT EXISTS service_record (
    facility_id     TEXT NOT NULL,        -- TEXT keeps leading zeros
    period          TEXT NOT NULL,        -- normalised to YYYY-MM
    period_label    TEXT NOT NULL,        -- as written in the file, e.g. Sept-25
    facility_name   TEXT NOT NULL,
    iud             INTEGER NOT NULL CHECK (iud >= 0),
    ius             INTEGER NOT NULL CHECK (ius >= 0),
    implanon        INTEGER NOT NULL CHECK (implanon >= 0),
    jadelle         INTEGER NOT NULL CHECK (jadelle >= 0),
    depo            INTEGER NOT NULL CHECK (depo >= 0),
    sayana          INTEGER NOT NULL CHECK (sayana >= 0),
    norist          INTEGER NOT NULL CHECK (norist >= 0),
    source_file     TEXT NOT NULL,        -- file the current values came from
    source_row      INTEGER NOT NULL,     -- line number in that file
    batch_id        INTEGER NOT NULL REFERENCES import_batch(batch_id),
    first_batch_id  INTEGER NOT NULL REFERENCES import_batch(batch_id),
    updated_at      TEXT NOT NULL,
    PRIMARY KEY (facility_id, period)
);

-- Invalid rows, kept exactly as received, with where they came from and why.
CREATE TABLE IF NOT EXISTS rejected_record (
    reject_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id      INTEGER NOT NULL REFERENCES import_batch(batch_id),
    source_file   TEXT NOT NULL,
    source_row    INTEGER NOT NULL,
    facility_id   TEXT,
    period_label  TEXT,
    raw_values    TEXT NOT NULL,          -- JSON of the original row
    reason        TEXT NOT NULL
);

-- Audit trail: every value that changes keeps its old value and the reason.
CREATE TABLE IF NOT EXISTS change_history (
    change_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    facility_id   TEXT NOT NULL,
    period        TEXT NOT NULL,
    field         TEXT NOT NULL,
    old_value     TEXT,
    new_value     TEXT,
    batch_id      INTEGER NOT NULL REFERENCES import_batch(batch_id),
    source_file   TEXT NOT NULL,
    source_row    INTEGER NOT NULL,
    reason        TEXT NOT NULL,
    changed_at    TEXT NOT NULL
);
"""


def connect(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    # Upgrade databases created before the 'mode' column existed.
    columns = [r["name"] for r in conn.execute("PRAGMA table_info(import_batch)")]
    if "mode" not in columns:
        conn.execute("ALTER TABLE import_batch ADD COLUMN mode TEXT NOT NULL DEFAULT 'monthly'")
        conn.commit()
    return conn


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256_of(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# =============================================================================
# 3. VALIDATION  -  checks one row, returns (clean_record, list_of_problems)
# =============================================================================

def parse_period(text):
    """'Jul-25' -> '2025-07'; 'Sept-25' -> '2025-09'. Returns None if invalid."""
    m = PERIOD_PATTERN.match(text.strip())
    if not m:
        return None
    month = MONTHS.get(m.group(1).lower())
    if month is None:
        return None
    return f"20{m.group(2)}-{month:02d}"


def parse_count(text):
    """Return (value, problem). A blank is MISSING - never turned into 0."""
    value = text.strip()
    if value == "":
        return None, "missing"
    if value.upper() in PLACEHOLDER_VALUES:
        return None, f"placeholder '{value}'"
    if not re.fullmatch(r"\d+", value):
        return None, f"not a whole number >= 0: '{value}'"
    return int(value), None


def validate_row(row):
    """row is a dict of column -> raw text. Returns (record or None, problems)."""
    problems = []

    period = parse_period(row["periodname"])
    if period is None:
        problems.append(f"invalid reporting period '{row['periodname']}'")

    facility_id = row["orgunitid"].strip()
    if facility_id == "":
        problems.append("missing facility ID")
    elif not FACILITY_ID_PATTERN.match(facility_id):
        problems.append(f"invalid facility ID '{facility_id}'")

    name = row["orgunitname"].strip()
    if name == "" or name.upper() in PLACEHOLDER_VALUES:
        problems.append(f"invalid facility name '{name}'")

    counts = {}
    missing, bad = [], []
    for col in SERVICE_COLUMNS:
        value, problem = parse_count(row[col])
        if problem == "missing":
            missing.append(col)
        elif problem:
            bad.append(f"{col} {problem}")
        else:
            counts[col] = value
    if missing:
        problems.append("missing service value(s): " + ", ".join(missing))
    problems.extend("invalid service value: " + b for b in bad)

    if problems:
        return None, problems
    record = {
        "facility_id": facility_id,
        "period": period,
        "period_label": row["periodname"].strip(),
        "facility_name": name,
        **counts,
    }
    return record, []


# =============================================================================
# 4. IMPORT  -  read file, validate, then write everything in ONE transaction
# =============================================================================

class FileRejected(Exception):
    """The whole file is unusable (e.g. required columns missing)."""


def read_csv(path):
    """Read the file as TEXT ONLY (no type guessing, so leading zeros survive)."""
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        try:
            header = next(reader)
        except StopIteration:
            raise FileRejected("file is empty")
        rows = [(reader.line_num, raw) for raw in reader]

    columns = [h.strip().lower() for h in header]
    missing = [c for c in REQUIRED_COLUMNS if c not in columns]
    if missing:
        raise FileRejected("missing required column(s): " + ", ".join(missing))
    dupes = sorted({c for c in columns if columns.count(c) > 1})
    if dupes:
        raise FileRejected("duplicate column(s): " + ", ".join(dupes))
    return columns, rows


def check_file(path):
    """Validate every row. Returns (valid, rejected, rows_read).
    valid    = list of (line_no, record)
    rejected = list of (line_no, raw_dict, reason)"""
    columns, rows = read_csv(path)
    valid, rejected = [], []

    for line_no, raw in rows:
        raw_dict = dict(zip(columns, raw))
        if not any(v.strip() for v in raw):
            rejected.append((line_no, raw_dict, "empty row"))
            continue
        if len(raw) != len(columns):
            rejected.append((line_no, raw_dict,
                             f"expected {len(columns)} values, found {len(raw)}"))
            continue
        record, problems = validate_row(raw_dict)
        if problems:
            rejected.append((line_no, raw_dict, "; ".join(problems)))
        else:
            valid.append((line_no, record, raw_dict))

    # Duplicate keys INSIDE one file: the same facility ID + period more than once.
    by_key = {}
    for item in valid:
        rec = item[1]
        by_key.setdefault((rec["facility_id"], rec["period"]), []).append(item)

    kept = []
    for (fid, period), items in by_key.items():
        if len(items) == 1:
            kept.append(items[0])
            continue
        lines = ", ".join(str(i[0]) for i in items)
        fingerprints = {tuple(sorted(i[1].items())) for i in items}
        if len(fingerprints) == 1:
            # Exact copies: keep the first, reject the extra copies.
            kept.append(items[0])
            for line_no, _, raw_dict in items[1:]:
                rejected.append((line_no, raw_dict,
                                 f"exact duplicate of line {items[0][0]} in the same file"))
        else:
            # Same ID, different data: we cannot know which is right -> review all.
            for line_no, _, raw_dict in items:
                rejected.append((line_no, raw_dict,
                                 f"facility ID {fid} appears {len(items)} times for "
                                 f"{period} with different data (lines {lines}); "
                                 f"ambiguous - needs review"))

    kept.sort(key=lambda i: i[0])
    rejected.sort(key=lambda r: r[0])
    return [(ln, rec) for ln, rec, _ in kept], rejected, len(rows)


COMPARE_FIELDS = ["facility_name"] + SERVICE_COLUMNS


class SimulatedFailure(Exception):
    """Raised on purpose by --simulate-failure-after, to demonstrate rollback."""


def import_file(conn, path, reason=None, mode="monthly", fail_after=None):
    """Import one file. All-or-nothing: if anything fails, nothing is saved
    except a 'failed' receipt in import_batch.

    mode       'monthly' for a normal monthly file, 'correction' for a corrected file.
               Both are processed as a SET OF CHANGES: only keys present in the file
               are touched; every other stored record is left exactly as it is.
    fail_after testing only - stop with an error after this many records are written."""
    path = Path(path)
    source = path.name
    file_hash = sha256_of(path)
    started = now()
    reason = reason or f"re-import of {source}"

    try:
        valid, rejected, rows_read = check_file(path)
    except FileRejected as exc:
        return record_failed_batch(conn, source, file_hash, reason, started, str(exc), mode)

    counts = {"inserted": 0, "updated": 0, "unchanged": 0}
    try:
        with conn:  # BEGIN ... COMMIT, or ROLLBACK on any error
            cur = conn.execute(
                "INSERT INTO import_batch (source_file, mode, file_sha256, change_reason,"
                " started_at, status, rows_read) VALUES (?,?,?,?,?, 'in_progress', ?)",
                (source, mode, file_hash, reason, started, rows_read))
            batch_id = cur.lastrowid

            for written, (line_no, rec) in enumerate(valid, 1):
                outcome = upsert_record(conn, rec, batch_id, source, line_no, reason,
                                        log_inserts=(mode == "correction"))
                counts[outcome] += 1
                if fail_after is not None and written >= fail_after:
                    raise SimulatedFailure(f"simulated failure after {written} record(s) written")

            for line_no, raw_dict, why in rejected:
                conn.execute(
                    "INSERT INTO rejected_record (batch_id, source_file, source_row,"
                    " facility_id, period_label, raw_values, reason) VALUES (?,?,?,?,?,?,?)",
                    (batch_id, source, line_no, raw_dict.get("orgunitid"),
                     raw_dict.get("periodname"), json.dumps(raw_dict), why))

            conn.execute(
                "UPDATE import_batch SET status='completed', finished_at=?, inserted=?,"
                " updated=?, unchanged=?, rejected=? WHERE batch_id=?",
                (now(), counts["inserted"], counts["updated"], counts["unchanged"],
                 len(rejected), batch_id))
    except Exception as exc:  # the transaction has been rolled back
        return record_failed_batch(conn, source, file_hash, reason, started,
                                   f"rolled back: {exc}", mode)

    return dict(conn.execute("SELECT * FROM import_batch WHERE batch_id=?",
                             (batch_id,)).fetchone())


def upsert_record(conn, rec, batch_id, source, line_no, reason, log_inserts=False):
    """Insert a new record, update a changed one (logging old values),
    or leave an identical one untouched. Returns the outcome.
    log_inserts=True also writes new records to change_history (used for corrections)."""
    existing = conn.execute(
        "SELECT * FROM service_record WHERE facility_id=? AND period=?",
        (rec["facility_id"], rec["period"])).fetchone()
    ts = now()

    if existing is None:
        conn.execute(
            "INSERT INTO service_record (facility_id, period, period_label, facility_name,"
            " iud, ius, implanon, jadelle, depo, sayana, norist, source_file, source_row,"
            " batch_id, first_batch_id, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rec["facility_id"], rec["period"], rec["period_label"], rec["facility_name"],
             *[rec[c] for c in SERVICE_COLUMNS], source, line_no, batch_id, batch_id, ts))
        if log_inserts:
            conn.execute(
                "INSERT INTO change_history (facility_id, period, field, old_value, new_value,"
                " batch_id, source_file, source_row, reason, changed_at)"
                " VALUES (?,?,'(new record)',NULL,?,?,?,?,?,?)",
                (rec["facility_id"], rec["period"],
                 "total=" + str(sum(rec[c] for c in SERVICE_COLUMNS)),
                 batch_id, source, line_no, reason, ts))
        return "inserted"

    changed = [f for f in COMPARE_FIELDS if existing[f] != rec[f]]
    if not changed:
        return "unchanged"

    for field in changed:
        conn.execute(
            "INSERT INTO change_history (facility_id, period, field, old_value, new_value,"
            " batch_id, source_file, source_row, reason, changed_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (rec["facility_id"], rec["period"], field, str(existing[field]),
             str(rec[field]), batch_id, source, line_no, reason, ts))
    sets = ", ".join(f"{f}=?" for f in changed)
    conn.execute(
        f"UPDATE service_record SET {sets}, period_label=?, source_file=?, source_row=?,"
        f" batch_id=?, updated_at=? WHERE facility_id=? AND period=?",
        (*[rec[f] for f in changed], rec["period_label"], source, line_no, batch_id, ts,
         rec["facility_id"], rec["period"]))
    return "updated"


def record_failed_batch(conn, source, file_hash, reason, started, message, mode="monthly"):
    with conn:
        cur = conn.execute(
            "INSERT INTO import_batch (source_file, mode, file_sha256, change_reason, started_at,"
            " finished_at, status, error_message) VALUES (?,?,?,?,?,?, 'failed', ?)",
            (source, mode, file_hash, reason, started, now(), message))
    return dict(conn.execute("SELECT * FROM import_batch WHERE batch_id=?",
                             (cur.lastrowid,)).fetchone())


# =============================================================================
# 5. REPORTS
# =============================================================================

TOTAL_SQL = " + ".join(SERVICE_COLUMNS)

MONTHLY_SUMMARY_SQL = f"""
SELECT period,
       MIN(period_label)            AS period_label,
       COUNT(DISTINCT facility_id)  AS facilities,
       {", ".join(f"SUM({c}) AS {c}" for c in SERVICE_COLUMNS)},
       SUM({TOTAL_SQL})             AS total_services
FROM service_record
GROUP BY period
ORDER BY period
"""


def monthly_summary(conn):
    return [dict(r) for r in conn.execute(MONTHLY_SUMMARY_SQL)]


def print_table(rows, columns=None):
    if not rows:
        print("  (no rows)")
        return
    columns = columns or list(rows[0].keys())
    widths = {c: max(len(c), *(len(str(r[c])) for r in rows)) for c in columns}
    print("  " + "  ".join(c.rjust(widths[c]) for c in columns))
    for r in rows:
        print("  " + "  ".join(str(r[c]).rjust(widths[c]) for c in columns))


def print_batch(b):
    print(f"\n[batch {b['batch_id']}] {b['source_file']}  mode={b['mode']}  status={b['status']}")
    if b["mode"] == "correction":
        print(f"  reason    : {b['change_reason']}")
    if b["status"] == "failed":
        print(f"  ERROR: {b['error_message']}  (nothing from this file was saved)")
        return
    accepted = b["inserted"] + b["updated"] + b["unchanged"]
    print(f"  rows read : {b['rows_read']}")
    print(f"  accepted  : {accepted}  (new {b['inserted']}, updated {b['updated']},"
          f" unchanged {b['unchanged']})")
    print(f"  rejected  : {b['rejected']}")


def write_csv(path, rows, columns=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [dict(r) for r in rows]
    columns = columns or (list(rows[0].keys()) if rows else [])
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=columns)
        w.writeheader()
        w.writerows(rows)
    print(f"  wrote {path}  ({len(rows)} rows)")


def export_all(conn, out_dir):
    out = Path(out_dir)
    write_csv(out / "monthly_summary.csv", monthly_summary(conn))
    write_csv(out / "import_log.csv",
              conn.execute("SELECT * FROM import_batch ORDER BY batch_id"))
    # Review queue = rejections from the LATEST completed import of each file
    # (older batches stay in the database as history).
    latest = ("JOIN (SELECT source_file, MAX(batch_id) AS batch_id FROM import_batch"
              "      WHERE status='completed' GROUP BY source_file) latest"
              "  ON latest.batch_id = r.batch_id")
    write_csv(out / "rejected_records.csv", conn.execute(
        "SELECT r.reject_id, r.batch_id, r.source_file, r.source_row, r.facility_id,"
        f" r.period_label, r.reason, r.raw_values FROM rejected_record r {latest}"
        " ORDER BY r.batch_id, r.source_row"),
        ["reject_id", "batch_id", "source_file", "source_row", "facility_id",
         "period_label", "reason", "raw_values"])
    write_csv(out / "rejection_reasons_summary.csv", conn.execute(
        f"SELECT r.source_file, r.reason, COUNT(*) AS rows_rejected FROM rejected_record r"
        f" {latest} GROUP BY r.source_file, r.reason"
        " ORDER BY r.source_file, rows_rejected DESC"),
        ["source_file", "reason", "rows_rejected"])
    write_csv(out / "change_history.csv",
              conn.execute("SELECT * FROM change_history ORDER BY change_id"),
              ["change_id", "facility_id", "period", "field", "old_value", "new_value",
               "batch_id", "source_file", "source_row", "reason", "changed_at"])
    high = " OR ".join(f"{c} > {HIGH_VALUE_THRESHOLD}" for c in SERVICE_COLUMNS)
    write_csv(out / "high_value_flags.csv", conn.execute(
        f"SELECT facility_id, period, facility_name, {', '.join(SERVICE_COLUMNS)},"
        f" source_file, source_row FROM service_record WHERE {high}"
        f" ORDER BY period, facility_id"))


def trace(conn, facility_id, period=None):
    """Show everything known about one facility: stored values, where they came
    from, every change, and every rejected row."""
    q = "SELECT * FROM service_record WHERE facility_id=?"
    args = [facility_id]
    if period:
        q += " AND period=?"
        args.append(period)
    print(f"\nStored records for facility {facility_id}:")
    rows = [dict(r) for r in conn.execute(q + " ORDER BY period", args)]
    for r in rows:
        r["total"] = sum(r[c] for c in SERVICE_COLUMNS)
    print_table(rows, ["period", "facility_name", *SERVICE_COLUMNS, "total",
                       "source_file", "source_row", "batch_id"])

    print("\nChange history:")
    q = "SELECT * FROM change_history WHERE facility_id=?"
    print_table([dict(r) for r in conn.execute(q + (" AND period=?" if period else "")
                                                + " ORDER BY change_id", args)],
                ["changed_at", "period", "field", "old_value", "new_value",
                 "source_file", "source_row", "reason"])

    print("\nRejected rows with this facility ID:")
    print_table([dict(r) for r in conn.execute(
        "SELECT batch_id, source_file, source_row, period_label, reason"
        " FROM rejected_record WHERE facility_id=? ORDER BY batch_id, source_row",
        (facility_id,))])


# =============================================================================
# 6. COMMAND LINE
# =============================================================================

def main(argv=None):
    p = argparse.ArgumentParser(description="MSI Nigeria monthly service-data importer")
    p.add_argument("--db", default=str(DEFAULT_DB), help="SQLite database file")
    sub = p.add_subparsers(dest="command", required=True)

    pi = sub.add_parser("import", help="import one or more monthly CSV files")
    pi.add_argument("files", nargs="+")
    pi.add_argument("--reason", help="reason recorded for any changed values")

    pc = sub.add_parser("correct", help="apply a corrected file (a set of changes)")
    pc.add_argument("file")
    pc.add_argument("--reason", required=True,
                    help="why the correction was sent, e.g. 'Program officer correction 2025-11-28'")

    for sp in (pi, pc):
        sp.add_argument("--simulate-failure-after", type=int, metavar="N",
                        help="TESTING ONLY: stop with an error after N records are written, "
                             "to show that nothing is saved")

    sub.add_parser("summary", help="print the monthly summary")

    pe = sub.add_parser("export", help="write all reports to CSV")
    pe.add_argument("--out", default=str(DEFAULT_OUTPUT_DIR))

    pt = sub.add_parser("trace", help="show the full history of one facility")
    pt.add_argument("facility_id")
    pt.add_argument("period", nargs="?", help="optional, e.g. 2025-10")

    args = p.parse_args(argv)
    db_path = Path(args.db).resolve()
    conn = connect(db_path)
    print(f"Database: {db_path}")

    if args.command != "import":
        stored = conn.execute("SELECT COUNT(*) FROM service_record").fetchone()[0]
        if stored == 0:
            print("WARNING: this database has no records yet. Run the import command first, e.g.\n"
                  "  python msi_import.py import jul_revised.csv aug_revised.csv"
                  " sep_revised.csv oct_revised.csv")
            return 1

    if args.command in ("import", "correct"):
        files = args.files if args.command == "import" else [args.file]
        mode = "monthly" if args.command == "import" else "correction"
        failed = False
        for f in files:
            batch = import_file(conn, f, args.reason, mode=mode,
                                fail_after=args.simulate_failure_after)
            print_batch(batch)
            failed = failed or batch["status"] == "failed"
        print("\nMonthly summary (all data in the database):")
        print_table(monthly_summary(conn))
        return 1 if failed else 0
    if args.command == "summary":
        print_table(monthly_summary(conn))
    elif args.command == "export":
        export_all(conn, args.out)
    elif args.command == "trace":
        trace(conn, args.facility_id, args.period)
    return 0


if __name__ == "__main__":
    sys.exit(main())
