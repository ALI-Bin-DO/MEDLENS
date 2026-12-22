"""Run the SQL-generation experiments: one or more LLMs x one embedder x one context configuration.

For each question the model writes one SQL query from the same prompt and context; the query is
validated by the production validator and executed on two databases:
  ex     execution accuracy on the original medlens data (as in Phase 3);
  ts     test-suite accuracy: the result must match the reference on medlens AND on the perturbed
         medlens_ts copy (experiments/build_testsuite_db.py), which catches queries that are right
         only by coincidence of the data.
Unanswerable questions are correct when the model replies CANNOT_ANSWER or NEEDS_CLARIFICATION.

Like evaluation/run_rq2_eval.py, this calls the SQL generation step directly (no intent routing,
semantic guards or correction), so the model and the context are the only things that change.

    python -m experiments.run_sweep --llms qwen3.5:4b qwen3.5:9b --embedder nomic-embed-text:v1.5 \
        --context schema_plus_examples --top-k 5 --repeats 3 --exp E1

Each (model, embedder, context, top-k, num_ctx, think, repeat) run is one JSONL file under
experiments/results/<exp>/; finished runs are skipped, so the command can be re-run after a stop.
"""

import argparse
import datetime as dt
import json
import time
from pathlib import Path

from experiments.common import (EMBEDDERS, LLMS, RESULTS_DIR, TS_DATABASE, ExperimentLLM, PrefixedEmbeddingService,
                                ensure_index, gpu_info, loaded_vram, model_meta, ollama_version, reference_time,
                                run_settings, slug, unload)

MATCH = ("match", "match_extra_columns")
CONTEXTS = ["none", "schema_only", "examples_only", "schema_plus_examples", "production"]
SETS = {"test_v2": "evaluation/test_set_v2.json", "rq2": None}


def load_items(name: str) -> list[dict]:
    if name == "rq2":  # the 31 Phase 3 RQ2 questions, for comparability with the report
        from evaluation.run_rq2_eval import load_questions
        return [{**q, "category": "rq2", "difficulty": "n/a", "expected_kind": "sql"} for q in load_questions()]
    path = Path(__file__).resolve().parent.parent / SETS[name]
    return json.loads(path.read_text(encoding="utf-8"))["items"]


def build_contexts(items: list[dict], embedder_tag: str, context: str, top_k: int) -> dict[str, dict]:
    """Context text and retrieved chunk ids for every question (retrieval is deterministic, so once per run set)."""
    from backend.app.repositories.vector_repository import VectorRepository
    from backend.app.services.rag.context_builder import ContextBuilder, _section
    from backend.app.services.rag.retriever import Retriever

    settings = run_settings(embedder=embedder_tag)
    out = {}
    with VectorRepository(settings) as vectors:
        retriever = Retriever(PrefixedEmbeddingService(settings, EMBEDDERS[embedder_tag]), vectors)
        builder = ContextBuilder(retriever, vectors, top_k=top_k)
        schema = builder._stored_schema()
        for item in items:
            q = item["question"]
            t0 = time.perf_counter()
            if context == "production":
                ctx = builder.build(q)
                text, ids = ctx.text, ctx.chunk_ids
                scores = [round(r.score, 4) for r in ctx.retrieved]
            else:
                retrieved = []
                if context in ("examples_only", "schema_plus_examples") and top_k > 0:
                    retrieved = retriever.retrieve(q, top_k=top_k, types=["example"])
                sections = []
                if context in ("schema_only", "schema_plus_examples"):
                    sections.append(_section("SCHEMA (all tables, always included)", schema))
                if retrieved:
                    sections.append(_section("EXAMPLES (retrieved for this question)", [r.chunk for r in retrieved]))
                text = "\n\n".join(sections) or "(no reference material)"
                ids = ([c.id for c in schema] if context in ("schema_only", "schema_plus_examples") else []) + \
                      [r.chunk.id for r in retrieved]
                scores = [round(r.score, 4) for r in retrieved]
            out[item["id"]] = {"text": text, "ids": ids, "scores": scores,
                               "retrieval_seconds": round(time.perf_counter() - t0, 4),
                               "llmctx": ctx if context == "production" else None}
    return out


