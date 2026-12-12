"""Supplementary EHRSQL analyses reported in the paper.

1. Template split: answerable test questions whose template (field `template` of the benchmark's
   data/mimic_iv/{train,test}/annotated.json) also occurs in the training split ("seen") or not ("unseen");
   answerable accuracy with schema only and with five retrieved examples, Holm-corrected exact McNemar tests.
2. Error breakdown for Qwen3.5-27B with schema only: share of wrong answers whose SQL uses date or time
   expressions (strftime, datetime, julianday, or the benchmark year 2100).
3. Unfinished replies: share of answers that did not finish within the output limit (counted as abstentions
   by the scorer, as in the official setting where any non-SQL output is not an answer).
4. Run-to-run instability: share of questions whose correctness differs between the three repeats.

    python -m experiments.ehrsql.analysis_extra [--data ~/opt/dl/ehrsql/ehrsql-2024]
Writes experiments/results/EHRSQL/template_split.json and analysis_extra.json and prints a summary.
"""

import argparse
import json
import re
import statistics
from pathlib import Path

from experiments.analyze import holm, mcnemar_exact
from experiments.common import RESULTS_DIR
from experiments.ehrsql.run_ehrsql import DATA

OUT = RESULTS_DIR / "EHRSQL"
QWEN = ["Qwen3.5-0.8B@fp8", "Qwen3.5-2B@fp8", "Qwen3.5-4B@fp8", "Qwen3.5-9B@fp8", "Qwen3.5-27B@fp8"]
DATE_RE = re.compile(r"strftime|datetime|julianday|2100", re.I)


def runs(label: str, ctx: str) -> list[list[dict]]:
    out = []
    for r in (1, 2, 3):
        path = OUT / f"{label.replace('.', '-')}__{ctx}__r{r}.jsonl"
        if path.exists():
            out.append([json.loads(l) for l in path.read_text().splitlines()[1:]])
    return out


def per_question(rs: list[list[dict]], answerable_only: bool = True) -> dict[str, float]:
    q: dict[str, list[float]] = {}
    for r in rs:
        for e in r:
            if e["answerable"] or not answerable_only:
                q.setdefault(e["id"], []).append(1.0 if e["score"] == 1 else 0.0)
    return {k: statistics.mean(v) for k, v in q.items()}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--data", type=Path, default=DATA)
    args = p.parse_args()
    train = json.loads((args.data / "data/mimic_iv/train/annotated.json").read_text())
    test = json.loads((args.data / "data/mimic_iv/test/annotated.json").read_text())
    train_templates = {x["template"] for x in train}
    seen = {x["id"]: x["template"] in train_templates for x in test}

    # 1. template split
    res, ps = {}, {}
    for lab in QWEN:
        a, b = per_question(runs(lab, "schema_plus_examples")), per_question(runs(lab, "schema_only"))
        for grp in (True, False):
            ids = [k for k in a if seen[k] == grp]
            res[(lab, grp)] = (statistics.mean(b[k] for k in ids), statistics.mean(a[k] for k in ids), len(ids))
            ps[(lab, grp)] = mcnemar_exact({k: a[k] for k in ids}, {k: b[k] for k in ids})[2]
    ph = holm(ps)
    split = {f"{lab}|{'seen' if grp else 'unseen'}": [b, a, n, ph[(lab, grp)]] for (lab, grp), (b, a, n) in res.items()}
    (OUT / "template_split.json").write_text(json.dumps(split, indent=1))

    # 2. date/time share among wrong answers of Qwen3.5-27B, schema only (all repeats)
    wrong = [e for r in runs("Qwen3.5-27B@fp8", "schema_only") for e in r if e["answerable"] and e["score"] == -1]
    date_share = sum(bool(DATE_RE.search(e["pred"])) for e in wrong) / len(wrong)
    executable = sum(not e["exec_error"] for e in wrong) / len(wrong)

    # 3. unfinished replies and 4. instability, per configuration
    configs = {}
    for path in sorted(OUT.glob("*__r1.jsonl")):
        lab, ctx = path.name.split("__")[0], path.name.split("__")[1]
        meta = json.loads(path.read_text().splitlines()[0])
        rs = runs(meta["llm"], ctx)
        entries = [e for r in rs for e in r]
        q = per_question(rs, answerable_only=False)
        configs[f"{meta['llm']}|{ctx}"] = {
            "unfinished": sum(e.get("finish") not in ("stop", None) for e in entries) / len(entries),
            "unstable": sum(1 for v in q.values() if 0 < v < 1) / len(q)}
    extra = {"date_share_27b_schema_only_wrong": date_share, "executable_share_27b_schema_only_wrong": executable,
             "n_wrong_27b_schema_only": len(wrong), "configs": configs}
    (OUT / "analysis_extra.json").write_text(json.dumps(extra, indent=1))

    seen_n = sum(1 for x in test if x["id"] in seen and seen[x["id"]] and x["query"] != "null")
    print(f"answerable test questions with a training template: see template_split.json")
    for k, v in split.items():
        print(f"{k:28} schema-only {100 * v[0]:5.1f}  +examples {100 * v[1]:5.1f}  n={v[2]}  p_holm={v[3]:.2g}")
    print(f"27B schema-only wrong answers: {len(wrong)} (3 repeats); executable {100 * executable:.1f}%; "
          f"with date/time expressions {100 * date_share:.1f}%")
    for k, v in configs.items():
        print(f"{k:42} unfinished {100 * v['unfinished']:5.1f}%  unstable {100 * v['unstable']:5.1f}%")


if __name__ == "__main__":
    main()
