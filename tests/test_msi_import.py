"""Automated checks for msi_import.py.  Run:  python -m unittest discover tests -v"""

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import msi_import as m  # noqa: E402

HEADER = "periodname,orgunitname,orgunitid,iud,ius,implanon,jadelle,depo,sayana,norist\n"


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.conn = m.connect(str(self.dir / "test.db"))

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def write(self, name, body, header=HEADER):
        path = self.dir / name
        path.write_text(header + body, encoding="utf-8")
        return path

    def count(self, table):
        return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    # ---- validation rules -------------------------------------------------
    def test_leading_zeros_preserved(self):
        f = self.write("a.csv", "Jul-25,AB | Clinic,0011,1,0,0,0,0,0,0\n")
        m.import_file(self.conn, f)
        fid = self.conn.execute("SELECT facility_id FROM service_record").fetchone()[0]
        self.assertEqual(fid, "0011")

    def test_sept_label_accepted(self):
        self.assertEqual(m.parse_period("Sept-25"), "2025-09")
        self.assertEqual(m.parse_period("Jul-25"), "2025-07")
        self.assertIsNone(m.parse_period("Julyy-25"))
        self.assertIsNone(m.parse_period("2025-07"))

    def test_blank_is_rejected_not_zero(self):
        f = self.write("a.csv", "Jul-25,AB | Clinic,1234,,,1,1,1,1,1\n")
        b = m.import_file(self.conn, f)
        self.assertEqual((b["inserted"], b["rejected"]), (0, 1))
        reason = self.conn.execute("SELECT reason FROM rejected_record").fetchone()[0]
        self.assertIn("missing service value(s): iud, ius", reason)

    def test_bad_values_rejected(self):
        body = ("Jul-25,AB | A,1001,-1,0,0,0,0,0,0\n"     # negative
                "Jul-25,AB | B,1002,1.5,0,0,0,0,0,0\n"    # decimal
                "Jul-25,AB | C,1003,abc,0,0,0,0,0,0\n"    # text
                "Xyz-25,AB | D,1004,1,0,0,0,0,0,0\n"      # bad period
                "Jul-25,#N/A,#N/A,0,0,0,0,0,0,0\n"        # placeholder id
                "Jul-25,AB | F,1006,1,0,0,0,0,0\n")       # too few values
        b = m.import_file(self.conn, self.write("a.csv", body))
        self.assertEqual((b["inserted"], b["rejected"]), (0, 6))

    def test_missing_column_fails_whole_file(self):
        f = self.write("a.csv", "Jul-25,AB | A,1001,1,0,0,0,0,0\n",
                       header="periodname,orgunitname,orgunitid,iud,ius,implanon,jadelle,depo,sayana\n")
        b = m.import_file(self.conn, f)
        self.assertEqual(b["status"], "failed")
        self.assertIn("norist", b["error_message"])
        self.assertEqual(self.count("service_record"), 0)

    # ---- duplicate handling -----------------------------------------------
    def test_conflicting_duplicate_ids_rejected(self):
        body = ("Sept-25,EB | One,7487,0,0,5,0,0,1,2\n"
                "Sept-25,KN | Two,7487,18,0,20,5,0,0,0\n")
        b = m.import_file(self.conn, self.write("a.csv", body))
        self.assertEqual((b["inserted"], b["rejected"]), (0, 2))

    def test_exact_duplicate_rows_keep_one(self):
        body = "Jul-25,AB | A,1001,1,0,0,0,0,0,0\n" * 2
        b = m.import_file(self.conn, self.write("a.csv", body))
        self.assertEqual((b["inserted"], b["rejected"]), (1, 1))

    def test_reimport_creates_no_duplicates(self):
        f = self.write("a.csv", "Jul-25,AB | A,1001,1,0,0,0,0,0,0\n")
        m.import_file(self.conn, f)
        b = m.import_file(self.conn, f)
        self.assertEqual((b["inserted"], b["unchanged"]), (0, 1))
        self.assertEqual(self.count("service_record"), 1)

    def test_changed_value_updates_and_keeps_history(self):
        m.import_file(self.conn, self.write("a.csv", "Jul-25,AB | A,1001,1,0,0,0,0,0,0\n"))
        b = m.import_file(self.conn, self.write("b.csv", "Jul-25,AB | A,1001,7,0,0,0,0,0,0\n"),
                          reason="facility re-count")
        self.assertEqual(b["updated"], 1)
        h = self.conn.execute("SELECT field, old_value, new_value, reason "
                              "FROM change_history").fetchone()
        self.assertEqual(tuple(h), ("iud", "1", "7", "facility re-count"))

    # ---- corrections (Question 2) -------------------------------------------
    def load_october(self):
        body = ("Oct-25,BO | A,5249,1,0,2,0,5,1,5\n"
                "Oct-25,PL | B,2160,10,0,3,1,3,0,1\n")
        m.import_file(self.conn, self.write("oct.csv", body))

    def correction_file(self):
        return self.write("fix.csv",
                          "Oct-25,BO | A,5249,1,0,12,0,5,1,5\n"      # changed value
                          "Oct-25,BE | C,0977,0,0,10,4,2,0,3\n"      # new record
                          "Oct-25,PL | B,2160,10,0,3,1,-3,0,1\n")    # invalid

    def stored(self, fid):
        return self.conn.execute("SELECT * FROM service_record WHERE facility_id=?",
                                 (fid,)).fetchone()

    def test_correction_updates_inserts_rejects(self):
        self.load_october()
        b = m.import_file(self.conn, self.correction_file(), "officer fix", mode="correction")
        self.assertEqual((b["updated"], b["inserted"], b["rejected"]), (1, 1, 1))
        self.assertEqual(self.stored("5249")["implanon"], 12)
        self.assertEqual(self.stored("0977")["implanon"], 10)
        self.assertEqual(self.stored("2160")["depo"], 3)          # invalid row did not touch it
        fields = [r[0] for r in self.conn.execute("SELECT field FROM change_history")]
        self.assertEqual(sorted(fields), ["(new record)", "implanon"])

    def test_failure_partway_saves_nothing(self):
        self.load_october()
        b = m.import_file(self.conn, self.correction_file(), "officer fix",
                          mode="correction", fail_after=2)
        self.assertEqual(b["status"], "failed")
        self.assertEqual(self.stored("5249")["implanon"], 2)       # update rolled back
        self.assertIsNone(self.stored("0977"))                     # insert rolled back
        self.assertEqual(self.count("change_history"), 0)
        self.assertEqual(self.count("rejected_record"), 0)

    def test_correction_resubmitted_changes_nothing(self):
        self.load_october()
        f = self.correction_file()
        m.import_file(self.conn, f, "officer fix", mode="correction")
        b = m.import_file(self.conn, f, "officer fix", mode="correction")
        self.assertEqual((b["inserted"], b["updated"], b["unchanged"]), (0, 0, 2))
        self.assertEqual(self.count("change_history"), 2)          # no new history rows

    def test_summary_totals(self):
        body = ("Jul-25,AB | A,1001,1,2,3,4,5,6,7\n"
                "Jul-25,AB | B,1002,0,0,0,0,0,0,0\n")
        m.import_file(self.conn, self.write("a.csv", body))
        s = m.monthly_summary(self.conn)[0]
        self.assertEqual((s["facilities"], s["total_services"]), (2, 28))


if __name__ == "__main__":
    unittest.main()
