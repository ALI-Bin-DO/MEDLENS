"""Retrieval quality of each embedding model (Phase 1 planned measure, following Kukreja et al. 2024).

For every answerable test question the embedder retrieves the top-k knowledge-base examples. Relevance
is derived from SQL structure, not judged by hand, so it is reproducible and identical for every model:

  grade 2  the example's SQL uses exactly the reference query's tables AND shares at least half of
           its structural features (join kind, GROUP BY, HAVING, ORDER BY/LIMIT, DISTINCT, CASE,
           aggregate functions, date-range filter);
  grade 1  same set of tables (the example demonstrates the join path the question needs);
  grade 0  otherwise.

Metrics per question, averaged: P@k (share of top-k with grade >= 1), Recall@k of grade-2 examples
(normalised by min(k, #grade-2)), nDCG@k (graded), MRR (first grade >= 1), table coverage@k (all
tables of the reference appear in some top-k example) and column coverage@k (share of the
reference's columns that appear in the top-k examples' SQL). Query latency is measured too.

    python -m experiments.run_retrieval_eval [--embedders ...] [--k 5 10]
Writes experiments/results/retrieval/<embedder>.json.
"""

import argparse
import json
import math
import re
import statistics
import time
from pathlib import Path

import sqlglot
from sqlglot import exp

from experiments.common import EMBEDDERS, RESULTS_DIR, PrefixedEmbeddingService, ensure_index, run_settings, slug

ROOT = Path(__file__).resolve().parent.parent


def schema_columns() -> dict[str, set[str]]:
    text = (ROOT / "database" / "schema.sql").read_text()
    tables = {}
    for m in re.finditer(r"CREATE TABLE (\w+) \((.*?)\) ENGINE", text, re.S):
        cols = {line.strip().split()[0] for line in m.group(2).splitlines()
                if line.strip() and not line.strip().upper().startswith(("PRIMARY", "UNIQUE", "KEY", "CONSTRAINT", "--"))}
        tables[m.group(1)] = cols
    return tables


SCHEMA = schema_columns()


def sql_features(sql: str) -> dict:
    tree = sqlglot.parse_one(sql, read="mysql")
    alias = {}
    for t in tree.find_all(exp.Table):
        alias[t.alias_or_name] = t.name
        alias[t.name] = t.name
    tables = set(alias.values())
    columns = set()
    for c in tree.find_all(exp.Column):
        name = c.name
        if c.table and c.table in alias:
            columns.add(f"{alias[c.table]}.{name}")
        else:
            owners = [t for t in tables if name in SCHEMA.get(t, set())]
            if len(owners) == 1:
                columns.add(f"{owners[0]}.{name}")
    joins = list(tree.find_all(exp.Join))
    feats = set()
    if joins:
        feats.add("join")
    if any((j.args.get("side") or "").upper() == "LEFT" for j in joins):
        feats.add("left_join")
    for key, node in (("group", exp.Group), ("having", exp.Having), ("order", exp.Order), ("limit", exp.Limit),
                      ("case", exp.Case), ("distinct", exp.Distinct)):
        if tree.find(node):
            feats.add(key)
    for agg in (exp.Count, exp.Sum, exp.Avg, exp.Min, exp.Max):
        if tree.find(agg):
            feats.add(agg.__name__.lower())
    if re.search(r"'\d{4}-\d{2}-\d{2}'", sql):
        feats.add("date_range")
    return {"tables": tables, "columns": columns, "features": feats}


def grade(ref: dict, ex: dict) -> int:
    if ex["tables"] != ref["tables"]:
        return 0
    union = ref["features"] | ex["features"]
    jaccard = len(ref["features"] & ex["features"]) / len(union) if union else 1.0
    return 2 if jaccard >= 0.5 else 1


def example_sql(content: str) -> str:
    return "\n".join(line for line in content.splitlines() if not line.lstrip().startswith("--")).strip()


