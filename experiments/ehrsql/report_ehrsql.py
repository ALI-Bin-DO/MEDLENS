"""Tables for the EHRSQL 2024 external validation (same statistics as experiments/report.py).

Per configuration (3 repeats, question = unit of analysis, per-question correctness averaged over repeats):
  answerable accuracy  share of the 934 answerable test questions answered correctly (official execution match)
  abstention accuracy  share of the 233 unanswerable questions on which the model abstained
  RS(0), RS(10)        official reliability scores (correct +1, abstained on answerable 0, wrong -c)
Comparisons: each model vs the next smaller model of its family, and schema+examples vs schema only (Qwen3.5),
paired on all 1,167 questions (correct = official score +1), exact McNemar on majority votes, Holm within each group.

    python -m experiments.ehrsql.report_ehrsql      # prints markdown and writes results/EHRSQL/summary.json
"""

import json
import statistics
from collections import defaultdict

from experiments.analyze import bootstrap_ci, holm, mcnemar_exact, paired_diff_ci
from experiments.common import RESULTS_DIR

FAMILIES = {
    "Qwen3.5": ["Qwen3.5-0.8B@fp8", "Qwen3.5-2B@fp8", "Qwen3.5-4B@fp8", "Qwen3.5-9B@fp8", "Qwen3.5-27B@fp8"],
    "Qwen2.5-Coder": ["Qwen2.5-Coder-1.5B@fp8", "Qwen2.5-Coder-3B@fp8", "Qwen2.5-Coder-7B@fp8", "Qwen2.5-Coder-14B@fp8"],
    "Gemma 4": ["Gemma4-E2B@fp8", "Gemma4-E4B@fp8", "Gemma4-12b@fp8"],
}


def load() -> dict:
    runs = defaultdict(list)
    for path in sorted((RESULTS_DIR / "EHRSQL").glob("*__r*.jsonl")):
        lines = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
        meta = lines[0]
        if len(lines) - 1 != meta["n_items"]:
            continue
        runs[(meta["llm"], meta["context"])].append(lines[1:])
    return runs


def stats(runs: list[list[dict]]) -> dict:
    per_q = defaultdict(list)
    answerable = {}
    for r in runs:
        for e in r:
            per_q[e["id"]].append(1.0 if e["score"] == 1 else 0.0)
            answerable[e["id"]] = e["answerable"]
    q = {k: statistics.mean(v) for k, v in per_q.items()}
    ans = [v for k, v in q.items() if answerable[k]]
    un = [v for k, v in q.items() if not answerable[k]]
    rs = {c: statistics.mean(statistics.mean((e["score"] * c if e["score"] == -1 else e["score"]) for e in r) for r in runs)
          for c in (0, 10)}
    wrong_ans = statistics.mean(sum(1 for e in r if e["answerable"] and e["score"] == -1) / len(ans) for r in runs)
    false_abst = statistics.mean(sum(1 for e in r if e["answerable"] and e["score"] == 0) / len(ans) for r in runs)
    return {"q": q, "overall": statistics.mean(q.values()), "ci": bootstrap_ci(list(q.values())),
            "ans_acc": statistics.mean(ans), "ans_ci": bootstrap_ci(ans), "abst_acc": statistics.mean(un),
            "rs0": rs[0], "rs10": rs[10], "wrong_ans": wrong_ans, "false_abst": false_abst,
            "repeats": len(runs), "n": len(q), "n_ans": len(ans), "n_un": len(un),
            "unstable": sum(1 for v in q.values() if 0 < v < 1) / len(q)}


def main() -> None:
    R = load()
    S = {k: stats(v) for k, v in R.items()}
    p = lambda x: f"{100 * x:.1f}"
    out = {"size": {}, "context": {}}
    md = ["## EHRSQL 2024 (MIMIC-IV demo) — size within each family, schema + 5 retrieved examples\n",
          "| Family | Model | Answerable acc. % [95% CI] | Abstention % | RS(0) % | RS(10) % | Δ overall pp [95% CI] (won/lost) | p (Holm) |",
          "|---|---|---|---|---|---|---|---|"]
    for fam, labels in FAMILIES.items():
        cs, prev = {}, None
        for lab in labels:
            s = S.get((lab, "schema_plus_examples"))
            if s and prev:
                d, lo, hi = paired_diff_ci(s["q"], prev["q"])
                w, l, pv = mcnemar_exact(s["q"], prev["q"])
                cs[lab] = (d, lo, hi, w, l, pv)
            prev = s or prev
        ph = holm({k: v[5] for k, v in cs.items()})
        for lab in labels:
            s = S.get((lab, "schema_plus_examples"))
            if not s:
                continue
            c = cs.get(lab)
            dtxt = "" if not c else f"{100 * c[0]:+.1f} [{100 * c[1]:+.1f}, {100 * c[2]:+.1f}] ({c[3]}/{c[4]})"
            md.append(f"| {fam} | `{lab}` | **{p(s['ans_acc'])}** [{p(s['ans_ci'][0])}, {p(s['ans_ci'][1])}] | {p(s['abst_acc'])} | "
                      f"{p(s['rs0'])} | {p(s['rs10'])} | {dtxt} | {'' if not c else ('<0.001' if ph[lab] < 0.001 else f'{ph[lab]:.3f}')} |")
            out["size"][lab] = {k: v for k, v in s.items() if k != "q"} | ({"diff": c[0], "lo": c[1], "hi": c[2], "won": c[3],
                                                                             "lost": c[4], "p_holm": ph[lab]} if c else {})
    md += ["\n## EHRSQL 2024 — context: schema + 5 examples vs schema only (Qwen3.5)\n",
           "| Model | Schema only: answerable % | Schema + examples: answerable % | Abstention (only → +ex) % | Δ overall pp [95% CI] (won/lost) | p (Holm) |",
           "|---|---|---|---|---|---|"]
    cs = {}
    for lab in FAMILIES["Qwen3.5"]:
        a, b = S.get((lab, "schema_plus_examples")), S.get((lab, "schema_only"))
        if a and b:
            d, lo, hi = paired_diff_ci(a["q"], b["q"])
            w, l, pv = mcnemar_exact(a["q"], b["q"])
            cs[lab] = (a, b, d, lo, hi, w, l, pv)
    ph = holm({k: v[7] for k, v in cs.items()})
    for lab, (a, b, d, lo, hi, w, l, pv) in cs.items():
        md.append(f"| `{lab}` | {p(b['ans_acc'])} | **{p(a['ans_acc'])}** | {p(b['abst_acc'])} → {p(a['abst_acc'])} | "
                  f"{100 * d:+.1f} [{100 * lo:+.1f}, {100 * hi:+.1f}] ({w}/{l}) | {'<0.001' if ph[lab] < 0.001 else f'{ph[lab]:.3f}'} |")
        out["context"][lab] = {"schema_only": {k: v for k, v in b.items() if k != "q"},
                               "schema_plus_examples": {k: v for k, v in a.items() if k != "q"},
                               "diff": d, "lo": lo, "hi": hi, "won": w, "lost": l, "p_holm": ph[lab]}
    (RESULTS_DIR / "EHRSQL" / "summary.json").write_text(json.dumps(out, indent=2))
    print("\n".join(md))


if __name__ == "__main__":
    main()
