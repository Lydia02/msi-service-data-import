"""
Question 4: the five required behaviours, plus one risk found in the supplied files.

These tests run against the REAL supplied CSV files (skipped if the files are not in the
project folder). Every check records its expected and actual value; the results table is
written to output/q4_test_report.csv when the tests finish.

Run:  python -m unittest tests.test_required_behaviours -v
"""

import csv
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import msi_import as m  # noqa: E402

FILES = ["jul_revised.csv", "aug_revised.csv", "sep_revised.csv", "oct_revised.csv"]
FIXTURE = ROOT / "fixtures" / "oct_2025_correction_TEST.csv"
HAVE_DATA = all((ROOT / f).exists() for f in FILES)
TOTAL = " + ".join(m.SERVICE_COLUMNS)

REPORT = []   # (number, behaviour, check, expected, actual, result)


def check(test, number, behaviour, what, expected, actual):
    """Record expected vs actual for the report, then assert."""
    REPORT.append((number, behaviour, what, str(expected), str(actual),
                   "PASS" if expected == actual else "FAIL"))
    test.assertEqual(actual, expected, what)


def tearDownModule():
    if not REPORT:
        return
    out = ROOT / "output"
    out.mkdir(exist_ok=True)
    with open(out / "q4_test_report.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["test", "behaviour", "check", "expected", "actual", "result"])
        w.writerows(sorted(REPORT, key=lambda r: r[0]))


def one(conn, sql, *args):
    return conn.execute(sql, args).fetchone()[0]


def month_totals(conn):
    return {r[0]: (r[1], r[2]) for r in conn.execute(
        f"SELECT period, COUNT(*), SUM({TOTAL}) FROM service_record GROUP BY period")}


@unittest.skipUnless(HAVE_DATA, "supplied CSV files not present")
class RequiredBehaviours(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.conn = m.connect(str(Path(self.tmp) / "t.db"))

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def import_all(self):
        return [m.import_file(self.conn, ROOT / f) for f in FILES]

    # ------------------------------------------------------------------ 1
    def test_1_leading_zeros_preserved(self):
        B = "Leading zeros in facility IDs are preserved"
        with open(ROOT / "jul_revised.csv", newline="", encoding="utf-8-sig") as fh:
            source_ids = {r["orgunitid"] for r in csv.DictReader(fh)}
        source_zero = {i for i in source_ids if i.startswith("0")}
        m.import_file(self.conn, ROOT / "jul_revised.csv")
        stored_zero = {r[0] for r in self.conn.execute(
            "SELECT facility_id FROM service_record WHERE period='2025-07' AND facility_id LIKE '0%'")}
        check(self, 1, B, "Jul IDs starting with 0: count stored", len(source_zero), len(stored_zero))
        check(self, 1, B, "Jul IDs starting with 0: same IDs as source", True, stored_zero == source_zero)
        check(self, 1, B, "ID 0011 stored as text '0011'", "0011",
              one(self.conn, "SELECT facility_id FROM service_record WHERE facility_id='0011' AND period='2025-07'"))
        check(self, 1, B, "No ID '11' created by number conversion", 0,
              one(self.conn, "SELECT COUNT(*) FROM service_record WHERE facility_id='11'"))

    # ------------------------------------------------------------------ 2
    def test_2_reimport_changes_nothing(self):
        B = "Re-importing the same file does not change stored counts or totals"
        self.import_all()
        before = month_totals(self.conn)
        batches = self.import_all()
        after = month_totals(self.conn)
        check(self, 2, B, "Records and total services per month unchanged", before, after)
        check(self, 2, B, "Re-import: new records", 0, sum(b["inserted"] for b in batches))
        check(self, 2, B, "Re-import: updated records", 0, sum(b["updated"] for b in batches))
        check(self, 2, B, "Re-import: unchanged records", 15676, sum(b["unchanged"] for b in batches))
        check(self, 2, B, "Change history rows after re-import", 0, one(self.conn, "SELECT COUNT(*) FROM change_history"))

    # ------------------------------------------------------------------ 3
    def test_3_invalid_records_follow_rules(self):
        B = "Invalid records are handled according to the documented rules"
        batches = {b["source_file"]: b for b in self.import_all()}
        check(self, 3, B, "Rows rejected per file (Jul, Aug, Sep, Oct)", [0, 5, 87, 98],
              [batches[f]["rejected"] for f in FILES])
        check(self, 3, B, "Aug: '#N/A' rows rejected with ID and name reason", 5, one(self.conn,
              "SELECT COUNT(*) FROM rejected_record WHERE source_file='aug_revised.csv' "
              "AND reason LIKE 'invalid facility ID ''#N/A''; invalid facility name%'"))
        check(self, 3, B, "Sep+Oct: rows with blank IUD/IUS rejected as missing", 174, one(self.conn,
              "SELECT COUNT(*) FROM rejected_record WHERE reason='missing service value(s): iud, ius'"))
        # Blank must never become zero: facilities rejected for blanks must not be stored for that month.
        check(self, 3, B, "Blank values stored as 0 (should be none)", 0, one(self.conn,
              "SELECT COUNT(*) FROM rejected_record r JOIN service_record s "
              "ON s.facility_id = r.facility_id AND s.period_label = r.period_label "
              "WHERE r.reason LIKE 'missing service value%'"))
        check(self, 3, B, "Every rejected row has file, line and reason", 0, one(self.conn,
              "SELECT COUNT(*) FROM rejected_record WHERE source_file IS NULL OR source_row IS NULL "
              "OR reason IS NULL OR reason = ''"))
        check(self, 3, B, "No '#N/A' facility stored", 0,
              one(self.conn, "SELECT COUNT(*) FROM service_record WHERE facility_id='#N/A'"))

    # ------------------------------------------------------------------ 4
    def test_4_correction_follows_update_and_audit_rules(self):
        B = "A corrected record follows the update and audit rules"
        m.import_file(self.conn, ROOT / "oct_revised.csv")
        b = m.import_file(self.conn, FIXTURE, "Program officer correction", mode="correction")
        check(self, 4, B, "Correction batch: new / updated / rejected", (1, 1, 1),
              (b["inserted"], b["updated"], b["rejected"]))
        check(self, 4, B, "5249 Oct Implanon after correction", 12, one(self.conn,
              "SELECT implanon FROM service_record WHERE facility_id='5249' AND period='2025-10'"))
        hist = self.conn.execute("SELECT old_value, new_value, reason, source_file, source_row FROM change_history "
                                 "WHERE facility_id='5249' AND field='implanon'").fetchone()
        check(self, 4, B, "Audit row: old, new, reason, file, line",
              ("2", "12", "Program officer correction", FIXTURE.name, 2), tuple(hist))
        check(self, 4, B, "0977 added for Oct and logged as (new record)", (1, 1), (
            one(self.conn, "SELECT COUNT(*) FROM service_record WHERE facility_id='0977' AND period='2025-10'"),
            one(self.conn, "SELECT COUNT(*) FROM change_history WHERE facility_id='0977' AND field='(new record)'")))
        check(self, 4, B, "2160 invalid correction rejected; stored Depo unchanged", 3, one(self.conn,
              "SELECT depo FROM service_record WHERE facility_id='2160' AND period='2025-10'"))
        check(self, 4, B, "Other Oct records untouched (4,777 - 1 corrected = 4,776)", 4776, one(self.conn,
              "SELECT COUNT(*) FROM service_record WHERE period='2025-10' AND batch_id <> ?", b["batch_id"]))

    # ------------------------------------------------------------------ 5
    def test_5_failure_and_retry_leave_no_duplicates(self):
        B = "A simulated failure and retry do not create duplicate or inconsistent data"
        m.import_file(self.conn, ROOT / "oct_revised.csv")
        state = lambda: (one(self.conn, "SELECT COUNT(*) FROM service_record"),
                         one(self.conn, f"SELECT SUM({TOTAL}) FROM service_record"),
                         one(self.conn, "SELECT COUNT(*) FROM change_history"))
        before = state()
        failed = m.import_file(self.conn, FIXTURE, "fix", mode="correction", fail_after=2)
        check(self, 5, B, "Failed attempt status", "failed", failed["status"])
        check(self, 5, B, "After failure: records, total, history unchanged", before, state())
        m.import_file(self.conn, FIXTURE, "fix", mode="correction")       # retry
        m.import_file(self.conn, FIXTURE, "fix", mode="correction")       # retry again
        check(self, 5, B, "After retries: records, total, history", (4778, 398396, 2), state())
        check(self, 5, B, "Duplicate keys in the database", 0, one(self.conn,
              "SELECT COUNT(*) FROM (SELECT facility_id, period FROM service_record "
              "GROUP BY facility_id, period HAVING COUNT(*) > 1)"))

    # ------------------------------------------------------------------ 6
    def test_6_risk_shared_facility_ids(self):
        B = "Risk found in the files: one facility ID used by two different facilities"
        self.import_all()
        rows = self.conn.execute(
            "SELECT facility_id, period_label, COUNT(*) FROM rejected_record "
            "WHERE reason LIKE '%ambiguous - needs review' GROUP BY facility_id, period_label "
            "ORDER BY period_label, facility_id").fetchall()
        check(self, 6, B, "Ambiguous rows rejected (ID, month, rows)",
              [("4866", "Oct-25", 2), ("7487", "Oct-25", 2), ("7487", "Sept-25", 2)], [tuple(r) for r in rows])
        check(self, 6, B, "7487 / 4866 stored for the affected months (should be none)", 0, one(self.conn,
              "SELECT COUNT(*) FROM service_record WHERE (facility_id='7487' AND period IN ('2025-09','2025-10')) "
              "OR (facility_id='4866' AND period='2025-10')"))
        check(self, 6, B, "7487 still stored for Aug (only one facility that month)", 1, one(self.conn,
              "SELECT COUNT(*) FROM service_record WHERE facility_id='7487' AND period='2025-08'"))


if __name__ == "__main__":
    unittest.main()
