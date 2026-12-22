# Experiments: model size, model family, embedding model and RAG configuration

Design, model choices and their justification: [`DESIGN.md`](DESIGN.md). Results (generated):
[`RESULTS.md`](RESULTS.md).

## Files

| File | Purpose |
|---|---|
| `registry.py` | every LLM and embedding model with the reason it was chosen, prefixes per embedder |
| `testset_v2_source.py` | the 125 + 10 test questions and reference queries (source of `evaluation/test_set_v2.json`) |
| `build_testset.py` | validates every reference (validator, MySQL, near-duplicate check) and writes the JSON |
| `build_testsuite_db.py` | builds `medlens_ts`, the perturbed database for test-suite accuracy |
| `check_testsuite.py` | evaluation sanity checks: reference self-match, mutation test, comparator cases |
| `compare.py` | relaxed (numeric-tolerant) result comparison, EX-R |
| `common.py` | per-run settings, embedder prefixes, one index per embedder, thinking control, Ollama metadata |
| `run_sweep.py` | runs SQL generation for models × one embedder × one context configuration |
| `run_retrieval_eval.py` | retrieval metrics per embedding model |
| `run_all.sh` | every experiment in order (resumable) |
| `run_e2e.sh` | complete MedLens pipeline with another SQL model (Phase 3 quality set) |
| `analyze.py` | tables, bootstrap CIs, McNemar + Holm, figures → `RESULTS.md`, `results/summary/`, `results/figures/` |

## Running

Prerequisites as in `docs/team_setup.md` (MySQL with the `medlens` data and read-only account, Ollama, `.env`),
plus `matplotlib` for the figures. From the project root:

```bash
python -m experiments.build_testsuite_db        # once: perturbed database (admin account from .env)
python -m experiments.build_testset             # validate references, write evaluation/test_set_v2.json
python -m experiments.check_testsuite           # sanity checks
ollama pull <every model in registry.py>        # ~150 GB in total
nohup experiments/run_all.sh > experiments/results/run_all.log 2>&1 &
python -m experiments.analyze                   # any time; uses whatever runs are finished
```

A single configuration:

```bash
python -m experiments.run_sweep --exp scratch --llms qwen3.5:9b --embedder qwen3-embedding:4b \
    --context schema_plus_examples --top-k 5 --repeats 1
```

Each run is one JSONL file in `results/<experiment>/`: a header (model digest, parameters, quantization,
VRAM, Ollama version, GPU, settings, the reason the model was chosen) and one line per question (SQL,
verdicts on both databases, timings, tokens, retrieved chunk ids). Finished runs are skipped; delete a
file to re-run it. Indexes for non-baseline embedders are built in `storage/qdrant_exp/` (git-ignored
under `storage/`).
