"""Run the approved experiment plan on vLLM (one server per model, all its jobs, then the next model).

Comparisons are only made within one model family, and every model of a size series uses the same
precision (FP8); BF16 is run for the Qwen3.5 sizes that fit, to measure what FP8 costs.

    python -m experiments.run_vllm                 # the whole plan (resumable: finished runs are skipped)
    python -m experiments.run_vllm --only Qwen3.5-4B@fp8

Results: experiments/results/<experiment>/<run>.jsonl, same format as run_sweep.py (engine "vllm").
"""

import argparse
import datetime as dt
import json
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from experiments.common import RESULTS_DIR, TS_DATABASE, gpu_info, reference_time, run_settings, slug
from experiments.run_sweep import build_contexts, load_items, reference_results, run_item
from experiments.vllm_engine import VLLMLLM, VLLMServer

HF = Path.home() / ".cache" / "huggingface" / "hub"
REPEATS = 3
WORKERS = 32


@dataclass
class Job:
    exp: str
    embedder: str = "nomic-embed-text:v1.5"
    context: str = "schema_plus_examples"
    top_k: int = 5
    num_ctx: int = 8192
    num_predict: int = 512
    think: str = "off"
    set: str = "test_v2"
    repeats: int = REPEATS


@dataclass
class Model:
    label: str  # e.g. Qwen3.5-4B@fp8
    repo: str
    family: str
    series: str
    params_b: float
    precision: str
    reason: str
    jobs: list = field(default_factory=list)


MAIN = Job("main")


def qwen35_jobs(size: str) -> list[Job]:
    jobs = [Job("Q_size"), Job("Q_size_rq2", set="rq2")]
    if size in ("4B", "9B", "27B"):
        jobs.append(Job("Q_think", think="on", num_ctx=16384, num_predict=4096))
    if size == "4B":
        for emb in ("qwen3-embedding:0.6b", "qwen3-embedding:4b", "qwen3-embedding:8b"):
            jobs.append(Job("EMB", embedder=emb))
        jobs += [Job("RAG", context="none"), Job("RAG", context="schema_only"), Job("RAG", context="production")]
        jobs += [Job("RAG", context="examples_only", top_k=k) for k in (1, 3, 5, 10)]
        jobs += [Job("RAG", context="schema_plus_examples", top_k=k) for k in (1, 3, 10)]
        jobs.append(Job("WINDOW", context="production", num_ctx=4096))
    return jobs


R = {
    "qwen": "Qwen3.5 is the baseline family (production model qwen3.5:4b); one family keeps tokenizer, training "
            "recipe and chat template fixed so size is the only variable.",
    "coder": "Qwen2.5-Coder is a code-specialised family with a full size series; tests whether code "
             "specialisation and its scaling help schema-grounded SQL.",
    "gemma": "Gemma 4 is a second general-purpose family with a size series, to check whether the Qwen3.5 "
             "scaling result holds in another family.",
}

PLAN = [
    *[Model(f"Qwen3.5-{s}@fp8", f"Qwen/Qwen3.5-{s}" + ("-FP8" if s == "27B" else ""), "qwen3.5", "Qwen3.5 size (FP8)", p, "fp8",
            R["qwen"], qwen35_jobs(s)) for s, p in (("4B", 4), ("0.8B", 0.8), ("2B", 2), ("9B", 9), ("27B", 27))],
    *[Model(f"Qwen3.5-{s}@bf16", f"Qwen/Qwen3.5-{s}", "qwen3.5", "Qwen3.5 precision (BF16 vs FP8)", p, "bf16",
            R["qwen"] + " BF16 run measures the cost of FP8.", [Job("Q_precision")])
      for s, p in (("0.8B", 0.8), ("2B", 2), ("4B", 4), ("9B", 9))],
    *[Model(f"Qwen2.5-Coder-{s}@fp8", f"Qwen/Qwen2.5-Coder-{s}-Instruct", "qwen2.5-coder", "Coder size (FP8)", p, "fp8",
            R["coder"], [Job("C_size")]) for s, p in (("1.5B", 1.5), ("3B", 3), ("7B", 7), ("14B", 14))],
    *[Model(f"Gemma4-{s}@fp8", f"google/gemma-4-{s}-it", "gemma4", "Gemma 4 size (FP8)", p, "fp8",
            R["gemma"], [Job("G_size")]) for s, p in (("E2B", 2), ("E4B", 4), ("12b", 12))],
]


