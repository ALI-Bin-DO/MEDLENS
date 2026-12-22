"""Write the paper's result tables as LaTeX fragments (paper/tables/*.tex) from paper_numbers.json.

    python -m experiments.paper_tables_tex
"""

import json
from pathlib import Path

from experiments.common import RESULTS_DIR

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "paper" / "tables"
FAM = [("Qwen3.5", [("0.8B", "Qwen3.5-0.8B@fp8"), ("2B", "Qwen3.5-2B@fp8"), ("4B", "Qwen3.5-4B@fp8"), ("9B", "Qwen3.5-9B@fp8"), ("27B", "Qwen3.5-27B@fp8")]),
       ("Qwen2.5-Coder", [("1.5B", "Qwen2.5-Coder-1.5B@fp8"), ("3B", "Qwen2.5-Coder-3B@fp8"), ("7B", "Qwen2.5-Coder-7B@fp8"), ("14B", "Qwen2.5-Coder-14B@fp8")]),
       ("Gemma 4", [("E2B", "Gemma4-E2B@fp8"), ("E4B", "Gemma4-E4B@fp8"), ("12B", "Gemma4-12b@fp8")])]


def pct(x):
    return f"{100 * x:.1f}"


def sg(x):
    return ("+" if x >= 0 else "$-$") + f"{abs(100 * x):.1f}"


def pv(p):
    t = "\\textless 0.001" if p < 0.001 else f"{p:.3f}"
    return f"\\textbf{{{t}}}" if p < 0.05 else t


def acc(s):
    return f"{pct(s['acc'])} [{pct(s['lo'])}, {pct(s['hi'])}]"


def diff(s):
    return f"{sg(s['diff'])} ({s['won']}/{s['lost']}) & {pv(s['p'])}"


def size_table(rows: dict, n_label: str, rej_label: str) -> str:
    lines = []
    for i, (fam, ms) in enumerate(FAM):
        for j, (sh, lab) in enumerate(ms):
            s = rows[lab]
            first = f"\\multirow{{{len(ms)}}}{{*}}{{{fam}}}" if j == 0 else ""
            d = diff(s) if "diff" in s else "-- & --"
            lines.append(f"{first} & {sh} & {s['correct']}/{s['n']} & {acc(s)} & {s['rejected']} & {d}\\\\")
        if i < len(FAM) - 1:
            lines.append("\\midrule")
    return "\n".join(lines)


def main() -> None:
    d = json.loads((RESULTS_DIR / "paper_numbers.json").read_text())
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "size.tex").write_text(size_table(d["size"], "135", "Rejected"))
    (OUT / "ehrsql_size.tex").write_text(size_table(d["ehrsql_size"], "1167", "Failed"))
    (OUT / "precision.tex").write_text("\n".join(
        f"{sz} & {v['bf16']['correct']}/135 & {v['fp8']['correct']}/135 & {diff(v)}\\\\" for sz, v in d["precision"].items()))
    (OUT / "reasoning.tex").write_text("\n".join(
        f"{sz} & {v['off']['correct']}/135 & {v['on']['correct']}/135 & {diff(v)}\\\\" for sz, v in d["reasoning"].items()))
    names = {"nomic-embed-text:v1.5": "nomic-embed-text v1.5", "qwen3-embedding:0.6b": "Qwen3-Embedding-0.6B",
             "qwen3-embedding:4b": "Qwen3-Embedding-4B", "qwen3-embedding:8b": "Qwen3-Embedding-8B"}
    (OUT / "embedding.tex").write_text("\n".join(
        f"{names[e]} & {v['correct']}/135 & {acc(v)} & {v['rejected']} & " + (diff(v) if "diff" in v else "-- & --") + "\\\\"
        for e, v in d["embedding"].items()))
    labels = {"none": "None", "schema_only": "Schema only", "examples_only": "Examples only",
              "schema_plus_examples": "Schema + examples", "production": "Production"}
    rows = []
    for k, v in d["rag"].items():
        c, kk = k.split("|")
        kshow = kk if c not in ("none", "schema_only") else "--"
        rows.append(f"{labels[c]} & {kshow} & {v['correct']}/135 & {acc(v)} & {v['rejected']} & " + (diff(v) if "diff" in v else "-- & --") + "\\\\")
    (OUT / "rag.tex").write_text("\n".join(rows))
    (OUT / "ehrsql_context.tex").write_text("\n".join(
        f"{lab.split('-')[1].split('@')[0]} & {v['schema_only']['correct']}/1167 & {v['schema_plus_examples']['correct']}/1167 & {diff(v)}\\\\"
        for lab, v in d["ehrsql_context"].items()))
    rows = []
    for _, lab in FAM[0][1]:
        s, u = d["ehrsql_templates"][f"{lab}|seen"], d["ehrsql_templates"][f"{lab}|unseen"]
        sh = lab.split("-")[1].split("@")[0]
        rows.append(f"{sh} & {pct(s['schema_only']['acc'])} & {pct(s['schema_plus_examples']['acc'])} & {sg(s['diff'])} & "
                    f"{pct(u['schema_only']['acc'])} & {pct(u['schema_plus_examples']['acc'])} & {sg(u['diff'])}\\\\")
    (OUT / "ehrsql_templates.tex").write_text("\n".join(rows))
    cat_names = [("single_table", "Single table"), ("aggregation", "Aggregation"), ("dates", "Explicit dates"),
                 ("relative_dates", "Relative dates"), ("join_2", "Two-table joins"), ("join_3plus", "Three-/four-table joins"),
                 ("left_join", "LEFT JOIN, zero counts"), ("conditional", "Conditional aggregation"), ("unanswerable", "Unanswerable")]
    rows = []
    for c, name in cat_names:
        v = d["categories"][c]
        rows.append(name + " & " + " & ".join(f"{v[lab]['correct']}/{v[lab]['n']}" for _, lab in FAM[0][1]) + "\\\\")
    (OUT / "categories.tex").write_text("\n".join(rows))
    print("tables written to", OUT)


if __name__ == "__main__":
    main()
