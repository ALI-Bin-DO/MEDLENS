"""Aggregate experiment results into tables, statistics and figures.

    python -m experiments.analyze

Reads experiments/results/<exp>/*.jsonl (one file per run) and retrieval/*.json, writes
experiments/results/summary/*.csv, figures to experiments/results/figures/ and the tables to
experiments/RESULTS.md.

Statistics (questions are the unit of analysis; the 3 repeats of a configuration are averaged per question):
  - accuracy = mean over questions of the per-question mean correctness across repeats;
  - 95% CI: percentile bootstrap over questions (10,000 resamples, fixed seed);
  - paired comparison with the baseline (qwen3.5:4b, nomic, schema+5 examples, 8192, think off) on the same
    questions: exact McNemar test on per-question majority-vote correctness, Holm-Bonferroni corrected within
    each experiment; also the paired bootstrap CI of the accuracy difference;
  - stability: share of questions whose correctness differs between repeats.
Primary metric: TS-R (relaxed values, must match on the original AND the perturbed database), answerable
questions only. Abstention on the 10 unanswerable questions is reported separately.
"""

import csv
import json
import math
import random
import statistics
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "experiments" / "results"
OUT = RES / "summary"
FIG = RES / "figures"
METRICS = ["ex", "exr", "ts", "tsr"]
PRIMARY = "tsr"
BASELINE = {"llm": "qwen3.5:4b", "embedder": "nomic-embed-text:v1.5", "context": "schema_plus_examples",
            "top_k": 5, "num_ctx": 8192, "think": "off", "set": "test_v2"}
BOOT = 10_000


def config_key(meta: dict) -> tuple:
    return (meta.get("engine", "ollama"), meta["llm"], meta["embedder"], meta["context"], meta["top_k"], meta["num_ctx"],
            meta["think"], meta["set"])


def load_runs() -> dict[tuple, dict]:
    """config -> {"meta": first header, "exps": set, "runs": [list of item dicts per repeat]}"""
    configs: dict[tuple, dict] = {}
    for path in sorted(RES.glob("*/*.jsonl")):
        lines = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
        if not lines or lines[0].get("type") != "meta" or len(lines) - 1 != lines[0]["n_items"]:
            continue
        if "embedder" not in lines[0]:  # other experiments (e.g. EHRSQL) have their own format and report
            continue
        meta = lines[0]
        key = config_key(meta)
        c = configs.setdefault(key, {"meta": meta, "exps": set(), "runs": {}})
        c["exps"].add(path.parent.name)
        c["runs"].setdefault(meta["repeat"], lines[1:])  # same config in two experiment folders: keep one copy
    for c in configs.values():
        c["runs"] = [c["runs"][r] for r in sorted(c["runs"])]
    return configs


def per_question(runs: list[list[dict]], metric: str, kind: str = "sql") -> dict[str, float]:
    scores = defaultdict(list)
    for run in runs:
        for e in run:
            if e["expected_kind"] == kind:
                scores[e["id"]].append(1.0 if e[metric] else 0.0)
    return {q: statistics.mean(v) for q, v in scores.items()}


def bootstrap_ci(values: list[float], seed: int = 7) -> tuple[float, float]:
    rng = random.Random(seed)
    n = len(values)
    means = sorted(sum(values[rng.randrange(n)] for _ in range(n)) / n for _ in range(BOOT))
    return means[int(0.025 * BOOT)], means[int(0.975 * BOOT) - 1]


def paired_diff_ci(a: dict, b: dict, seed: int = 11) -> tuple[float, float, float]:
    qs = sorted(set(a) & set(b))
    d = [a[q] - b[q] for q in qs]
    rng = random.Random(seed)
    n = len(d)
    means = sorted(sum(d[rng.randrange(n)] for _ in range(n)) / n for _ in range(BOOT))
    return sum(d) / n, means[int(0.025 * BOOT)], means[int(0.975 * BOOT) - 1]


