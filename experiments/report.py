"""Paper tables for the approved plan (vLLM runs): comparisons only within one model family.

    python -m experiments.report

Comparisons (each paired on the same questions; exact McNemar on majority votes, Holm-corrected within
each comparison group; Δ with 95% paired bootstrap CI):
  size        each model vs the next smaller model of the same family (Qwen3.5, Qwen2.5-Coder, Gemma 4), all FP8
  precision   BF16 vs FP8, same Qwen3.5 model
  thinking    thinking on vs off, same Qwen3.5 model (FP8)
  embedding   Qwen3-Embedding 0.6B/4B/8B vs nomic (production), LLM fixed (Qwen3.5-4B FP8)
  rag         each context configuration vs schema + top-5 examples (production setting), LLM fixed
  window      production context at 4096 vs 8192 tokens
  engine      the same model on Ollama vs vLLM (bridge to the Phase 3 / production engine)
Writes experiments/RESULTS.md, experiments/results/summary/vllm_configs.csv, figures in results/figures/.
"""

import json
import statistics
from pathlib import Path

from experiments.analyze import (FIG, OUT, RES, bootstrap_ci, fmt_p, holm, load_runs, mcnemar_exact, md_table,
                                 paired_diff_ci, pct, per_question, write_csv)

ROOT = Path(__file__).resolve().parent.parent
M = "tsr"
FAMILIES = {
    "Qwen3.5": ["Qwen3.5-0.8B@fp8", "Qwen3.5-2B@fp8", "Qwen3.5-4B@fp8", "Qwen3.5-9B@fp8", "Qwen3.5-27B@fp8"],
    "Qwen2.5-Coder": ["Qwen2.5-Coder-1.5B@fp8", "Qwen2.5-Coder-3B@fp8", "Qwen2.5-Coder-7B@fp8", "Qwen2.5-Coder-14B@fp8"],
    "Gemma 4": ["Gemma4-E2B@fp8", "Gemma4-E4B@fp8", "Gemma4-12b@fp8"],
}
BASE = dict(engine="vllm", llm="Qwen3.5-4B@fp8", embedder="nomic-embed-text:v1.5", context="schema_plus_examples",
            top_k=5, num_ctx=8192, think="off", set="test_v2")


def key(**kw):
    c = {**BASE, **kw}
    return (c["engine"], c["llm"], c["embedder"], c["context"], c["top_k"], c["num_ctx"], c["think"], c["set"])


def stats(c: dict | None) -> dict | None:
    if not c:
        return None
    runs, meta = c["runs"], c["meta"]
    out = {"meta": meta, "repeats": len(runs)}
    for metric in ("ex", "exr", "ts", "tsr"):
        q = per_question(runs, metric)
        out[metric] = sum(q.values()) / len(q)
        out[f"q_{metric}"] = q
    out["ci"] = bootstrap_ci(list(out["q_tsr"].values()))
    ab = per_question(runs, "ex", kind="abstain")
    out["abstain"] = sum(ab.values()) / len(ab) if ab else None
    out["run_acc"] = [statistics.mean(1.0 if e[M] else 0.0 for e in r if e["expected_kind"] == "sql") for r in runs]
    out["unstable"] = sum(1 for v in out["q_tsr"].values() if 0 < v < 1) / len(out["q_tsr"])
    out["wall"] = statistics.median([0] if "batch_wall_seconds" not in meta else [meta["batch_wall_seconds"]])
    out["weights_gib"] = (meta.get("memory") or {}).get("weights_gib")
    secs = [e["seconds"] for r in runs for e in r]
    out["median_s"] = statistics.median(secs)
    toks = [e["stats"]["output_tokens"] for r in runs for e in r if e.get("stats") and e["stats"].get("output_tokens")]
    out["out_tokens"] = statistics.median(toks) if toks else None
    cats = {}
    for r in runs:
        for e in r:
            if e["expected_kind"] == "sql":
                cats.setdefault(e["category"], []).append(1.0 if e[M] else 0.0)
    out["cats"] = {k: statistics.mean(v) for k, v in cats.items()}
    sql = [e for r in runs for e in r if e["expected_kind"] == "sql"]
    cut = [e for e in sql if "token limit" in (e.get("detail") or "")]
    out["truncated"] = len(cut) / len(sql)
    done = [e for e in sql if e not in cut]
    out["acc_completed"] = sum(1 for e in done if e[M]) / len(done) if done else None
    lat = RES / "latency" / f"{meta['llm'].replace(':', '_').replace('.', '-').replace('/', '_')}.json"
    out["latency"] = json.loads(lat.read_text())["median_s"] if lat.exists() and meta.get("engine") == "vllm" else None
    return out


