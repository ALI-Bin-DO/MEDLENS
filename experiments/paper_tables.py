"""All numbers for the paper, with the team's metrics: Correct / N, Accuracy, Rejected.

Definitions (applied to every configuration; three repeats per configuration):
  correct    a question is correct when the majority of its three repeats (>= 2) are correct.
             Answerable question: the result matches the reference on the MedLens database, numbers compared
             up to rounding (experiments/compare.py, verdict "exr"). Unanswerable question:
             the model abstains (CANNOT_ANSWER / NEEDS_CLARIFICATION). EHRSQL: official execution match,
             abstention correct on unanswerable questions (experiments/ehrsql/run_ehrsql.py).
  accuracy   correct / N over all questions of the set (MedLens: 135, EHRSQL: 1,167).
  rejected   MedLens: generated queries refused by the production validator (median over repeats).
             EHRSQL (no validator): generated queries that fail to execute (median over repeats).
  CI         95% percentile bootstrap over questions (10,000 resamples) of the majority-vote correctness.
  p          exact McNemar test on majority-vote correctness, Holm-corrected within each family (size)
             or within each table (other comparisons).

    python -m experiments.paper_tables      # writes experiments/results/paper_numbers.json
"""

import json
import statistics
from collections import defaultdict

from experiments.analyze import bootstrap_ci, holm, load_runs, mcnemar_exact
from experiments.common import RESULTS_DIR
from experiments.report import key

FAM = {
    "Qwen3.5": ["Qwen3.5-0.8B@fp8", "Qwen3.5-2B@fp8", "Qwen3.5-4B@fp8", "Qwen3.5-9B@fp8", "Qwen3.5-27B@fp8"],
    "Qwen2.5-Coder": ["Qwen2.5-Coder-1.5B@fp8", "Qwen2.5-Coder-3B@fp8", "Qwen2.5-Coder-7B@fp8", "Qwen2.5-Coder-14B@fp8"],
    "Gemma 4": ["Gemma4-E2B@fp8", "Gemma4-E4B@fp8", "Gemma4-12b@fp8"],
}


def ml_correct(e: dict) -> bool:
    return bool(e["exr"]) if e["expected_kind"] == "sql" else bool(e["ex"])


def summarise(runs: list[list[dict]], correct_fn, rejected_fn, ids=None) -> dict:
    votes = defaultdict(list)
    for r in runs:
        for e in r:
            if ids is None or e["id"] in ids:
                votes[e["id"]].append(1 if correct_fn(e) else 0)
    maj = {q: 1.0 if sum(v) * 2 > len(v) else 0.0 for q, v in votes.items()}
    rej = statistics.median(sum(1 for e in r if (ids is None or e["id"] in ids) and rejected_fn(e)) for r in runs)
    n = len(maj)
    c = int(sum(maj.values()))
    lo, hi = bootstrap_ci(list(maj.values()))
    return {"n": n, "correct": c, "acc": c / n, "lo": lo, "hi": hi, "rejected": int(rej), "maj": maj}


def cmp(a: dict, b: dict) -> dict:
    w, l, p = mcnemar_exact(a["maj"], b["maj"])
    return {"diff": a["acc"] - b["acc"], "won": w, "lost": l, "p": p}


def strip(d: dict) -> dict:
    return {k: v for k, v in d.items() if k != "maj"}


