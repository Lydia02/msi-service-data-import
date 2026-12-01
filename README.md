# MSI Nigeria – Monthly Service-Data Import Prototype

A command-line tool that imports the monthly facility service-delivery CSVs into a
local SQLite database, validates every row, keeps invalid rows aside for review,
prevents duplicates on re-import, and produces monthly and import summaries.

## Requirements
- Python 3.9 or newer. **No third-party packages** (uses only `csv`, `sqlite3`,
  `argparse`, `hashlib`, `json`, `re` from the standard library).
- No network access, credentials or live MSI systems are used.

## Data files (not included in this repository)
The four source files belong to MSI Nigeria and are **not published here**. To run the
program, copy them into this folder first:
`jul_revised.csv`, `aug_revised.csv`, `sep_revised.csv`, `oct_revised.csv`.
The database (`msi.db`) and reports (`output/`) are created when you run it.

The automated tests do **not** need the data files: they create their own small test files.

## Screenshots
| | |
|---|---|
| First import (all records new) | [docs/screenshots/01_first_import.png](docs/screenshots/01_first_import.png) |
| Same files imported again (no duplicates) | [docs/screenshots/02_reimport_no_duplicates.png](docs/screenshots/02_reimport_no_duplicates.png) |
| Tracing facility `0011` (leading zeros kept) | [docs/screenshots/03_trace_0011.png](docs/screenshots/03_trace_0011.png) |

## Run instructions
```bash
# 1. Import the four files (creates msi.db on first run)
python msi_import.py import jul_revised.csv aug_revised.csv sep_revised.csv oct_revised.csv

# 2. Print the monthly summary
python msi_import.py summary

# 3. Write all reports to ./output/
python msi_import.py export

# 4. Trace one facility (all months, or one month)
python msi_import.py trace 0011
python msi_import.py trace 5249 2025-10

# 5. Run the automated tests
python -m unittest discover tests -v
```
To start again from scratch, delete `msi.db`. Use `--db other.db` to work on a separate database.

## Files
| File | Purpose |
|---|---|
| `msi_import.py` | The whole program (rules at the top, then database, validation, import, reports, CLI) |
| `tests/test_msi_import.py` | Automated tests of the validation and duplicate rules |
| `msi.db` | Persistent data store (generated) |
| `output/monthly_summary.csv` | Services by method + distinct facilities, per month |
| `output/import_log.csv` | One row per import: new / updated / unchanged / rejected |
| `output/rejected_records.csv` | Review queue: every invalid row, its file, line number and reason |
| `output/rejection_reasons_summary.csv` | Rejections counted by file and reason |
| `output/change_history.csv` | Audit trail of every changed value (old, new, reason, source) |
| `output/high_value_flags.csv` | Accepted values above 500, listed for a human to check |

The original CSV files are only ever **read**, never written.

## Database tables
| Table | Holds |
|---|---|
| `service_record` | Valid records. Primary key **(facility_id, period)** |
| `rejected_record` | Invalid rows as received (JSON), with file, line and reason |
| `import_batch` | A receipt for every import attempt, with file checksum and counts |
| `change_history` | Field-level changes: old value, new value, reason, source file/line |

## Record key and duplicate rules
**Record key = facility ID + reporting period** (e.g. `0011` + `2025-07`).
One facility reports once per month, so this pair should be unique.

| Situation | What happens |
|---|---|
| Key not in the database | **Inserted** (new) |
| Key exists, all values identical | **Unchanged** – nothing is written; this is why re-importing the same file creates no duplicates |
| Key exists, a value differs | **Updated** – old and new value, reason, source file and line are written to `change_history` |
| Same key twice in one file, identical rows | First row kept, extra copies **rejected** as "exact duplicate" |
| Same key twice in one file, different data | **All** copies rejected as "ambiguous" – the tool does not guess which is right |

Each file is imported in **one database transaction**: if anything fails partway, everything
from that file is rolled back and the batch is logged as `failed`.

## Validation rules
| Check | Rule | If it fails |
|---|---|---|
| Required columns | All 10 columns present (case/spacing ignored), no duplicate column names | Whole file rejected, nothing saved |
| Row shape | Exactly one value per column; not an empty line | Row rejected |
| Reporting period | `Mon-YY` (3-letter month, or `Sept`), stored as `YYYY-MM` | Row rejected |
| Facility ID | Digits only, **kept as text** so leading zeros survive | Row rejected |
| Facility name | Not blank, not a placeholder such as `#N/A` | Row rejected |
| Service values | Whole number ≥ 0. **Blank is "missing", never treated as 0** | Row rejected |
| High values | Any service value > 500 | Accepted, but listed in `high_value_flags.csv` |

