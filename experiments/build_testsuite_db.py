"""Build `medlens_ts`, a perturbed copy of the medlens database for test-suite execution accuracy.

Why: in the original data every appointment has exactly one treatment and every treatment exactly one
bill, billing.amount always equals treatments.cost, and appointment, treatment and bill dates are always
the same day. A query that uses the wrong column, the wrong date, COUNT(*) instead of COUNT(DISTINCT),
or an INNER instead of a LEFT JOIN can therefore return the "right" values by accident (the Phase 3
report found this in 3 of 5 dev questions). Following Zhong, Yu and Klein (EMNLP 2020, "Semantic
Evaluation for Text-to-SQL with Distilled Test Suites"), a prediction counts as correct only if it
matches the reference on the original database AND on this perturbed one.

Perturbations (seeded, so the database is identical on every machine):
  - bill amounts differ from treatment costs for ~60% of bills, and 4 bills have amount 0;
  - bill dates are 0-20 days after the treatment; ~half of treatments are 1-3 days after the appointment;
  - 30 appointments get a second treatment and 30 treatments a second bill (one-to-many joins);
  - 8 bills name a different patient from the appointment's patient (allowed by the schema);
  - one extra doctor without appointments at an existing branch and specialization, and two extra
    patients without appointments (zero-count / LEFT JOIN cases); 10 treatments lose their description.
The schema, value domains, and every row of the original database that is not perturbed stay the same.

    python -m experiments.build_testsuite_db
Uses the admin account in .env (MYSQL_USER / MYSQL_PASSWORD) and grants SELECT to the read-only account.
"""

import datetime as dt
import os
import random
from decimal import Decimal
from pathlib import Path

import mysql.connector
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
TS_DB = "medlens_ts"
SEED = 20240115
TABLES = ["patients", "doctors", "appointments", "treatments", "billing"]