def compare(a: dict, b: dict) -> dict:
    d, lo, hi = paired_diff_ci(a["q_tsr"], b["q_tsr"])
    w, l, p = mcnemar_exact(a["q_tsr"], b["q_tsr"])
    return {"diff": d, "lo": lo, "hi": hi, "wins": w, "losses": l, "p": p}


def corrected(rows: list[dict]) -> None:
    ps = {i: r["cmp"]["p"] for i, r in enumerate(rows) if r.get("cmp")}
    for i, p in holm(ps).items():
        rows[i]["cmp"]["p_holm"] = p


def acc(s):
    return f"**{pct(s[M])}** [{pct(s['ci'][0])}, {pct(s['ci'][1])}]"


def delta(r):
    c = r.get("cmp")
    if not c:
        return ""
    return f"{100 * c['diff']:+.1f} [{100 * c['lo']:+.1f}, {100 * c['hi']:+.1f}] ({c['wins']}↑/{c['losses']}↓)"


COMMON = [("TS-R % [95% CI]", "", lambda r: acc(r["s"])), ("EX %", "", lambda r: pct(r["s"]["ex"])),
          ("EX-R %", "", lambda r: pct(r["s"]["exr"])), ("TS %", "", lambda r: pct(r["s"]["ts"])),
          ("Abstain %", "", lambda r: pct(r["s"]["abstain"]))]
CMP = [("Δ TS-R pp [95% CI] (q won/lost)", "", delta), ("p (Holm)", "", lambda r: fmt_p((r.get("cmp") or {}).get("p_holm")))]
COST = [("Latency s (1 request)", "", lambda r: "" if r["s"]["latency"] is None else f"{r['s']['latency']:.2f}"),
        ("Weights GiB", "", lambda r: "" if not r["s"]["weights_gib"] else f"{r['s']['weights_gib']:.1f}"),
        ("Unstable q %", "", lambda r: pct(r["s"]["unstable"]))]


