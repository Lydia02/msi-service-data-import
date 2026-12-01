# Test fixture: corrected October 2025 file

`oct_2025_correction_TEST.csv` is a **made-up test file** for Question 2. It pretends a program
officer sent a corrected version of `oct_revised.csv`. The original data files are not changed.

| Line | Facility | What it tests | Expected result |
|---|---|---|---|
| 2 | `5249` BO \| 21 Special Armor Brigade Medical Centre | **Existing record, one value changed:** Implanon 2 → 12 (everything else the same as in `oct_revised.csv`) | **Updated.** Old value 2, new value 12 and the reason are written to `change_history` |
| 3 | `0977` BE \| Comprehensive Health Centre Idekpa | **Additional valid record:** this facility reported in September but is missing from October | **Inserted** as a new October record, logged in `change_history` as `(new record)` |
| 4 | `2160` PL \| 563 Nigeria Airforce Hospital Jos | **Invalid record:** Depo = `-3` (negative) | **Rejected** with the reason. The October record already stored for 2160 is **left unchanged** |

Run it with:

```bash
python msi_import.py correct fixtures/oct_2025_correction_TEST.csv --reason "Program officer correction"
```

or run the full before/after demonstration (uses its own database, `q2_demo.db`):

```bash
python demo_correction.py
```