All rules are constants at the top of `msi_import.py` (section 1) so they are easy to change.

## Assumptions
1. The reporting period comes from the `periodname` column, not from the file name.
2. `Sept-25` is a valid label for September 2025.
3. Zero is a real reported value; a blank is missing. Rows with any missing service value are
   rejected whole rather than partially loaded, so every stored total is complete.
4. A facility ID used by two different facilities in the same month (7487 and 4866 in Sep/Oct)
   is a source-data error; both rows go for review rather than the tool picking one.
5. Different spellings of the same facility name across months (e.g. "Bagujan HP" /
   "Bagujan Health Post") are not errors; the ID identifies the facility.
6. Total recorded services = iud + ius + implanon + jadelle + depo + sayana + norist. These are
   service counts, not unique clients.

## Results on the supplied files
| Month | Rows read | Accepted | Rejected | Distinct facilities | Total services |
|---|---|---|---|---|---|
| Jul-25 | 2,823 | 2,823 | 0 | 2,823 | 234,713 |
| Aug-25 | 3,772 | 3,767 | 5 | 3,767 | 279,022 |
| Sept-25 | 4,396 | 4,309 | 87 | 4,309 | 325,969 |
| Oct-25 | 4,875 | 4,777 | 98 | 4,777 | 398,367 |

Re-importing all four files gives 0 new, 0 updated, 15,676 unchanged and the same totals.

## Corrected submissions (Question 2)
A corrected file is applied with its own command, which **requires a reason**:
```bash
python msi_import.py correct fixtures/oct_2025_correction_TEST.csv --reason "Program officer correction"
```
- It is processed as a **set of changes**, not a complete replacement: only the keys in the
  file are touched; every other stored record stays as it is. A correction cannot delete a record.
- Changed values: old value, new value, reason, batch, file and line go to `change_history`.
  New records added by a correction are logged there too, as `(new record)`.
- Invalid rows are rejected as usual, and the record already stored for that key is not touched.
- The whole file is one transaction: a failure partway saves nothing (try `--simulate-failure-after 2`).
- Submitting the same correction again gives 0 new, 0 updated, all unchanged.

`python demo_correction.py` runs the full story on a separate database (`q2_demo.db`) and prints
before/after counts and totals. See [fixtures/README.md](fixtures/README.md) for the test file.

| Step | Oct records | Oct total services | All services | History rows |
|---|---|---|---|---|
| Before correction | 4,777 | 398,367 | 1,238,071 | 0 |
| After a simulated failure | 4,777 | 398,367 | 1,238,071 | 0 |
| After correction | 4,778 | 398,396 | 1,238,100 | 2 |
| After resubmitting it | 4,778 | 398,396 | 1,238,100 | 2 |

## Integration failure and retry (Question 3)
`integration_demo/` is a small, self-contained mock of a paginated API import (no live system):

| File | Purpose |
|---|---|
| `mock_api.py` | Fake API: 800 records, 500 per page, can time out on chosen pages |
| `loaders.py` | `naive_import` (reproduces the incident), `find_and_quarantine_duplicates` (recovery), `safe_import` (the fix) |
| `demo_incident.py` | Runs the incident, the recovery and the fix, and prints the evidence |
| `../tests/test_integration_demo.py` | Six failure-and-retry tests |

```bash
python integration_demo/demo_incident.py
```

| Scenario | Rows stored | Status reported |
|---|---|---|
| Faulty loader, page 2 times out once | 1,300 (500 duplicates of page 1) | "Success" (wrong) |
| After quarantining duplicates | 800 (500 moved to quarantine, not deleted) | n/a |
| Fixed loader, same timeout | 800 (page 1 fetched once, retry resumes at page 2) | COMPLETE |
| Fixed loader, page 2 keeps failing | 500, checkpoint at page 1 | INCOMPLETE, then COMPLETE after resuming |
| Fixed loader run again | 800 | COMPLETE (idempotent) |

The fix: a unique key on the source record ID with upsert, a checkpoint saved in the same
transaction as each page, limited retries, and a final reconciliation (pages committed, rows
written vs source total, no duplicate keys) before a run may be reported as COMPLETE.

## Implemented vs proposed
**Implemented:** everything above.

**Proposed improvements (not built):**
- A facility master list so IDs, names and states can be checked against a reference.
- A way for reviewers to mark a rejected row as fixed and re-submit it.
- Configurable rules in a separate file instead of constants in code.
- Checks that compare a facility against its own previous months to spot unusual jumps.
