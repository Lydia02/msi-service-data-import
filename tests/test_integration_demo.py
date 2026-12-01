"""Question 3: failure-and-retry tests for the mock paginated integration.
Run:  python -m unittest discover tests -v"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "integration_demo"))
from mock_api import MockPaginatedAPI  # noqa: E402
import loaders as L                    # noqa: E402


def rows(conn, table):
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


class IntegrationRetryTests(unittest.TestCase):

    def new_conn(self):
        conn = L.new_connection()
        self.addCleanup(conn.close)   # always close, even if the test fails
        return conn

    def test_faulty_loader_reproduces_incident(self):
        """Timeout on page 2 -> 1,300 rows and a misleading 'Success'."""
        api = MockPaginatedAPI(total=800, page_size=500, timeouts={2: 1})
        conn = self.new_conn()
        self.assertEqual(L.naive_import(api, conn), "Success")
        self.assertEqual(rows(conn, "naive_records"), 1300)

    def test_quarantine_keeps_one_copy_of_every_record(self):
        api = MockPaginatedAPI(total=800, page_size=500, timeouts={2: 1})
        conn = self.new_conn()
        L.naive_import(api, conn)
        result = L.find_and_quarantine_duplicates(conn)
        self.assertEqual(result["moved_to_quarantine"], 500)
        self.assertEqual(rows(conn, "naive_records"), 800)
        self.assertEqual(rows(conn, "quarantine"), 500)          # moved, not deleted
        distinct = conn.execute("SELECT COUNT(DISTINCT source_id) FROM naive_records").fetchone()[0]
        self.assertEqual(distinct, 800)                          # no legitimate record lost

    def test_differing_copy_is_flagged_not_moved(self):
        api = MockPaginatedAPI(total=800, page_size=500, timeouts={2: 1})
        conn = self.new_conn()
        L.naive_import(api, conn)
        conn.execute("UPDATE naive_records SET payload='changed' WHERE row_id=(SELECT MAX(row_id) "
                     "FROM naive_records WHERE source_id='REC-0001')")
        result = L.find_and_quarantine_duplicates(conn)
        self.assertEqual(result["flagged_for_review"], ["REC-0001"])
        self.assertEqual(result["moved_to_quarantine"], 499)

    def test_fixed_loader_retry_resumes_without_duplicates(self):
        api = MockPaginatedAPI(total=800, page_size=500, timeouts={2: 1})
        conn = self.new_conn()
        run = L.safe_import(api, conn, run_id="r1")
        self.assertEqual(run["status"], "COMPLETE")
        self.assertEqual(rows(conn, "records"), 800)
        self.assertEqual([p for p, _ in api.calls].count(1), 1)  # page 1 fetched only once

    def test_fixed_loader_reports_incomplete_then_resumes(self):
        api = MockPaginatedAPI(total=800, page_size=500, timeouts={2: 5})
        conn = self.new_conn()
        run = L.safe_import(api, conn, run_id="r2")
        self.assertEqual(run["status"], "INCOMPLETE")            # not a false 'Success'
        self.assertEqual(run["rows_for_run"], 500)
        api.timeouts = {}
        run = L.safe_import(api, conn, run_id="r2")
        self.assertEqual(run["status"], "COMPLETE")
        self.assertEqual(rows(conn, "records"), 800)

    def test_fixed_loader_rerun_is_idempotent(self):
        conn = self.new_conn()
        L.safe_import(MockPaginatedAPI(total=800, page_size=500), conn, run_id="r3")
        run = L.safe_import(MockPaginatedAPI(total=800, page_size=500), conn, run_id="r4")
        self.assertEqual(run["status"], "COMPLETE")
        self.assertEqual(rows(conn, "records"), 800)


if __name__ == "__main__":
    unittest.main()
