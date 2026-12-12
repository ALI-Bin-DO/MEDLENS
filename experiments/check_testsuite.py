"""Sanity checks for the evaluation itself (run before any experiment):

1. Every reference query matches itself on both databases (strict and relaxed).
2. Mutation test: wrong queries that return the reference values on the original data by
   coincidence (wrong column, wrong date, missing DISTINCT, INNER instead of LEFT JOIN) must be
   caught by the perturbed test-suite database (medlens_ts).
3. Relaxed comparison unit cases.

    python -m experiments.check_testsuite
"""

import json
from pathlib import Path
from types import SimpleNamespace

from evaluation.run_dev_eval import compare
from experiments.common import TS_DATABASE, reference_time, run_settings
from experiments.compare import compare_relaxed, values_equal

ROOT = Path(__file__).resolve().parent.parent

# (item id, wrong query that is right on the original data only by coincidence, what is wrong)
MUTANTS = [
    ("t062", "SELECT SUM(cost) FROM treatments WHERE treatment_date >= '2023-12-01' AND treatment_date < '2024-01-01'",
     "treatment cost and date instead of bill amount and bill date"),
    ("t047", "SELECT SUM(b.amount) FROM billing b JOIN treatments t ON b.treatment_id = t.treatment_id WHERE t.treatment_date >= '2023-01-01' AND t.treatment_date < '2023-04-01'",
     "filters on treatment date instead of bill date"),
    ("t060", "SELECT SUM(t.cost) FROM billing b JOIN treatments t ON b.treatment_id = t.treatment_id WHERE b.payment_status = 'Paid' AND b.bill_date >= '2023-07-01' AND b.bill_date < '2024-01-01'",
     "sums treatment cost instead of billed amount"),
    ("t097", "SELECT treatment_type FROM treatments GROUP BY treatment_type HAVING SUM(cost) > 110000",
     "treatment cost instead of billed amount"),
    ("t094", "SELECT COUNT(*) FROM treatments t JOIN appointments a ON t.appointment_id = a.appointment_id JOIN doctors d ON a.doctor_id = d.doctor_id WHERE t.treatment_type = 'Physiotherapy' AND d.hospital_branch = 'Westside Clinic'",
     "counts treatment rows instead of distinct patients"),
    ("t099", "SELECT COUNT(DISTINCT a.appointment_id) FROM billing b JOIN treatments t ON b.treatment_id = t.treatment_id JOIN appointments a ON t.appointment_id = a.appointment_id WHERE a.status = 'Cancelled'",
     "counts appointments instead of bills"),
    ("t109", "SELECT d.doctor_id, COUNT(a.appointment_id) FROM doctors d JOIN appointments a ON a.doctor_id = d.doctor_id AND a.reason_for_visit = 'Therapy' GROUP BY d.doctor_id",
     "INNER JOIN drops doctors with zero"),
    ("t111", "SELECT d.hospital_branch, COUNT(*) FROM doctors d JOIN appointments a ON a.doctor_id = d.doctor_id WHERE a.status = 'No-show' GROUP BY d.hospital_branch",
     "COUNT(*) with INNER JOIN instead of LEFT JOIN"),
    ("t073", "SELECT a.patient_id, SUM(b.amount) FROM billing b JOIN treatments t ON b.treatment_id = t.treatment_id JOIN appointments a ON t.appointment_id = a.appointment_id WHERE b.payment_status = 'Pending' GROUP BY a.patient_id HAVING SUM(b.amount) > 8000",
     "appointment patient instead of billed patient"),
    ("t046", "SELECT COUNT(*) FROM appointments WHERE appointment_date >= '2023-04-01' AND appointment_date < '2023-05-01'",
     "appointment dates instead of treatment dates"),
    ("t087", "SELECT d.specialization, AVG(b.amount) FROM billing b JOIN treatments t ON b.treatment_id = t.treatment_id JOIN appointments a ON t.appointment_id = a.appointment_id JOIN doctors d ON a.doctor_id = d.doctor_id GROUP BY d.specialization",
     "billed amount instead of treatment cost"),
    ("t082", "SELECT t.treatment_type, COUNT(DISTINCT a.appointment_id) FROM treatments t JOIN appointments a ON t.appointment_id = a.appointment_id WHERE a.reason_for_visit = 'Emergency' GROUP BY t.treatment_type",
     "counts appointments instead of treatments"),
]


def main() -> None:
    from backend.app.repositories.mysql_repository import MySQLRepository

    items = {i["id"]: i for i in json.loads((ROOT / "evaluation/test_set_v2.json").read_text())["items"]}
    main_db = MySQLRepository(run_settings(), reference_time=reference_time())
    ts_db = MySQLRepository(run_settings(database=TS_DATABASE), reference_time=reference_time())

    bad = 0
    for item in items.values():
        if not item["reference_sql"]:
            continue
        for db in (main_db, ts_db):
            r = db.execute(item["reference_sql"])
            if compare(r, r, item["order_matters"])[0] != "match" or compare_relaxed(r, r, item["order_matters"])[0] != "match":
                bad += 1
                print("self-match failed", item["id"])
    print(f"1. reference self-match: {'OK' if not bad else f'{bad} FAILED'}")

    caught = 0
    for iid, sql, why in MUTANTS:
        item = items[iid]
        ref_m, ref_t = main_db.execute(item["reference_sql"]), ts_db.execute(item["reference_sql"])
        ex = compare_relaxed(main_db.execute(sql), ref_m, item["order_matters"])[0].startswith("match")
        ts = compare_relaxed(ts_db.execute(sql), ref_t, item["order_matters"])[0].startswith("match")
        caught += ex and not ts
        print(f"   {iid}: original {'match' if ex else 'MISMATCH'} / test-suite {'match' if ts else 'mismatch'}  ({why})")
    print(f"2. mutants right on original but caught by test suite: {caught}/{len(MUTANTS)}")

    cases = [("2752.51", "2752.508182", True), ("24.3", "24.3333", True), ("2752.6", "2752.508", False),
             (5, "5", True), (5, "5.0000", True), ("P001", "P001", True), ("P001", "P002", False),
             (None, None, True), (None, 0, False), ("2023-07", "2023-07", True), (3, 4, False),
             ("100.00", "100", True), ("33.33", "33.3333", True), ("33.34", "33.3333", False)]
    fails = [(a, b) for a, b, want in cases if values_equal(a, b) != want]
    print(f"3. relaxed value cases: {'OK' if not fails else f'FAILED {fails}'}")
    r = SimpleNamespace(truncated=False, columns=["a", "b"], rows=[["x", "1.50"], ["y", "2.25"]], row_count=2)
    m = SimpleNamespace(truncated=False, columns=["avg", "name", "extra"], rows=[[2.3, "y", 0], [1.5, "x", 0]], row_count=2)
    print("   column permutation + rounding + extra column:", compare_relaxed(m, r, False)[0])


if __name__ == "__main__":
    main()