def main() -> None:
    configs = load_runs()
    S = {k: stats(v) for k, v in configs.items()}
    md = ["# Results — model comparison within families (auto-generated by `python -m experiments.report`)\n",
          "Engine vLLM 0.29 on one RTX 5090 (32 GB). Test set: `evaluation/test_set_v2.json`, 125 answerable + 10 "
          "unanswerable questions; 3 repeats per configuration. **TS-R** (primary): result must match the reference on "
          "the original and the perturbed database, numbers compared up to rounding. EX = Phase 3 metric (exact, "
          "original database). Δ = paired difference with 95% bootstrap CI and the number of questions won/lost; "
          "p = exact McNemar on majority votes, Holm-corrected within each table. Latency = median of 25 single "
          "requests (no batching).\n"]
    csv_rows, figdata = [], {}

    # 1. size within each family
    md.append("\n## 1. Model size within each family (all FP8; each row compared with the next smaller model)\n")
    for fam, labels in FAMILIES.items():
        rows, prev = [], None
        for lab in labels:
            s = S.get(key(llm=lab))
            if not s:
                continue
            r = {"label": lab, "s": s}
            if prev:
                r["cmp"] = compare(s, prev)
                r["vs"] = prev["meta"]["llm"]
            rows.append(r)
            prev = s
        corrected(rows)
        figdata[fam] = rows
        if rows:
            md.append(f"\n### {fam}\n\n" + md_table(rows, [("Model", "", lambda r: f"`{r['label']}`"),
                      ("Params (B)", "", lambda r: f"{r['s']['meta']['model']['parameter_count'] / 1e9:g}")] + COMMON +
                      [("Compared with", "", lambda r: f"`{r.get('vs', '')}`" if r.get("vs") else "")] + CMP + COST))
        csv_rows += [{"table": "size", "family": fam, "model": r["label"], "tsr": r["s"][M], "ex": r["s"]["ex"],
                      **({"diff": r["cmp"]["diff"], "p_holm": r["cmp"].get("p_holm")} if r.get("cmp") else {})} for r in rows]

    # 2. precision
    rows = []
    for size in ("0.8B", "2B", "4B", "9B"):
        b, f = S.get(key(llm=f"Qwen3.5-{size}@bf16")), S.get(key(llm=f"Qwen3.5-{size}@fp8"))
        if b and f:
            rows.append({"label": f"Qwen3.5-{size}", "s": b, "f": f, "cmp": compare(f, b)})
    corrected(rows)
    if rows:
        md.append("\n## 2. Precision: FP8 vs BF16 (same weights; Δ = FP8 − BF16)\n\n" + md_table(rows, [
            ("Model", "", lambda r: f"`{r['label']}`"), ("BF16 TS-R %", "", lambda r: acc(r["s"])),
            ("FP8 TS-R %", "", lambda r: acc(r["f"])),
            ("BF16 weights GiB", "", lambda r: f"{r['s']['weights_gib'] or 0:.1f}"),
            ("FP8 weights GiB", "", lambda r: f"{r['f']['weights_gib'] or 0:.1f}")] + CMP))

    # 3. thinking
    rows = []
    for size in ("4B", "9B", "27B"):
        on = S.get(key(llm=f"Qwen3.5-{size}@fp8", think="on", num_ctx=16384))
        off = S.get(key(llm=f"Qwen3.5-{size}@fp8"))
        if on and off:
            rows.append({"label": f"Qwen3.5-{size}@fp8", "s": on, "off": off, "cmp": compare(on, off)})
    corrected(rows)
    if rows:
        md.append("\n## 3. Reasoning: thinking on vs off (same model; Δ = on − off)\n\n" + md_table(rows, [
            ("Model", "", lambda r: f"`{r['label']}`"), ("Off TS-R %", "", lambda r: acc(r["off"])),
            ("On TS-R %", "", lambda r: acc(r["s"])),
            ("Output tokens off → on (median)", "", lambda r: f"{r['off']['out_tokens']:.0f} → {r['s']['out_tokens']:.0f}"),
            ("Median s per question (batched) off → on", "", lambda r: f"{r['off']['median_s']:.1f} → {r['s']['median_s']:.1f}"),
            ("Hit 4096-token limit % (on)", "", lambda r: pct(r["s"]["truncated"])),
            ("On TS-R % of completed answers", "", lambda r: pct(r["s"]["acc_completed"]))] + CMP))

    # 4. embeddings
    retrieval = {json.loads(p.read_text())["embedder"]: json.loads(p.read_text()) for p in (RES / "retrieval").glob("*.json")}
    base = S.get(key())
    rows = []
    for emb in ("nomic-embed-text:v1.5", "qwen3-embedding:0.6b", "qwen3-embedding:4b", "qwen3-embedding:8b"):
        s = S.get(key(embedder=emb))
        if s:
            rows.append({"label": emb, "s": s, "rv": retrieval.get(emb, {}).get("summary", {}),
                         **({"cmp": compare(s, base)} if emb != BASE["embedder"] else {})})
    corrected(rows)
    if rows:
        md.append("\n## 4. Embedding model (LLM fixed: Qwen3.5-4B FP8; Δ vs nomic, the production embedder)\n\n" + md_table(rows, [
            ("Embedder", "", lambda r: f"`{r['label']}`"), ("nDCG@5", "", lambda r: f"{r['rv'].get('ndcg@5', 0):.3f}"),
            ("P@5", "", lambda r: f"{r['rv'].get('p@5', 0):.3f}"), ("MRR", "", lambda r: f"{r['rv'].get('mrr', 0):.3f}"),
            ("Table cov@5", "", lambda r: f"{r['rv'].get('table_cov@5', 0):.3f}"),
            ("Query ms", "", lambda r: str(r["rv"].get("median_query_ms", "")))] + COMMON[:2] + CMP))
        others = sorted(retrieval.values(), key=lambda x: -x["summary"]["ndcg@5"])
        md.append("\nRetrieval only, all 10 embedders measured (structural relevance, 125 questions):\n\n" + md_table(
            [{"r": x} for x in others], [("Embedder", "", lambda r: f"`{r['r']['embedder']}`"),
                                         ("Dim", "", lambda r: str(r["r"]["index"]["dimension"])),
                                         ("nDCG@5", "", lambda r: f"{r['r']['summary']['ndcg@5']:.3f}"),
                                         ("P@5", "", lambda r: f"{r['r']['summary']['p@5']:.3f}"),
                                         ("MRR", "", lambda r: f"{r['r']['summary']['mrr']:.3f}"),
                                         ("Table cov@5", "", lambda r: f"{r['r']['summary']['table_cov@5']:.3f}")]))

    # 5. RAG ablation
    rows = []
    variants = [("none", 5), ("schema_only", 5)] + [("examples_only", k) for k in (1, 3, 5, 10)] + \
               [("schema_plus_examples", k) for k in (1, 3, 5, 10)] + [("production", 5)]
    for ctx, k in variants:
        s = S.get(key(context=ctx, top_k=k))
        if s:
            rows.append({"label": ctx, "k": k if "examples" in ctx or ctx == "production" else "-", "s": s,
                         **({"cmp": compare(s, base)} if (ctx, k) != ("schema_plus_examples", 5) else {})})
    corrected(rows)
    figdata["rag"] = rows
    if rows:
        md.append("\n## 5. RAG ablation (LLM Qwen3.5-4B FP8; Δ vs schema + top-5 examples)\n\n" + md_table(rows, [
            ("Context", "", lambda r: r["label"]), ("k", "", lambda r: str(r["k"]))] + COMMON[:2] + CMP))

    # 6. window
    w4, w8 = S.get(key(context="production", num_ctx=4096)), S.get(key(context="production"))
    if w4 and w8:
        rows = [{"label": "4096", "s": w4, "cmp": compare(w4, w8)}, {"label": "8192", "s": w8}]
        corrected(rows)
        md.append("\n## 6. Context window, production context (Δ = 4096 − 8192)\n\n" + md_table(rows, [
            ("num_ctx", "", lambda r: r["label"])] + COMMON[:2] + CMP))

    # 7. engine bridge and Phase 3 comparability
    rows = []
    pairs = [("Ollama Q4_K_M  vs  vLLM FP8", key(engine="ollama", llm="qwen3.5:4b"), key()),
             ("Ollama BF16  vs  vLLM BF16", key(engine="ollama", llm="qwen3.5:4b-bf16"), key(llm="Qwen3.5-4B@bf16"))]
    for name, a, b in pairs:
        if S.get(a) and S.get(b):
            rows.append({"label": name, "s": S[a], "v": S[b], "cmp": compare(S[a], S[b])})
    corrected(rows)
    if rows:
        md.append("\n## 7. Engine bridge: Qwen3.5-4B on Ollama (production engine) vs vLLM (Δ = Ollama − vLLM)\n\n" + md_table(rows, [
            ("Pair", "", lambda r: r["label"]), ("Ollama TS-R %", "", lambda r: acc(r["s"])),
            ("vLLM TS-R %", "", lambda r: acc(r["v"]))] + CMP))
    rows = [{"label": lab, "s": S[key(llm=lab, set="rq2")]} for lab in FAMILIES["Qwen3.5"] if S.get(key(llm=lab, set="rq2"))]
    if rows:
        md.append("\n## 8. Phase 3 comparability: the 31 RQ2 questions (Phase 3: qwen3.5:4b on CPU, EX 77.4%)\n\n" + md_table(rows, [
            ("Model", "", lambda r: f"`{r['label']}`"), ("EX % (Phase 3 metric)", "", lambda r: pct(r["s"]["ex"])),
            ("TS-R %", "", lambda r: pct(r["s"][M]))]))

    # end-to-end pipeline (Ollama, production engine) on the Phase 3 quality set
    e2e = []
    for path in sorted((ROOT / "evaluation" / "results").glob("quality_e2e_vllm_*.json")):
        d = json.loads(path.read_text())
        e2e.append({"model": d.get("model"), "file": path.name, **{k: d["summary"]["all"][k] for k in
                    ("routing_ok", "resolved_ok", "result_ok", "reply_ok")},
                    "heldout": d["summary"]["heldout"]["result_ok"], "median": d["summary"]["all"]["median_scored_seconds"]})
    if e2e:
        md.append("\n## 10. Complete MedLens pipeline (routing, clarification, guards, correction) on the Phase 3 quality "
                  "set, vLLM FP8 (Phase 3: qwen3.5:4b on CPU, 22/22 results)\n\n" + md_table(e2e, [
                      ("Model", "", lambda r: f"`{r['model']}`"), ("Correct route", "", lambda r: r["routing_ok"]),
                      ("Follow-up resolved", "", lambda r: r["resolved_ok"]), ("Result matches (all)", "", lambda r: r["result_ok"]),
                      ("Result matches (held-out)", "", lambda r: r["heldout"]), ("Reply on topic", "", lambda r: r["reply_ok"]),
                      ("Median s / scenario", "", lambda r: f"{r['median']:.2f}")]))

    # categories for the size series
    cats = ["single_table", "aggregation", "dates", "relative_dates", "join_2", "join_3plus", "left_join", "conditional"]
    rows = [r for fam in FAMILIES for r in figdata.get(fam, [])]
    if rows:
        md.append("\n## 9. TS-R by question category (%)\n\n" + md_table(rows, [("Model", "", lambda r: f"`{r['label']}`")] +
                  [(c, "", (lambda c: lambda r: pct(r["s"]["cats"].get(c)))(c)) for c in cats]))

    made = figures(figdata, retrieval, S)
    md.append("\n## Figures\n\n" + "".join(f"![{m}](results/figures/{m})\n\n" for m in made))
    (ROOT / "experiments" / "RESULTS.md").write_text("\n".join(md))
    OUT.mkdir(parents=True, exist_ok=True)
    write_csv(csv_rows or [{"table": "none"}], OUT / "vllm_size_tables.csv")
    print(f"wrote experiments/RESULTS.md ({len(S)} configurations), {len(made)} figures")


