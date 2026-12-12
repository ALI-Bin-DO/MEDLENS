"""Figures of the paper (from experiments/results/paper_numbers.json, written by experiments.paper_tables).

    python -m experiments.paper_figures      # writes paper/figures/{pipeline,size_two_benchmarks,rag_ablation}.png
"""

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

from experiments.common import RESULTS_DIR

ROOT = Path(__file__).resolve().parent.parent
FIG = ROOT / "paper" / "figures"
FAM = {"Qwen3.5": (["Qwen3.5-0.8B@fp8", "Qwen3.5-2B@fp8", "Qwen3.5-4B@fp8", "Qwen3.5-9B@fp8", "Qwen3.5-27B@fp8"], [0.8, 2, 4, 9, 27]),
       "Qwen2.5-Coder": (["Qwen2.5-Coder-1.5B@fp8", "Qwen2.5-Coder-3B@fp8", "Qwen2.5-Coder-7B@fp8", "Qwen2.5-Coder-14B@fp8"], [1.5, 3, 7, 14]),
       "Gemma 4": (["Gemma4-E2B@fp8", "Gemma4-E4B@fp8", "Gemma4-12b@fp8"], [2, 4, 12])}
COLORS = ("#2a6fdb", "#e0663a", "#2f9e6e")


def pipeline() -> None:
    """MedLens pipeline as implemented in backend/app/services/chat_service.py (answer -> _classify -> _run -> _attempt)."""
    fig, ax = plt.subplots(figsize=(12, 3.5))
    ax.set_xlim(0, 120), ax.set_ylim(0, 34), ax.axis("off")

    def box(x, y, w, h, text, color="#eef3fb", size=7.4):
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.3,rounding_size=1.2", fc=color, ec="#333", lw=0.9))
        ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=size)

    def arrow(x1, y1, x2, y2, ls="-", text=None, tx=0, ty=0):
        ax.add_patch(FancyArrowPatch((x1, y1), (x2, y2), arrowstyle="-|>", mutation_scale=10, lw=1.1, color="#333", linestyle=ls))
        if text:
            ax.text((x1 + x2) / 2 + tx, (y1 + y2) / 2 + ty, text, fontsize=6.6, ha="center", color="#333")

    w, h, y = 11.6, 9.5, 20
    xs = [0.5 + 15 * k for k in range(8)]
    labels = ["User question\n(English)",
              "Intent routing\n(LLM) +\nclarification checks",
              "Context builder\nfull schema +\ntop-k chunks",
              "Local LLM\nSQL generation",
              "Validator\n(read-only subset,\njoin keys)",
              "Pre-execution\nrequest checks",
              "MySQL\nread-only\nexecution",
              "Answer: table,\nSQL, chart\n(no model call)"]
    colors = ["#eef3fb", "#fdebd8", "#eef3fb", "#fdebd8", "#eef3fb", "#eef3fb", "#eef3fb", "#e6f4ea"]
    for x, t, c in zip(xs, labels, colors):
        box(x, y, w, h, t, c)
    for a, b in zip(xs, xs[1:]):
        arrow(a + w + 0.4, y + h / 2, b - 0.4, y + h / 2)
    cx = lambda k: xs[k] + w / 2
    box(cx(2) - 8, 3, 16, 8.5, "Qdrant index: 268 chunks\n(schema, documentation,\nexamples)", "#f1f1f1", 6.9)
    arrow(cx(2), 11.9, cx(2), y - 0.4, text="embedder", tx=4.2)
    box(cx(6) - 7, 3, 14, 8.5, "Hospital data\n5 tables, 660 rows", "#f1f1f1", 6.9)
    arrow(cx(6), y - 0.4, cx(6), 11.9)
    corr_x = cx(4) - 3
    box(corr_x - 8, 3, 16, 8.5, "One correction attempt\n(rejection, failed check,\nor MySQL error)", "#fff4cc", 6.9)
    arrow(cx(4), y - 0.4, corr_x + 1, 11.9, ls="--")        # validator rejection
    arrow(cx(5), y - 0.4, corr_x + 6, 11.9, ls="--")        # failed request check
    arrow(cx(6) - 3.5, y - 0.4, corr_x + 8.3, 9.5, ls="--")  # MySQL error
    arrow(corr_x - 5, 11.9, cx(3), y - 0.4, ls="--")         # back to the LLM
    left, right = xs[2] - 1.2, xs[4] + w + 1.2
    ax.add_patch(FancyBboxPatch((left, 18.1), right - left, 13.4, boxstyle="round,pad=0.2,rounding_size=1.5", fc="none", ec="#888", lw=0.9, ls="--"))
    ax.text((left + right) / 2, 32.6, "Isolated in the controlled experiments", ha="center", fontsize=7.5, color="#555")
    fig.tight_layout()
    fig.savefig(FIG / "pipeline.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def size_two(d: dict) -> None:
    fig, axes = plt.subplots(1, 2, figsize=(10, 4), sharey=True)
    for ax, title, table in ((axes[0], "MedLens test set (135 questions)", d["size"]),
                             (axes[1], "EHRSQL 2024 test set (1,167 questions)", d["ehrsql_size"])):
        for (fam, (labels, params)), c in zip(FAM.items(), COLORS):
            ys = [table[l] for l in labels]
            ax.errorbar(params, [100 * y["acc"] for y in ys],
                        yerr=[[100 * (y["acc"] - y["lo"]) for y in ys], [100 * (y["hi"] - y["acc"]) for y in ys]],
                        fmt="-o", color=c, capsize=3, label=fam)
        ax.set_xscale("log")
        ax.set_xticks([1, 2, 4, 8, 16, 27])
        ax.set_xticklabels(["1", "2", "4", "8", "16", "27"])
        ax.set_title(title, fontsize=10)
        ax.set_xlabel("Parameters (billions, log scale)")
        ax.grid(alpha=.3)
    axes[0].set_ylabel("Accuracy (%) with 95% CI")
    axes[0].legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(FIG / "size_two_benchmarks.png", dpi=300)
    plt.close(fig)


def rag(d: dict) -> None:
    r = d["rag"]
    fig, ax = plt.subplots(figsize=(7, 4.2))
    for ctx, style, name in (("examples_only", "--s", "Examples only"), ("schema_plus_examples", "-o", "Schema + examples")):
        pts = sorted((int(k.split("|")[1]), v["acc"]) for k, v in r.items() if k.startswith(ctx + "|"))
        ax.plot([p[0] for p in pts], [100 * p[1] for p in pts], style, label=name)
    for k, color, name in (("none|5", "#999", "No context"), ("schema_only|5", "#444", "Schema only"),
                           ("production|5", "#c33", "Production context (k = 5)")):
        ax.axhline(100 * r[k]["acc"], color=color, ls=":", lw=1.2, label=name)
    ax.set_xlabel("Number of retrieved examples (k)")
    ax.set_ylabel("Accuracy (%)")
    ax.set_xticks([1, 3, 5, 10])
    ax.grid(alpha=.3)
    ax.set_ylim(20, 100)
    ax.legend(fontsize=8, loc="center right", bbox_to_anchor=(1.0, 0.42))
    fig.tight_layout()
    fig.savefig(FIG / "rag_ablation.png", dpi=300)
    plt.close(fig)


def main() -> None:
    d = json.loads((RESULTS_DIR / "paper_numbers.json").read_text())
    FIG.mkdir(parents=True, exist_ok=True)
    pipeline()
    size_two(d)
    rag(d)
    print("figures written to", FIG)


if __name__ == "__main__":
    main()