def main() -> None:
    load_dotenv(ROOT / ".env")
    conn = mysql.connector.connect(host=os.getenv("MYSQL_HOST", "127.0.0.1"), port=int(os.getenv("MYSQL_PORT", "3306")),
                                   user=os.environ["MYSQL_USER"], password=os.environ["MYSQL_PASSWORD"])
    cur = conn.cursor()
    rng = random.Random(SEED)

    cur.execute(f"DROP DATABASE IF EXISTS {TS_DB}")
    cur.execute(f"CREATE DATABASE {TS_DB} CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci")
    for t in TABLES:
        cur.execute(f"CREATE TABLE {TS_DB}.{t} LIKE medlens.{t}")
    # LIKE copies indexes and CHECKs but not foreign keys; re-add them so the copy has the same rules.
    fks = [("appointments", "patient_id", "patients"), ("appointments", "doctor_id", "doctors"),
           ("treatments", "appointment_id", "appointments"), ("billing", "patient_id", "patients"),
           ("billing", "treatment_id", "treatments")]
    for t in TABLES:
        cur.execute(f"INSERT INTO {TS_DB}.{t} SELECT * FROM medlens.{t}")
    for child, col, parent in fks:
        cur.execute(f"ALTER TABLE {TS_DB}.{child} ADD FOREIGN KEY ({col}) REFERENCES {TS_DB}.{parent} ({col})")

    def rows(sql):
        cur.execute(sql)
        return cur.fetchall()

    patients = [r[0] for r in rows(f"SELECT patient_id FROM {TS_DB}.patients ORDER BY patient_id")]
    appts = rows(f"SELECT appointment_id, patient_id, appointment_date FROM {TS_DB}.appointments ORDER BY appointment_id")
    appt_date = {a: d for a, _, d in appts}
    appt_patient = {a: p for a, p, _ in appts}
    treatments = rows(f"SELECT treatment_id, appointment_id, treatment_type, description, cost FROM {TS_DB}.treatments ORDER BY treatment_id")
    bills = rows(f"SELECT bill_id, treatment_id, payment_method, payment_status FROM {TS_DB}.billing ORDER BY bill_id")
    types = sorted({t[2] for t in treatments})
    descs = sorted({t[3] for t in treatments if t[3]})

    # 1. treatment dates: about half move 1-3 days after their appointment.
    t_date = {}
    for tid, aid, *_ in treatments:
        d = appt_date[aid] + dt.timedelta(days=rng.choice([0, 0, 1, 2, 3]))
        t_date[tid] = d
        cur.execute(f"UPDATE {TS_DB}.treatments SET treatment_date = %s WHERE treatment_id = %s", (d, tid))

    # 2. 30 appointments get a second treatment.
    next_t = len(treatments) + 1
    for aid in rng.sample(sorted(appt_date), 30):
        tid = f"T{next_t:03d}"
        next_t += 1
        cost = Decimal(rng.randrange(50000, 500000)) / 100
        d = appt_date[aid] + dt.timedelta(days=rng.choice([0, 1, 2]))
        cur.execute(f"INSERT INTO {TS_DB}.treatments VALUES (%s, %s, %s, %s, %s, %s)",
                    (tid, aid, rng.choice(types), rng.choice(descs), cost, d))
        treatments.append((tid, aid, None, None, cost))
        t_date[tid] = d

    # 3. 10 treatments lose their description.
    for tid in rng.sample([t[0] for t in treatments], 10):
        cur.execute(f"UPDATE {TS_DB}.treatments SET description = NULL WHERE treatment_id = %s", (tid,))

    # 4. bill amounts differ from cost (~60%), 4 zero amounts; bill dates 0-20 days after the treatment.
    cost_of = {t[0]: t[4] for t in treatments}
    for bid, tid, *_ in bills:
        amount = cost_of[tid]
        if rng.random() < 0.6:
            amount = (amount * Decimal(rng.uniform(0.5, 1.2))).quantize(Decimal("0.01"))
        d = t_date[tid] + dt.timedelta(days=rng.randrange(0, 21))
        cur.execute(f"UPDATE {TS_DB}.billing SET amount = %s, bill_date = %s WHERE bill_id = %s", (amount, d, bid))
    for bid in rng.sample([b[0] for b in bills], 4):
        cur.execute(f"UPDATE {TS_DB}.billing SET amount = 0 WHERE bill_id = %s", (bid,))

    # 5. bills for the new treatments, plus a second bill for 30 existing treatments.
    tid_appt = {t[0]: t[1] for t in treatments}
    next_b = len(bills) + 1
    new_t = [t[0] for t in treatments[200:]]
    for tid in new_t + rng.sample([t[0] for t in treatments[:200]], 30):
        bid = f"B{next_b:03d}"
        next_b += 1
        amount = (cost_of[tid] * Decimal(rng.uniform(0.3, 1.0))).quantize(Decimal("0.01"))
        cur.execute(f"INSERT INTO {TS_DB}.billing VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (bid, appt_patient[tid_appt[tid]], tid, t_date[tid] + dt.timedelta(days=rng.randrange(0, 21)), amount,
                     rng.choice(["Cash", "Credit Card", "Insurance"]), rng.choice(["Paid", "Pending", "Failed"])))

    # 6. 8 bills name a different patient from the appointment's patient.
    for bid in rng.sample([b[0] for b in bills], 8):
        cur.execute(f"UPDATE {TS_DB}.billing SET patient_id = %s WHERE bill_id = %s", (rng.choice(patients), bid))

    # 7. one doctor and two patients with no appointments.
    cur.execute(f"INSERT INTO {TS_DB}.doctors VALUES ('D011', 'Maria', 'Lopez', 'Oncology', '5550101010', 12, "
                "'Westside Clinic', 'dr.maria.lopez@hospital.com')")
    cur.execute(f"INSERT INTO {TS_DB}.patients VALUES ('P051', 'Omar', 'Hassan', 'M', '1958-03-14', '5550202020', "
                "'12 Cedar Ln', '2023-02-11', 'HealthIndia', 'INS-TS-051', 'omar.hassan@example.com'), "
                "('P052', 'Nora', 'Khan', 'F', '1999-09-30', '5550303030', '8 Birch Rd', '2022-11-05', 'PulseSecure', "
                "'INS-TS-052', 'nora.khan@example.com')")

    conn.commit()
    user = os.getenv("MYSQL_READONLY_USER", "medlens_readonly")
    for host in ("localhost", "127.0.0.1"):
        try:
            cur.execute(f"GRANT SELECT ON {TS_DB}.* TO %s@%s", (user, host))
        except mysql.connector.Error as exc:
            print(f"grant to {user}@{host} skipped: {exc.msg}")
    for t in TABLES:
        cur.execute(f"SELECT COUNT(*) FROM {TS_DB}.{t}")
        print(f"{t}: {cur.fetchone()[0]} rows")
    cur.close()
    conn.close()


if __name__ == "__main__":
    main()
