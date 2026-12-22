#!/bin/bash
# Runs every experiment in experiments/DESIGN.md in order. Safe to re-run: finished runs are skipped.
# Usage (from the project root):  nohup experiments/run_all.sh > experiments/results/run_all.log 2>&1 &
set -u
cd "$(dirname "$0")/.."
PY=.venv/bin/python
REPEATS=${REPEATS:-3}
PULL_LOG=${PULL_LOG:-$HOME/opt/pull_models.log}

wait_for() {  # wait until each model is pulled (the download script logs "OK <tag>")
  for m in "$@"; do
    for i in $(seq 1 360); do
      if curl -s http://127.0.0.1:11434/api/tags | grep -q "\"name\":\"$m\""; then
        if [ ! -f "$PULL_LOG" ] || grep -q "^OK $m " "$PULL_LOG" || ! pgrep -f pull_models.sh >/dev/null; then break; fi
      fi
      sleep 10
    done
  done
}

sweep() {  # sweep <exp> <models...> [-- extra args]
  local exp=$1; shift
  local models=() extra=()
  while [ $# -gt 0 ] && [ "$1" != "--" ]; do models+=("$1"); shift; done
  [ "${1:-}" = "--" ] && shift && extra=("$@")
  for m in "${models[@]}"; do
    wait_for "$m"
    echo "### $(date +%T) $exp $m ${extra[*]:-}"
    $PY -m experiments.run_sweep --exp "$exp" --llms "$m" --repeats "$REPEATS" "${extra[@]}"
  done
}

echo "=== start $(date)"
$PY -m experiments.check_testsuite

# E1: size within one family (Qwen3.5), production-like context (schema + top-5 examples)
sweep E1_size qwen3.5:0.8b qwen3.5:2b qwen3.5:4b qwen3.5:9b qwen3.5:27b qwen3.5:35b
# E2: family at comparable size (3-9B)
sweep E2_family llama3.2:3b phi4-mini:3.8b granite4:3b gemma4:e4b llama3.1:8b ministral-3:8b
# E3: code / SQL specialisation
sweep E3_code qwen2.5-coder:7b sqlcoder:7b qwen2.5-coder:14b qwen2.5-coder:32b qwen3-coder:30b
# E4: larger general models from other families
sweep E4_large gemma4:12b phi4:14b mistral-small3.2:24b gemma4:31b
# E5: quantization of the same weights
sweep E5_quant qwen3.5:4b-q8_0 qwen3.5:4b-bf16 qwen3.5:9b-q8_0 qwen3.5:27b-q8_0
# E6: reasoning (thinking on) vs off; larger output budget and window for the chain of thought
sweep E6_reasoning qwen3.5:4b qwen3.5:9b qwen3.5:27b -- --think on --num-predict 4096 --num-ctx 16384 --timeout 600
sweep E6_reasoning gpt-oss:20b -- --think low --num-predict 4096 --num-ctx 16384 --timeout 600

# E7: embedding model, downstream effect with the baseline LLM (retrieval metrics: run_retrieval_eval)
$PY -m experiments.run_retrieval_eval
for e in all-minilm:l6-v2 nomic-embed-text:v1.5 granite-embedding:278m embeddinggemma:300m mxbai-embed-large:335m \
         snowflake-arctic-embed2:568m bge-m3:567m qwen3-embedding:0.6b qwen3-embedding:4b qwen3-embedding:8b; do
  sweep E7_embedding qwen3.5:4b -- --embedder "$e"
done

# E8: RAG ablation - which context, and how many examples - for a small, the baseline and a large model
for m in qwen3.5:0.8b qwen3.5:4b qwen3.5:27b; do
  for c in none schema_only production; do sweep E8_rag "$m" -- --context "$c"; done
  for k in 1 3 5 10; do sweep E8_rag "$m" -- --context examples_only --top-k "$k"; done
  for k in 1 3 10 20; do sweep E8_rag "$m" -- --context schema_plus_examples --top-k "$k"; done
done

# E9: context window of the production context (Phase 3 next step: 4096 -> 8192)
sweep E9_window qwen3.5:4b -- --context production --num-ctx 4096

# Phase 3 comparability: the 31 RQ2 questions for the E1 size series
sweep E1_size_rq2 qwen3.5:0.8b qwen3.5:2b qwen3.5:4b qwen3.5:9b qwen3.5:27b -- --set rq2

echo "=== done $(date)"