def mcnemar_exact(a: dict, b: dict) -> tuple[int, int, float]:
    """Exact two-sided McNemar on majority-vote correctness (>= 0.5 of repeats)."""
    qs = sorted(set(a) & set(b))
    b01 = sum(1 for q in qs if a[q] >= 0.5 > b[q])  # a right, b wrong
    b10 = sum(1 for q in qs if b[q] >= 0.5 > a[q])
    n = b01 + b10
    if n == 0:
        return b01, b10, 1.0
    k = min(b01, b10)
    p = 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return b01, b10, min(1.0, p)


def holm(pvalues: dict) -> dict:
    items = sorted(pvalues.items(), key=lambda kv: kv[1])
    m, adjusted, running = len(items), {}, 0.0
    for i, (key, p) in enumerate(items):
        running = max(running, min(1.0, (m - i) * p))
        adjusted[key] = running
    return adjusted


def pct(x):
    return "" if x is None else f"{100 * x:.1f}"


def summarise(configs: dict) -> list[dict]:
    rows = []
    base_key = config_key({**BASELINE})
    base = configs.get(base_key)
    base_q = per_question(base["runs"], PRIMARY) if base else None
    for key, c in configs.items():
        m, runs = c["meta"], c["runs"]
        row = {"exp": ",".join(sorted(c["exps"])), "engine": m.get("engine", "ollama"), "llm": m["llm"], "embedder": m["embedder"], "context": m["context"],
               "top_k": m["top_k"], "num_ctx": m["num_ctx"], "think": m["think"], "set": m["set"], "repeats": len(runs),
               "family": m.get("family"), "group": m.get("group"),
               "params_b": (m["model"].get("parameter_count") or 0) / 1e9 or None,
               "parameter_size": m["model"].get("parameter_size"), "quant": m["model"].get("quantization"),
               "vram_gb": round((m.get("warm") or {}).get("memory", {}).get("vram_bytes", 0) / 2**30, 2) or None,
               "n_answerable": len(per_question(runs, PRIMARY))}
        for metric in METRICS:
            q = per_question(runs, metric)
            vals = list(q.values())
            row[metric] = sum(vals) / len(vals) if vals else None
            if metric == PRIMARY and vals:
                row["ci_lo"], row["ci_hi"] = bootstrap_ci(vals)
                row["run_sd"] = statistics.pstdev([statistics.mean(1.0 if e[metric] else 0.0 for e in r if e["expected_kind"] == "sql") for r in runs]) if len(runs) > 1 else 0.0
                flips = sum(1 for v in vals if 0 < v < 1)
                row["unstable_q"] = flips / len(vals)
        ab = per_question(runs, "ex", kind="abstain")
        row["abstain_acc"] = sum(ab.values()) / len(ab) if ab else None
        # false abstentions on answerable questions
        row["false_abstain"] = statistics.mean(sum(1 for e in r if e["expected_kind"] == "sql" and e["verdict"] == "abstained") / max(1, row["n_answerable"]) for r in runs)
        secs = [e["seconds"] for r in runs for e in r]
        row["median_s"] = statistics.median(secs)
        row["p90_s"] = sorted(secs)[int(0.9 * len(secs)) - 1]
        toks = [e["stats"]["output_tokens"] / e["stats"]["gen_s"] for r in runs for e in r
                if e.get("stats") and e["stats"].get("gen_s") and e["stats"].get("output_tokens")]
        row["tok_per_s"] = statistics.median(toks) if toks else None
        ptoks = [e["stats"]["prompt_tokens"] for r in runs for e in r if e.get("stats") and e["stats"].get("prompt_tokens")]
        row["prompt_tokens"] = statistics.median(ptoks) if ptoks else None
        verdicts = Counter(e["verdict"] for r in runs for e in r if e["expected_kind"] == "sql")
        total = sum(verdicts.values())
        for v in ("mismatch", "rejected", "exec_error", "abstained", "no_result"):
            row[f"err_{v}"] = verdicts.get(v, 0) / total
        cats = defaultdict(list)
        for r in runs:
            for e in r:
                if e["expected_kind"] == "sql":
                    cats[e["category"]].append(1.0 if e[PRIMARY] else 0.0)
        for cat, v in cats.items():
            row[f"cat_{cat}"] = statistics.mean(v)
        if base_q is not None and key != base_key and m["set"] == BASELINE["set"]:
            q = per_question(runs, PRIMARY)
            row["diff"], row["diff_lo"], row["diff_hi"] = paired_diff_ci(q, base_q)
            row["wins"], row["losses"], row["p_mcnemar"] = mcnemar_exact(q, base_q)
        rows.append(row)
    # Holm correction within each experiment folder (comparisons against the baseline)
    by_exp = defaultdict(dict)
    for i, r in enumerate(rows):
        if r.get("p_mcnemar") is not None:
            for exp in r["exp"].split(","):
                by_exp[exp][i] = r["p_mcnemar"]
    for exp, ps in by_exp.items():
        for i, p in holm(ps).items():
            rows[i][f"p_holm"] = max(rows[i].get("p_holm", 0), p)
    return rows