def main() -> None:
    R = load_runs()
    rej = lambda e: e["verdict"] == "rejected"
    M = lambda **kw: summarise(R[key(**kw)]["runs"], ml_correct, rej)
    out = {}

    # size within family
    size = {}
    for fam, labels in FAM.items():
        rows = {lab: M(llm=lab) for lab in labels}
        cs = {labels[i]: cmp(rows[labels[i]], rows[labels[i - 1]]) for i in range(1, len(labels))}
        ph = holm({k: v["p"] for k, v in cs.items()})
        for lab in labels:
            size[lab] = strip(rows[lab]) | ({**cs[lab], "p": ph[lab]} if lab in cs else {})
    out["size"] = size

    # precision (FP8 vs BF16)
    prec, cs = {}, {}
    for sz in ("0.8B", "2B", "4B", "9B"):
        f, b = M(llm=f"Qwen3.5-{sz}@fp8"), M(llm=f"Qwen3.5-{sz}@bf16")
        cs[sz] = cmp(f, b)
        prec[sz] = {"bf16": strip(b), "fp8": strip(f)}
    ph = holm({k: v["p"] for k, v in cs.items()})
    for sz in prec:
        prec[sz] |= {**cs[sz], "p": ph[sz]}
    out["precision"] = prec

    # reasoning
    think, cs = {}, {}
    for sz in ("4B", "9B", "27B"):
        on, off = M(llm=f"Qwen3.5-{sz}@fp8", think="on", num_ctx=16384), M(llm=f"Qwen3.5-{sz}@fp8")
        runs_on = R[key(llm=f"Qwen3.5-{sz}@fp8", think="on", num_ctx=16384)]["runs"]
        trunc = statistics.mean(sum(1 for e in r if "token limit" in (e.get("detail") or "")) / len(r) for r in runs_on)
        cs[sz] = cmp(on, off)
        think[sz] = {"off": strip(off), "on": strip(on), "truncated": trunc}
    ph = holm({k: v["p"] for k, v in cs.items()})
    for sz in think:
        think[sz] |= {**cs[sz], "p": ph[sz]}
    out["reasoning"] = think

    # embeddings
    base = M()
    emb, cs = {}, {}
    for e in ("nomic-embed-text:v1.5", "qwen3-embedding:0.6b", "qwen3-embedding:4b", "qwen3-embedding:8b"):
        s = M(embedder=e)
        emb[e] = strip(s)
        if e != "nomic-embed-text:v1.5":
            cs[e] = cmp(s, base)
    ph = holm({k: v["p"] for k, v in cs.items()})
    for e in cs:
        emb[e] |= {**cs[e], "p": ph[e]}
    out["embedding"] = emb

    # RAG ablation
    rag, cs = {}, {}
    variants = [("none", 5), ("schema_only", 5)] + [("examples_only", k) for k in (1, 3, 5, 10)] + \
               [("schema_plus_examples", k) for k in (1, 3, 5, 10)] + [("production", 5)]
    for c, k in variants:
        s = M(context=c, top_k=k)
        rag[f"{c}|{k}"] = strip(s)
        if (c, k) != ("schema_plus_examples", 5):
            cs[f"{c}|{k}"] = cmp(s, base)
    ph = holm({k: v["p"] for k, v in cs.items()})
    for k in cs:
        rag[k] |= {**cs[k], "p": ph[k]}
    out["rag"] = rag
    w4, w8 = M(context="production", num_ctx=4096), M(context="production")
    out["window"] = {"4096": strip(w4) | cmp(w4, w8), "8192": strip(w8)}

    # EHRSQL
    def ehr_runs(lab, ctx):
        rs = []
        for r in (1, 2, 3):
            p = RESULTS_DIR / "EHRSQL" / f"{lab.replace('.', '-')}__{ctx}__r{r}.jsonl"
            rs.append([json.loads(l) for l in p.read_text().splitlines()[1:]])
        return rs
    ec = lambda e: e["score"] == 1
    er = lambda e: e["exec_error"]
    ehr = {}
    for fam, labels in FAM.items():
        rows = {lab: summarise(ehr_runs(lab, "schema_plus_examples"), ec, er) for lab in labels}
        cs = {labels[i]: cmp(rows[labels[i]], rows[labels[i - 1]]) for i in range(1, len(labels))}
        ph = holm({k: v["p"] for k, v in cs.items()})
        for lab in labels:
            ehr[lab] = strip(rows[lab]) | ({**cs[lab], "p": ph[lab]} if lab in cs else {})
    out["ehrsql_size"] = ehr
    ctx, cs = {}, {}
    for lab in FAM["Qwen3.5"]:
        a = summarise(ehr_runs(lab, "schema_plus_examples"), ec, er)
        b = summarise(ehr_runs(lab, "schema_only"), ec, er)
        cs[lab] = cmp(a, b)
        ctx[lab] = {"schema_only": strip(b), "schema_plus_examples": strip(a)}
    ph = holm({k: v["p"] for k, v in cs.items()})
    for lab in ctx:
        ctx[lab] |= {**cs[lab], "p": ph[lab]}
    out["ehrsql_context"] = ctx
    # template split (answerable questions)
    from experiments.ehrsql.run_ehrsql import DATA
    train = json.loads((DATA / "data/mimic_iv/train/annotated.json").read_text())
    test = json.loads((DATA / "data/mimic_iv/test/annotated.json").read_text())
    labels_test = json.loads((DATA / "data/mimic_iv/test/label.json").read_text())
    tt = {x["template"] for x in train}
    seen_ids = {x["id"] for x in test if labels_test[x["id"]] != "null" and x["template"] in tt}
    unseen_ids = {x["id"] for x in test if labels_test[x["id"]] != "null" and x["template"] not in tt}
    tpl, cs = {}, {}
    for lab in FAM["Qwen3.5"]:
        for name, ids in (("seen", seen_ids), ("unseen", unseen_ids)):
            a = summarise(ehr_runs(lab, "schema_plus_examples"), ec, er, ids)
            b = summarise(ehr_runs(lab, "schema_only"), ec, er, ids)
            cs[f"{lab}|{name}"] = cmp(a, b)
            tpl[f"{lab}|{name}"] = {"schema_only": strip(b), "schema_plus_examples": strip(a)}
    ph = holm({k: v["p"] for k, v in cs.items()})
    for k in tpl:
        tpl[k] |= {**cs[k], "p": ph[k]}
    out["ehrsql_templates"] = tpl
    out["counts"] = {"seen": len(seen_ids), "unseen": len(unseen_ids)}

    # categories (Qwen3.5, answerable questions per category)
    cats = defaultdict(dict)
    for lab in FAM["Qwen3.5"]:
        runs = R[key(llm=lab)]["runs"]
        for cat in sorted({e["category"] for e in runs[0]}):
            ids = {e["id"] for e in runs[0] if e["category"] == cat}
            s = summarise(runs, ml_correct, rej, ids)
            cats[cat][lab] = {"correct": s["correct"], "n": s["n"], "acc": s["acc"]}
    out["categories"] = cats
    (RESULTS_DIR / "paper_numbers.json").write_text(json.dumps(out, indent=1))
    for fam, labels in FAM.items():
        for lab in labels:
            s = size[lab]
            print(f"{lab:24} {s['correct']}/{s['n']}  {100 * s['acc']:.1f}% [{100 * s['lo']:.1f}, {100 * s['hi']:.1f}]  "
                  f"rej {s['rejected']}  " + (f"diff {100 * s['diff']:+.1f} ({s['won']}/{s['lost']}) p={s['p']:.3g}" if "diff" in s else ""))


if __name__ == "__main__":
    main()