def reference_results(items: list[dict]) -> dict:
    """Reference query results on both databases (computed once)."""
    from backend.app.repositories.mysql_repository import MySQLRepository
    main_db = MySQLRepository(run_settings(), reference_time=reference_time())
    ts_db = MySQLRepository(run_settings(database=TS_DATABASE), reference_time=reference_time())
    refs = {}
    for item in items:
        if item.get("reference_sql"):
            refs[item["id"]] = (main_db.execute(item["reference_sql"]), ts_db.execute(item["reference_sql"]))
    return refs


def fit_production(context, question: str, calendar: str, llm) -> tuple[str, int]:
    """Leave out the lowest-ranked retrieved chunks until the prompt fits num_ctx (same rule and
    correction reserve as ChatService._fit, without the advisory-facts fallback)."""
    from dataclasses import replace

    from backend.app.services.chat_service import CORRECTION_RESERVE_CHARS
    from backend.app.services.llm_service import ChatPrompt, ContextBudgetError, build_sql_prompt

    for keep in range(len(context.retrieved), -1, -1):
        candidate = replace(context, retrieved=context.retrieved[:keep])
        prompt = build_sql_prompt(question, candidate.text, calendar)
        try:
            llm.check_budget(ChatPrompt(prompt.system, prompt.user + " " * CORRECTION_RESERVE_CHARS))
            return candidate.text, keep
        except ContextBudgetError:
            continue
    return context.text, len(context.retrieved)


