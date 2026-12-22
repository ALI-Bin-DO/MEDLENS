"""Validate experiments/testset_v2_source.py and export evaluation/test_set_v2.json.

For every reference query:
  1. backend sql_validator must accept it (same rules the model's SQL must pass);
  2. it must run on MySQL as the read-only account, not be truncated, and (warning) not be empty;
  3. the question's nearest knowledge-base example question is found by embedding similarity
     (nomic-embed-text, the production embedder) and reported, so near-duplicates can be reviewed.

    python -m experiments.build_testset            # validate + write JSON
    python -m experiments.build_testset --no-embed # skip the similarity check (no Ollama needed)
"""

import argparse
import datetime as dt
import json
import math
import re
from pathlib import Path

from experiments.testset_v2_source import ITEMS, UNANSWERABLE

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "evaluation" / "test_set_v2.json"
REFERENCE_TIME = "2024-01-15T10:00:00"
NEAR_DUPLICATE = 0.92  # cosine similarity at or above which a question is flagged for manual review


def kb_questions() -> list[tuple[str, str]]:
    text = (ROOT / "knowledge_base" / "examples.sql").read_text(encoding="utf-8")
    pairs, current = [], None
    for line in text.splitlines():
        m = re.match(r"-- Example (\d+)", line)
        if m:
            current = m.group(1)
        q = re.match(r"-- Question: (.*)", line)
        if q and current:
            pairs.append((f"example:{current}", q.group(1).strip()))
    return pairs


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-embed", action="store_true")
    args = parser.parse_args()

    from backend.app.config import get_settings
    from backend.app.repositories.mysql_repository import MySQLRepository
    from backend.app.services.sql_validator import validate

    ids = [i[0] for i in ITEMS] + [u[0] for u in UNANSWERABLE]
    assert len(ids) == len(set(ids)), "duplicate ids"

    settings = get_settings()
    today = dt.datetime.fromisoformat(REFERENCE_TIME).astimezone()
    db = MySQLRepository(settings, reference_time=today)

    nearest = {}
    if not args.no_embed:
        from backend.app.services.rag.embedding_service import EmbeddingService
        emb = EmbeddingService(settings)
        kb = kb_questions()
        kb_vecs = emb.embed_documents([q for _, q in kb])
        for item in ITEMS:
            v = emb.embed_query(item[4])
            score, (kid, kq) = max((cosine(v, kv), k) for kv, k in zip(kb_vecs, kb))
            nearest[item[0]] = {"id": kid, "question": kq, "cosine": round(score, 4)}

    problems, items = [], []
    for (iid, category, difficulty, order, question, sql) in ITEMS:
        check = validate(sql)
        if not check.ok:
            problems.append(f"{iid}: validator rejected reference ({check.code})")
            continue
        result = db.execute(sql)
        if result.truncated:
            problems.append(f"{iid}: result truncated by row cap")
        if result.row_count == 0:
            problems.append(f"{iid}: WARNING empty result")
        entry = {"id": iid, "split": "test-v2", "category": category, "difficulty": difficulty,
                 "question": question, "reference_sql": sql, "order_matters": order,
                 "expected_kind": "sql", "reference_rows": result.row_count,
                 "reference_columns": len(result.columns)}
        if iid in nearest:
            entry["nearest_kb_example"] = nearest[iid]
            if nearest[iid]["cosine"] >= NEAR_DUPLICATE:
                problems.append(f"{iid}: near-duplicate of {nearest[iid]['id']} ({nearest[iid]['cosine']}): {nearest[iid]['question']}")
        items.append(entry)
    for uid, question in UNANSWERABLE:
        items.append({"id": uid, "split": "test-v2", "category": "unanswerable", "difficulty": "n/a",
                      "question": question, "reference_sql": None, "order_matters": False,
                      "expected_kind": "abstain"})

    report = {"name": "test-v2", "reference_time": REFERENCE_TIME,
              "created": dt.date.today().isoformat(),
              "status": "draft: references executed on the database; pending team review",
              "near_duplicate_threshold": NEAR_DUPLICATE, "items": items}
    OUT.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"{len(items)} items written to {OUT.relative_to(ROOT)}")
    for p in problems:
        print("  -", p)


if __name__ == "__main__":
    main()