def write_csv(rows: list[dict], path: Path) -> None:
    keys = sorted({k for r in rows for k in r}, key=lambda k: (not k[0].isalpha(), k))
    lead = ["exp", "llm", "embedder", "context", "top_k", "num_ctx", "think", "set"]
    keys = lead + [k for k in keys if k not in lead]
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)


def md_table(rows: list[dict], cols: list[tuple[str, str, callable]]) -> str:
    head = "| " + " | ".join(c[0] for c in cols) + " |\n|" + "|".join("---" for _ in cols) + "|\n"
    return head + "".join("| " + " | ".join(c[2](r) for c in cols) + " |\n" for r in rows)


def fmt_p(p):
    if p is None:
        return ""
    return "<0.001" if p < 0.001 else f"{p:.3f}"


def model_cols(label="Model"):
    return [
        (label, "llm", lambda r: f"`{r['llm']}`"),
        ("Params", "params_b", lambda r: r["parameter_size"] or ""),
        ("Quant", "quant", lambda r: r["quant"] or ""),
        ("TS-R % [95% CI]", "tsr", lambda r: f"**{pct(r['tsr'])}** [{pct(r.get('ci_lo'))}, {pct(r.get('ci_hi'))}]"),
        ("EX %", "ex", lambda r: pct(r["ex"])),
        ("EX-R %", "exr", lambda r: pct(r["exr"])),
        ("TS %", "ts", lambda r: pct(r["ts"])),
        ("Abstain %", "abstain_acc", lambda r: pct(r["abstain_acc"])),
        ("Δ vs base (pp)", "diff", lambda r: "" if r.get("diff") is None else f"{100 * r['diff']:+.1f} [{100 * r['diff_lo']:+.1f}, {100 * r['diff_hi']:+.1f}]"),
        ("p (Holm)", "p_holm", lambda r: fmt_p(r.get("p_holm"))),
        ("Median s", "median_s", lambda r: f"{r['median_s']:.2f}"),
        ("VRAM GB", "vram_gb", lambda r: "" if r["vram_gb"] is None else f"{r['vram_gb']:.1f}"),
        ("Unstable q %", "unstable_q", lambda r: pct(r.get("unstable_q"))),
    ]