def figures(figdata, retrieval, S) -> list[str]:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    FIG.mkdir(parents=True, exist_ok=True)
    made = []
    fig, ax = plt.subplots(figsize=(7.5, 4.5))
    for fam, color in zip(FAMILIES, ("#2a6fdb", "#e0663a", "#2f9e6e")):
        rows = figdata.get(fam) or []
        if not rows:
            continue
        x = [r["s"]["meta"]["model"]["parameter_count"] / 1e9 for r in rows]
        y = [100 * r["s"][M] for r in rows]
        lo = [100 * (r["s"][M] - r["s"]["ci"][0]) for r in rows]
        hi = [100 * (r["s"]["ci"][1] - r["s"][M]) for r in rows]
        ax.errorbar(x, y, yerr=[lo, hi], fmt="-o", color=color, capsize=3, label=fam)
    ax.set_xscale("log")
    ax.set_xlabel("Parameters (billions, log scale)")
    ax.set_ylabel("TS-R accuracy (%) with 95% CI")
    ax.set_title("Accuracy vs size, within each family (FP8, vLLM)")
    ax.grid(alpha=.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(FIG / "size_within_family.png", dpi=200)
    plt.close(fig)
    made.append("size_within_family.png")

    rag = figdata.get("rag") or []
    if rag:
        fig, ax = plt.subplots(figsize=(7, 4.2))
        for ctx, style in (("examples_only", "--s"), ("schema_plus_examples", "-o")):
            pts = sorted((r["k"], r["s"][M]) for r in rag if r["label"] == ctx)
            ax.plot([p[0] for p in pts], [100 * p[1] for p in pts], style, label=ctx)
        for ctx, color in (("none", "#999"), ("schema_only", "#444"), ("production", "#c33")):
            r = next((r for r in rag if r["label"] == ctx), None)
            if r:
                ax.axhline(100 * r["s"][M], color=color, ls=":", lw=1, label=ctx)
        ax.set_xlabel("Retrieved examples (k)")
        ax.set_ylabel("TS-R accuracy (%)")
        ax.set_title("RAG ablation (Qwen3.5-4B FP8)")
        ax.grid(alpha=.3)
        ax.legend(fontsize=8)
        fig.tight_layout()
        fig.savefig(FIG / "rag_ablation.png", dpi=200)
        plt.close(fig)
        made.append("rag_ablation.png")

    pts = [(rv["summary"]["ndcg@5"], S.get(key(embedder=e)), e) for e, rv in retrieval.items()]
    pts = [p for p in pts if p[1]]
    if len(pts) > 1:
        fig, ax = plt.subplots(figsize=(6.5, 4))
        for x, s, e in pts:
            ax.errorbar(x, 100 * s[M], yerr=[[100 * (s[M] - s["ci"][0])], [100 * (s["ci"][1] - s[M])]], fmt="o", capsize=3)
            ax.annotate(e, (x, 100 * s[M]), fontsize=7, xytext=(4, 3), textcoords="offset points")
        ax.set_xlabel("Retrieval nDCG@5")
        ax.set_ylabel("TS-R accuracy (%)")
        ax.set_title("Embedding model: retrieval vs SQL accuracy")
        ax.grid(alpha=.3)
        fig.tight_layout()
        fig.savefig(FIG / "embedders.png", dpi=200)
        plt.close(fig)
        made.append("embedders.png")
    return made


if __name__ == "__main__":
    main()