def ndcg(grades: list[int], ideal: list[int], k: int) -> float:
    dcg = sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(grades[:k]))
    idcg = sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(sorted(ideal, reverse=True)[:k]))
    return dcg / idcg if idcg else 0.0


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--embedders", nargs="+", default=list(EMBEDDERS))
    p.add_argument("--k", nargs="+", type=int, default=[1, 3, 5, 10])
    args = p.parse_args()

    from backend.app.repositories.vector_repository import VectorRepository
    from backend.app.services.rag.chunker import chunk_documents
    from backend.app.services.rag.document_loader import load_documents
    from backend.app.services.rag.retriever import Retriever

    items = [i for i in json.loads((ROOT / "evaluation/test_set_v2.json").read_text())["items"] if i["reference_sql"]]
    examples = {c.id: sql_features(example_sql(c.content)) for c in chunk_documents(load_documents()) if c.type == "example"}
    refs = {i["id"]: sql_features(i["reference_sql"]) for i in items}
    all_grades = {i["id"]: {eid: grade(refs[i["id"]], f) for eid, f in examples.items()} for i in items}
    kmax = max(args.k)
    out_dir = RESULTS_DIR / "retrieval"
    out_dir.mkdir(parents=True, exist_ok=True)

    no_relevant = sum(1 for g in all_grades.values() if not any(v >= 1 for v in g.values()))
    print(f"{len(items)} questions, {len(examples)} examples; {no_relevant} questions have no grade>=1 example")

    for tag in args.embedders:
        try:
            info = ensure_index(tag)
        except Exception as exc:  # noqa: BLE001
            print(f"SKIP {tag}: {exc}")
            continue
        settings = run_settings(embedder=tag)
        per_q, latencies = [], []
        with VectorRepository(settings) as vectors:
            retriever = Retriever(PrefixedEmbeddingService(settings, EMBEDDERS[tag]), vectors)
            retriever.retrieve(items[0]["question"], top_k=1, types=["example"])  # warm-up
            for item in items:
                t0 = time.perf_counter()
                hits = retriever.retrieve(item["question"], top_k=kmax, types=["example"])
                latencies.append(time.perf_counter() - t0)
                ids = [h.chunk.id for h in hits]
                g = [all_grades[item["id"]][i] for i in ids]
                ideal = list(all_grades[item["id"]].values())
                n_rel2 = sum(1 for v in ideal if v == 2)
                ref = refs[item["id"]]
                row = {"id": item["id"], "category": item["category"], "retrieved": ids, "grades": g,
                       "mrr": next((1 / (r + 1) for r, v in enumerate(g) if v >= 1), 0.0)}
                for k in args.k:
                    top = [examples[i] for i in ids[:k]]
                    row[f"p@{k}"] = sum(v >= 1 for v in g[:k]) / k
                    row[f"recall2@{k}"] = (sum(v == 2 for v in g[:k]) / min(k, n_rel2)) if n_rel2 else None
                    row[f"ndcg@{k}"] = ndcg(g, ideal, k)
                    row[f"table_cov@{k}"] = float(ref["tables"] <= set().union(*(e["tables"] for e in top)))
                    cols = set().union(*(e["columns"] for e in top))
                    row[f"col_cov@{k}"] = len(ref["columns"] & cols) / len(ref["columns"]) if ref["columns"] else 1.0
                per_q.append(row)

        def mean(key):
            vals = [r[key] for r in per_q if r[key] is not None]
            return round(statistics.mean(vals), 4) if vals else None

        summary = {"mrr": mean("mrr"), "median_query_ms": round(1000 * statistics.median(latencies), 2)}
        for k in args.k:
            for m in ("p", "recall2", "ndcg", "table_cov", "col_cov"):
                summary[f"{m}@{k}"] = mean(f"{m}@{k}")
        report = {"embedder": tag, "reason": EMBEDDERS[tag].reason, "index": info, "summary": summary,
                  "n_questions": len(items), "relevance": "structural (see module docstring)", "items": per_q}
        (out_dir / f"{slug(tag)}.json").write_text(json.dumps(report, indent=2))
        print(f"{tag:30} nDCG@5 {summary['ndcg@5']:.3f}  P@5 {summary['p@5']:.3f}  R2@5 {summary['recall2@5']:.3f}  "
              f"MRR {summary['mrr']:.3f}  TabCov@5 {summary['table_cov@5']:.3f}  ColCov@5 {summary['col_cov@5']:.3f}  "
              f"{summary['median_query_ms']} ms  dim {info['dimension']}")


if __name__ == "__main__":
    main()