def downloaded(repo: str) -> bool:
    """True once the download script logged the repo as finished; fetches config files it may have missed."""
    import subprocess
    log = Path.home() / "opt" / "hf_pull.log"
    d = HF / ("models--" + repo.replace("/", "--")) / "snapshots"
    if not (log.exists() and f"OK {repo} " in log.read_text()) and not (d.exists() and any(d.glob("*/config.json"))
                                                                     and any(d.glob("*/*.safetensors"))):
        return False
    if not any(d.glob("*/config.json")):
        subprocess.run([str(Path.home() / "vllm/.venv/bin/hf"), "download", repo, "config.json", "generation_config.json",
                        "preprocessor_config.json", "processor_config.json", "video_preprocessor_config.json",
                        "special_tokens_map.json", "tokenizer_config.json"], capture_output=True)
    return any(d.glob("*/config.json"))


def run_name(m: Model, j: Job, rep: int) -> str:
    return (f"{slug(m.label)}__{slug(j.embedder)}__{j.context}__k{j.top_k}__ctx{j.num_ctx}__think-{j.think}"
            f"__{j.set}__vllm__r{rep}")


def run_job(m: Model, j: Job, server: VLLMServer, items_cache: dict, today, calendar) -> None:
    from backend.app.repositories.mysql_repository import MySQLRepository

    out_dir = RESULTS_DIR / j.exp
    out_dir.mkdir(parents=True, exist_ok=True)
    todo = [r for r in range(1, j.repeats + 1)
            if not ((p := out_dir / f"{run_name(m, j, r)}.jsonl").exists() and sum(1 for _ in p.open()) > 1)]
    if not todo:
        print(f"done  {j.exp} {m.label} {j.context} k{j.top_k} {j.embedder} think-{j.think} {j.set}")
        return
    key = (j.set, j.embedder, j.context, j.top_k)
    if j.set not in items_cache:
        items = load_items(j.set)
        items_cache[j.set] = (items, reference_results(items))
    items, refs = items_cache[j.set]
    if key not in items_cache:
        items_cache[key] = build_contexts(items, j.embedder, j.context, j.top_k)
    contexts = items_cache[key]
    settings = run_settings(llm=m.label, num_ctx=j.num_ctx, num_predict=j.num_predict, timeout=900)
    main_db = MySQLRepository(run_settings(), reference_time=today)
    ts_db = MySQLRepository(run_settings(database=TS_DATABASE), reference_time=today)

    for rep in todo:
        llm_by_thread = {}

        def one(item):
            import threading
            llm = llm_by_thread.setdefault(threading.get_ident(), VLLMLLM(settings, j.think, m.label))
            e = run_item(item, contexts[item["id"]], llm, main_db, ts_db, refs, calendar)
            e["context_ids"] = contexts[item["id"]]["ids"]
            return e

        t0 = time.perf_counter()
        with ThreadPoolExecutor(WORKERS) as pool:
            entries = list(pool.map(one, items))
        wall = time.perf_counter() - t0
        header = {"type": "meta", "run": run_name(m, j, rep), "engine": "vllm", "llm": m.label, "repo": m.repo,
                  "precision": m.precision, "family": m.family, "group": m.series, "reason": m.reason,
                  "embedder": j.embedder, "context": j.context, "top_k": j.top_k, "num_ctx": j.num_ctx,
                  "num_predict": j.num_predict, "think": j.think, "set": j.set, "repeat": rep, "n_items": len(items),
                  "model": {"parameter_count": m.params_b * 1e9, "parameter_size": f"{m.params_b}B",
                            "quantization": m.precision.upper(), "family": m.family},
                  "warm": {"load_seconds": server.load_seconds,
                           "memory": {"vram_bytes": int((server.memory_report()["weights_gib"] or 0) * 2**30)}},
                  "memory": server.memory_report(), "batch_wall_seconds": round(wall, 2), "concurrency": WORKERS,
                  "hardware": gpu_info(), "reference_time": today.isoformat(),
                  "started": dt.datetime.now().isoformat(timespec="seconds")}
        path = out_dir / f"{run_name(m, j, rep)}.jsonl"
        tmp = path.with_suffix(".tmp")
        tmp.write_text("\n".join([json.dumps(header)] + [json.dumps(e) for e in entries]) + "\n")
        tmp.replace(path)
        n = {k: sum(e[k] for e in entries) for k in ("ex", "exr", "ts", "tsr")}
        print(f"{j.exp:10} {m.label:24} {j.context:20} k{j.top_k:<2} {j.embedder:22} think-{j.think:3} {j.set:7} r{rep}: "
              + "  ".join(f"{k.upper()} {v}/{len(items)}" for k, v in n.items()) + f"  ({wall:.0f}s)", flush=True)