def figures(rows: list[dict], retrieval: list[dict]) -> list[str]:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    FIG.mkdir(parents=True, exist_ok=True)
    made = []
    core = [r for r in rows if r["set"] == "test_v2" and r["embedder"] == BASELINE["embedder"]
            and r["context"] == "schema_plus_examples" and r["top_k"] == 5 and r["num_ctx"] == 8192 and r["params_b"]]
    palette = {}
    colors = ["#2a6fdb", "#e0663a", "#2f9e6e", "#8e5bd6", "#c9a227", "#d6457a", "#4bb3c9", "#7a7a7a", "#a0522d", "#1b1b1b"]

    def color(fam):
        if fam not in palette:
            palette[fam] = colors[len(palette) % len(colors)]
        return palette[fam]

    # 1. accuracy vs parameters
    fig, ax = plt.subplots(figsize=(8, 5))
    for r in core:
        marker = "^" if r["think"] not in ("off", "omit") else ("s" if r["quant"] and r["quant"] not in ("Q4_K_M",) else "o")
        ax.errorbar(r["params_b"], 100 * r["tsr"], yerr=[[100 * (r["tsr"] - r["ci_lo"])], [100 * (r["ci_hi"] - r["tsr"])]],
                    fmt=marker, color=color(r["family"]), capsize=2, ms=6, alpha=.9)
        ax.annotate(r["llm"] + ("" if r["think"] in ("off", "omit") else " (think)"), (r["params_b"], 100 * r["tsr"]),
                    fontsize=6.5, xytext=(4, 2), textcoords="offset points")
    ax.set_xscale("log")
    ax.set_xlabel("Total parameters (billions, log scale)")
    ax.set_ylabel("TS-R accuracy (%)")
    ax.set_title("Accuracy vs model size (o = Q4, s = higher precision, ^ = thinking)")
    for fam, col in palette.items():
        ax.plot([], [], "o", color=col, label=fam)
    ax.legend(fontsize=7, ncol=2, loc="lower right")
    ax.grid(alpha=.3)
    fig.tight_layout()
    fig.savefig(FIG / "accuracy_vs_params.png", dpi=200)
    made.append("accuracy_vs_params.png")
    plt.close(fig)

    # 2. accuracy vs latency (Pareto)
    fig, ax = plt.subplots(figsize=(8, 5))
    pts = sorted(core, key=lambda r: r["median_s"])
    best, front = -1, []
    for r in pts:
        if r["tsr"] > best:
            best = r["tsr"]
            front.append(r)
    for r in core:
        ax.scatter(r["median_s"], 100 * r["tsr"], color=color(r["family"]), s=30)
        ax.annotate(r["llm"] + ("" if r["think"] in ("off", "omit") else " (think)"), (r["median_s"], 100 * r["tsr"]),
                    fontsize=6.5, xytext=(4, 2), textcoords="offset points")
    ax.plot([r["median_s"] for r in front], [100 * r["tsr"] for r in front], "--", color="#444", lw=1, label="Pareto front")
    ax.set_xscale("log")
    ax.set_xlabel("Median seconds per question (RTX 5090, log scale)")
    ax.set_ylabel("TS-R accuracy (%)")
    ax.set_title("Accuracy vs latency")
    ax.legend(fontsize=8)
    ax.grid(alpha=.3)
    fig.tight_layout()
    fig.savefig(FIG / "accuracy_vs_latency.png", dpi=200)
    made.append("accuracy_vs_latency.png")
    plt.close(fig)

    # 3. embedders: retrieval nDCG@5 vs downstream accuracy
    emb_rows = {r["embedder"]: r for r in rows if r["llm"] == BASELINE["llm"] and r["context"] == "schema_plus_examples"
                and r["top_k"] == 5 and r["num_ctx"] == 8192 and r["think"] == "off" and r["set"] == "test_v2"}
    if retrieval and emb_rows:
        fig, ax = plt.subplots(figsize=(7, 4.5))
        for rv in retrieval:
            r = emb_rows.get(rv["embedder"])
            if not r:
                continue
            ax.errorbar(rv["summary"]["ndcg@5"], 100 * r["tsr"], yerr=[[100 * (r["tsr"] - r["ci_lo"])], [100 * (r["ci_hi"] - r["tsr"])]],
                        fmt="o", capsize=2, color="#2a6fdb")
            ax.annotate(rv["embedder"], (rv["summary"]["ndcg@5"], 100 * r["tsr"]), fontsize=7, xytext=(4, 2), textcoords="offset points")
        ax.set_xlabel("Retrieval nDCG@5 (structural relevance)")
        ax.set_ylabel(f"TS-R accuracy with {BASELINE['llm']} (%)")
        ax.set_title("Embedding model: retrieval quality vs end accuracy")
        ax.grid(alpha=.3)
        fig.tight_layout()
        fig.savefig(FIG / "embedders.png", dpi=200)
        made.append("embedders.png")
        plt.close(fig)

    # 4. RAG ablation: accuracy vs number of examples, per model size
    abl = [r for r in rows if r["set"] == "test_v2" and r["embedder"] == BASELINE["embedder"] and r["num_ctx"] == 8192
           and r["think"] == "off" and r["llm"] in ("qwen3.5:0.8b", "qwen3.5:4b", "qwen3.5:27b")]
    if abl:
        fig, ax = plt.subplots(figsize=(7, 4.5))
        for llm in ("qwen3.5:0.8b", "qwen3.5:4b", "qwen3.5:27b"):
            for ctxname, style in (("schema_plus_examples", "-o"), ("examples_only", "--s")):
                pts = sorted((r["top_k"], r["tsr"]) for r in abl if r["llm"] == llm and r["context"] == ctxname)
                so = [r for r in abl if r["llm"] == llm and r["context"] == "schema_only"]
                if ctxname == "schema_plus_examples" and so:
                    pts = [(0, so[0]["tsr"])] + pts
                if pts:
                    ax.plot([p[0] for p in pts], [100 * p[1] for p in pts], style, label=f"{llm} {ctxname}", ms=4)
        ax.set_xlabel("Retrieved examples (k); k=0 is schema only")
        ax.set_ylabel("TS-R accuracy (%)")
        ax.set_title("RAG ablation by model size")
        ax.legend(fontsize=7)
        ax.grid(alpha=.3)
        fig.tight_layout()
        fig.savefig(FIG / "rag_ablation.png", dpi=200)
        made.append("rag_ablation.png")
        plt.close(fig)

    # 5. per-category heatmap for the core models
    cats = ["single_table", "aggregation", "dates", "relative_dates", "join_2", "join_3plus", "left_join", "conditional"]
    hm = sorted(core, key=lambda r: r["tsr"])
    if hm:
        import numpy as np
        data = np.array([[100 * r.get(f"cat_{c}", float("nan")) for c in cats] for r in hm])
        fig, ax = plt.subplots(figsize=(9, 0.32 * len(hm) + 1.5))
        im = ax.imshow(data, aspect="auto", cmap="viridis", vmin=0, vmax=100)
        ax.set_xticks(range(len(cats)), cats, rotation=30, ha="right", fontsize=8)
        ax.set_yticks(range(len(hm)), [r["llm"] + ("" if r["think"] in ("off", "omit") else " (think)") for r in hm], fontsize=7)
        for i in range(len(hm)):
            for j in range(len(cats)):
                ax.text(j, i, f"{data[i, j]:.0f}", ha="center", va="center", fontsize=6,
                        color="white" if data[i, j] < 60 else "black")
        fig.colorbar(im, ax=ax, label="TS-R %")
        ax.set_title("Accuracy by question category")
        fig.tight_layout()
        fig.savefig(FIG / "category_heatmap.png", dpi=200)
        made.append("category_heatmap.png")
        plt.close(fig)
    return made


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    configs = load_runs()
    rows = summarise(configs)
    write_csv(rows, OUT / "all_configs.csv")
    retrieval = [json.loads(p.read_text()) for p in sorted((RES / "retrieval").glob("*.json"))]

    def pick(exp_prefix):
        return sorted([r for r in rows if any(e.startswith(exp_prefix) for e in r["exp"].split(","))],
                      key=lambda r: (r["params_b"] or 0, r["llm"]))

    base = next((r for r in rows if config_key({**BASELINE, "llm": r["llm"]}) == config_key(
        {"llm": r["llm"], "embedder": r["embedder"], "context": r["context"], "top_k": r["top_k"],
         "num_ctx": r["num_ctx"], "think": r["think"], "set": r["set"]}) and r["llm"] == BASELINE["llm"]), None)
    md = ["# Experiment results (auto-generated by `python -m experiments.analyze`)\n",
          "Primary metric **TS-R**: relaxed numeric comparison, must match the reference on the original and the "
          "perturbed test-suite database; answerable questions of `evaluation/test_set_v2.json` (125), averaged over "
          "repeats. Δ = paired difference to the baseline with 95% bootstrap CI; p = exact McNemar test on majority "
          "votes, Holm-corrected within each experiment. Abstain % = correct refusals on the 10 unanswerable questions.\n"]
    if base:
        md.append(f"Baseline: `{BASELINE['llm']}` + `{BASELINE['embedder']}`, schema + top-5 examples, 8192 tokens: "
                  f"TS-R {pct(base['tsr'])}% [{pct(base['ci_lo'])}, {pct(base['ci_hi'])}].\n")
    sections = [("E1 — Model size (Qwen3.5 family)", "E1_size"), ("E2 — Model family (3–9B)", "E2_family"),
                ("E3 — Code / SQL specialisation", "E3_code"), ("E4 — Larger general models", "E4_large"),
                ("E5 — Quantization", "E5_quant"), ("E6 — Reasoning (thinking on)", "E6_reasoning")]
    for title, prefix in sections:
        sel = [r for r in pick(prefix) if r["set"] == "test_v2"]
        if sel:
            md.append(f"\n## {title}\n\n" + md_table(sel, model_cols()))
    emb = [r for r in pick("E7_embedding")]
    if emb or retrieval:
        md.append("\n## E7 — Embedding model\n")
        by_tag = {r["embedder"]: r for r in emb}
        rv_rows = []
        for rv in retrieval:
            s = rv["summary"]
            r = by_tag.get(rv["embedder"], {})
            rv_rows.append({"e": rv["embedder"], "dim": rv["index"]["dimension"], "s": s, "r": r})
        md.append(md_table(rv_rows, [
            ("Embedder", "", lambda x: f"`{x['e']}`"), ("Dim", "", lambda x: str(x["dim"])),
            ("nDCG@5", "", lambda x: f"{x['s']['ndcg@5']:.3f}"), ("P@5", "", lambda x: f"{x['s']['p@5']:.3f}"),
            ("Recall₂@5", "", lambda x: f"{x['s']['recall2@5']:.3f}"), ("MRR", "", lambda x: f"{x['s']['mrr']:.3f}"),
            ("TableCov@5", "", lambda x: f"{x['s']['table_cov@5']:.3f}"), ("ColCov@5", "", lambda x: f"{x['s']['col_cov@5']:.3f}"),
            ("Query ms", "", lambda x: str(x["s"]["median_query_ms"])),
            ("TS-R % (qwen3.5:4b)", "", lambda x: "" if not x["r"] else f"**{pct(x['r']['tsr'])}** [{pct(x['r']['ci_lo'])}, {pct(x['r']['ci_hi'])}]"),
            ("Δ vs nomic (pp)", "", lambda x: "" if not x["r"] or x["r"].get("diff") is None else f"{100 * x['r']['diff']:+.1f}"),
            ("p (Holm)", "", lambda x: "" if not x["r"] else fmt_p(x["r"].get("p_holm"))),
        ]))
    abl = [r for r in pick("E8_rag")] + [r for r in rows if r["llm"] in ("qwen3.5:0.8b", "qwen3.5:27b") and "E1_size" in r["exp"]]
    if abl:
        abl = sorted({id(r): r for r in abl}.values(), key=lambda r: (r["params_b"] or 0, r["context"], r["top_k"]))
        md.append("\n## E8 — RAG ablation (context type × number of examples)\n\n" + md_table(abl, [
            ("Model", "", lambda r: f"`{r['llm']}`"), ("Context", "", lambda r: r["context"]), ("k", "", lambda r: str(r["top_k"])),
            ("TS-R % [95% CI]", "", lambda r: f"**{pct(r['tsr'])}** [{pct(r.get('ci_lo'))}, {pct(r.get('ci_hi'))}]"),
            ("EX %", "", lambda r: pct(r["ex"])), ("Prompt tokens", "", lambda r: str(int(r["prompt_tokens"] or 0))),
            ("Median s", "", lambda r: f"{r['median_s']:.2f}"),
            ("Δ vs base (pp)", "", lambda r: "" if r.get("diff") is None else f"{100 * r['diff']:+.1f}"),
            ("p (Holm)", "", lambda r: fmt_p(r.get("p_holm")))]))
    win = pick("E9_window")
    if win:
        md.append("\n## E9 — Context window (production context)\n\n" + md_table(win + ([base] if base else []), [
            ("Model", "", lambda r: f"`{r['llm']}`"), ("Context", "", lambda r: r["context"]), ("num_ctx", "", lambda r: str(r["num_ctx"])),
            ("TS-R %", "", lambda r: pct(r["tsr"])), ("EX %", "", lambda r: pct(r["ex"])),
            ("Median s", "", lambda r: f"{r['median_s']:.2f}")]))
    rq2 = [r for r in rows if r["set"] == "rq2"]
    if rq2:
        md.append("\n## Phase 3 comparability — the 31 RQ2 questions\n\n" + md_table(sorted(rq2, key=lambda r: r["params_b"] or 0), [
            ("Model", "", lambda r: f"`{r['llm']}`"), ("EX % (Phase 3 metric)", "", lambda r: pct(r["ex"])),
            ("TS-R %", "", lambda r: pct(r["tsr"])), ("Median s", "", lambda r: f"{r['median_s']:.2f}")]))
    # error taxonomy and categories for the core set
    core = [r for r in rows if r["set"] == "test_v2" and r["embedder"] == BASELINE["embedder"] and r["context"] == "schema_plus_examples"
            and r["top_k"] == 5 and r["num_ctx"] == 8192]
    core = sorted(core, key=lambda r: -r["tsr"])
    if core:
        md.append("\n## Error types (share of answerable attempts)\n\n" + md_table(core, [
            ("Model", "", lambda r: f"`{r['llm']}`" + ("" if r["think"] in ("off", "omit") else " (think)")),
            ("TS-R %", "", lambda r: pct(r["tsr"])), ("Wrong result %", "", lambda r: pct(r["err_mismatch"])),
            ("Rejected by validator %", "", lambda r: pct(r["err_rejected"])), ("MySQL error %", "", lambda r: pct(r["err_exec_error"])),
            ("Abstained %", "", lambda r: pct(r["err_abstained"])), ("No output %", "", lambda r: pct(r["err_no_result"])),
            ("EX→TS loss (pp)", "", lambda r: f"{100 * (r['exr'] - r['tsr']):.1f}")]))
        cats = ["single_table", "aggregation", "dates", "relative_dates", "join_2", "join_3plus", "left_join", "conditional"]
        md.append("\n## TS-R by question category (%)\n\n" + md_table(core, [
            ("Model", "", lambda r: f"`{r['llm']}`" + ("" if r["think"] in ("off", "omit") else " (think)"))] +
            [(c, "", (lambda c: lambda r: pct(r.get(f"cat_{c}")))(c)) for c in cats]))
    made = figures(rows, retrieval)
    md.append("\n## Figures\n\n" + "".join(f"![{m}](results/figures/{m})\n\n" for m in made))
    (ROOT / "experiments" / "RESULTS.md").write_text("\n".join(md))
    print(f"{len(rows)} configurations; wrote experiments/RESULTS.md, {OUT.relative_to(ROOT)}/all_configs.csv, {len(made)} figures")


if __name__ == "__main__":
    main()