def run_item(item, ctx, llm, main_db, ts_db, refs, calendar) -> dict:
    from backend.app.services.sql_validator import validate
    from evaluation.run_dev_eval import compare
    from experiments.compare import compare_relaxed

    e = {"id": item["id"], "category": item.get("category"), "difficulty": item.get("difficulty"),
         "expected_kind": item.get("expected_kind", "sql"), "kind": None, "sql": None,
         "verdict": "no_result", "verdict_r": None, "verdict_ts": None,
         "ex": False, "exr": False, "ts": False, "tsr": False, "detail": None}
    start = time.perf_counter()
    try:
        text = ctx["text"]
        if ctx.get("llmctx") is not None:  # production: trim lowest-ranked chunks to fit, as ChatService._fit does
            text, e["kept_retrieved"] = fit_production(ctx["llmctx"], item["question"], calendar, llm)
        gen = llm.generate_sql(item["question"], text, calendar)
        e["kind"] = gen.kind
        e["stats"] = {"prompt_tokens": gen.stats.prompt_tokens, "output_tokens": gen.stats.output_tokens,
                      "load_s": gen.stats.load_seconds, "prompt_s": gen.stats.prompt_seconds,
                      "gen_s": gen.stats.generation_seconds, "total_s": gen.stats.total_seconds,
                      "thinking_chars": llm.last_thinking_chars}
        if e["expected_kind"] == "abstain":
            e["verdict"] = "abstained" if gen.kind != "sql" else "answered_unanswerable"
            e["ex"] = e["exr"] = e["ts"] = e["tsr"] = gen.kind != "sql"
            e["sql"] = gen.text if gen.kind == "sql" else None
            e["detail"] = gen.text[:300]
        elif gen.kind != "sql":
            e["verdict"], e["detail"] = "abstained", f"{gen.kind}: {gen.text[:200]}"
        else:
            e["sql"] = gen.text
            check = validate(gen.text)
            if not check.ok:
                e["verdict"], e["detail"] = "rejected", check.code
            else:
                ref_main, ref_ts = refs[item["id"]]
                try:
                    got_main = main_db.execute(gen.text)
                except Exception as exc:  # MySQL error on execution
                    got_main = None
                    e["verdict"], e["detail"] = "exec_error", f"{type(exc).__name__}: {str(exc)[:200]}"
                if got_main is not None:
                    e["verdict"], e["detail"] = compare(got_main, ref_main, item["order_matters"])
                    e["verdict_r"], _ = compare_relaxed(got_main, ref_main, item["order_matters"])
                    e["ex"] = e["verdict"] in MATCH
                    e["exr"] = e["verdict_r"] in MATCH
                    if e["exr"]:
                        try:
                            got_ts = ts_db.execute(gen.text)
                            e["verdict_ts"], _ = compare(got_ts, ref_ts, item["order_matters"])
                            vtr, _ = compare_relaxed(got_ts, ref_ts, item["order_matters"])
                        except Exception:  # noqa: BLE001
                            e["verdict_ts"], vtr = "exec_error", "exec_error"
                        e["ts"] = e["ex"] and e["verdict_ts"] in MATCH
                        e["tsr"] = vtr in MATCH
    except Exception as exc:  # timeouts, budget, incomplete generation: no result, keep going
        e["detail"] = f"{type(exc).__name__}: {str(exc)[:300]}"
    e["seconds"] = round(time.perf_counter() - start, 3)
    return e


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--llms", nargs="+", required=True)
    p.add_argument("--embedder", default="nomic-embed-text:v1.5")
    p.add_argument("--context", choices=CONTEXTS, default="schema_plus_examples")
    p.add_argument("--top-k", type=int, default=5)
    p.add_argument("--num-ctx", type=int, default=8192)
    p.add_argument("--num-predict", type=int, default=512)
    p.add_argument("--think", default=None, help="override registry: off|omit|on|low|medium|high")
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--set", choices=list(SETS), default="test_v2")
    p.add_argument("--exp", required=True, help="experiment folder name, e.g. E1")
    p.add_argument("--timeout", type=float, default=300)
    p.add_argument("--keep-loaded", action="store_true")
    args = p.parse_args()

    from backend.app.repositories.mysql_repository import MySQLRepository
    from backend.app.services.clock import calendar_context

    items = load_items(args.set)
    ensure_index(args.embedder)
    contexts = build_contexts(items, args.embedder, args.context, args.top_k)
    refs = reference_results(items)
    today = reference_time()
    calendar = calendar_context(today, compact=True)
    main_db = MySQLRepository(run_settings(), reference_time=today)
    ts_db = MySQLRepository(run_settings(database=TS_DATABASE), reference_time=today)
    out_dir = RESULTS_DIR / args.exp
    out_dir.mkdir(parents=True, exist_ok=True)

    for tag in args.llms:
        reg = LLMS.get(tag)
        meta = model_meta(tag)
        if "error" in meta:
            print(f"SKIP {tag}: {meta['error']}")
            continue
        think = args.think or (reg.think if reg else "off")
        if think == "off" and "thinking" not in (meta.get("capabilities") or []):
            think = "omit"  # no thinking switch: send no think field
        settings = run_settings(llm=tag, num_ctx=args.num_ctx, num_predict=args.num_predict, timeout=args.timeout)
        llm = ExperimentLLM(settings, think)
        warm = None
        for rep in range(1, args.repeats + 1):
            name = f"{slug(tag)}__{slug(args.embedder)}__{args.context}__k{args.top_k}__ctx{args.num_ctx}__think-{think}__{args.set}__r{rep}"
            path = out_dir / f"{name}.jsonl"
            if path.exists() and sum(1 for _ in path.open()) == len(items) + 1:
                print(f"done  {name}")
                continue
            if warm is None:  # load the model once (not scored) and measure load time and memory
                t0 = time.perf_counter()
                first = items[0]
                try:
                    llm.generate_sql(first["question"], contexts[first["id"]]["text"], calendar)
                except Exception as exc:  # noqa: BLE001
                    print(f"warm-up error for {tag}: {exc}")
                warm = {"warmup_seconds": round(time.perf_counter() - t0, 2), "memory": loaded_vram(tag)}
            header = {"type": "meta", "run": name, "llm": tag, "embedder": args.embedder, "context": args.context,
                      "top_k": args.top_k, "num_ctx": args.num_ctx, "num_predict": args.num_predict, "think": think,
                      "set": args.set, "repeat": rep, "n_items": len(items), "group": reg.group if reg else None,
                      "family": reg.family if reg else None, "reason": reg.reason if reg else None,
                      "model": meta, "warm": warm, "ollama": ollama_version(), "hardware": gpu_info(),
                      "reference_time": today.isoformat(), "started": dt.datetime.now().isoformat(timespec="seconds")}
            lines = [json.dumps(header)]
            n = {"ex": 0, "exr": 0, "ts": 0, "tsr": 0}
            for item in items:
                e = run_item(item, contexts[item["id"]], llm, main_db, ts_db, refs, calendar)
                e["context_ids"] = contexts[item["id"]]["ids"]
                e["retrieval_seconds"] = contexts[item["id"]]["retrieval_seconds"]
                lines.append(json.dumps(e))
                for key in n:
                    n[key] += e[key]
            tmp = path.with_suffix(".tmp")
            tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            tmp.replace(path)
            print(f"{name}: " + "  ".join(f"{k.upper()} {v}/{len(items)}" for k, v in n.items()))
        if not args.keep_loaded:
            unload(tag)


if __name__ == "__main__":
    main()