def latency_probe(m: Model, items_cache: dict, calendar, n: int = 25) -> None:
    """Single-request latency (concurrency 1) on the first n test questions: the user-facing response time."""
    out = RESULTS_DIR / "latency" / f"{slug(m.label)}.json"
    if out.exists():
        return
    items, _ = items_cache["test_v2"]
    contexts = items_cache[("test_v2", "nomic-embed-text:v1.5", "schema_plus_examples", 5)]
    llm = VLLMLLM(run_settings(llm=m.label, num_ctx=8192, num_predict=512, timeout=900), "off", m.label)
    secs = []
    for item in items[:n]:
        t0 = time.perf_counter()
        try:
            llm.generate_sql(item["question"], contexts[item["id"]]["text"], calendar)
        except Exception:  # noqa: BLE001
            pass
        secs.append(time.perf_counter() - t0)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"llm": m.label, "n": n, "median_s": statistics.median(secs),
                               "p90_s": sorted(secs)[int(0.9 * n) - 1], "seconds": secs}, indent=2))


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--only", nargs="*")
    args = p.parse_args()
    from backend.app.services.clock import calendar_context

    today = reference_time()
    calendar = calendar_context(today, compact=True)
    items_cache: dict = {}
    pending = [m for m in PLAN if not args.only or m.label in args.only]
    # Retrieval uses Ollama embedders on the same GPU: build every context before any vLLM server starts.
    for m in pending:
        for j in m.jobs:
            if j.set not in items_cache:
                items = load_items(j.set)
                items_cache[j.set] = (items, reference_results(items))
            key = (j.set, j.embedder, j.context, j.top_k)
            if key not in items_cache:
                print(f"context {key}", flush=True)
                items_cache[key] = build_contexts(items_cache[j.set][0], j.embedder, j.context, j.top_k)
    if ("test_v2", "nomic-embed-text:v1.5", "schema_plus_examples", 5) not in items_cache:
        items_cache[("test_v2", "nomic-embed-text:v1.5", "schema_plus_examples", 5)] = build_contexts(
            items_cache["test_v2"][0], "nomic-embed-text:v1.5", "schema_plus_examples", 5)
    from backend.app.config import get_settings
    from backend.app.services.ollama_client import get_json
    from experiments.common import unload
    for _ in range(3):  # free the GPU: unload every model Ollama still holds (embedders stay loaded for 30 min)
        loaded = [m["name"] for m in get_json(get_settings().ollama_base_url, "/api/ps", timeout=10).get("models", [])]
        if not loaded:
            break
        for tag in loaded:
            unload(tag)
        time.sleep(3)
    while pending:
        ready = next((m for m in pending if downloaded(m.repo)), None)
        if ready is None:
            print(f"{dt.datetime.now():%H:%M:%S} waiting for downloads: {[m.repo for m in pending][:3]}", flush=True)
            time.sleep(60)
            continue
        pending.remove(ready)
        m = ready
        print(f"### {dt.datetime.now():%H:%M:%S} start {m.label} ({m.repo})", flush=True)
        try:
            big = m.params_b >= 20  # 27B FP8 (28.7 GB) leaves little room: no CUDA graphs, fewer sequences
            with VLLMServer(m.repo, m.precision, 16384, RESULTS_DIR / "vllm_logs" / f"{slug(m.label)}.log",
                            gpu_util=0.945 if big else 0.90,
                            extra=["--enforce-eager", "--max-num-seqs", "16"] if big else None) as server:
                print(f"    loaded in {server.load_seconds}s  memory {server.memory_report()}", flush=True)
                for j in m.jobs:
                    run_job(m, j, server, items_cache, today, calendar)
                latency_probe(m, items_cache, calendar)
        except Exception as exc:  # noqa: BLE001 - record and continue with the next model
            print(f"!!! {m.label} failed: {type(exc).__name__}: {exc}", flush=True)
    print(f"=== done {dt.datetime.now():%H:%M:%S}")


if __name__ == "__main__":
    main()
