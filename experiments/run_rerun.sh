#!/bin/bash
# Full re-run of the approved plan on vLLM only, on the frozen test set (first run: results/_run1_20261124/).
set -u
cd "$(dirname "$0")/.."
echo "=== start $(date +%T)"
.venv/bin/python -m experiments.check_testsuite
.venv/bin/python -m experiments.run_retrieval_eval
.venv/bin/python -m experiments.run_vllm
for m in Qwen3.5-4B@fp8 Qwen3.5-27B@fp8 Qwen2.5-Coder-14B@fp8 Gemma4-12b@fp8; do
  if ! ls evaluation/results/quality_e2e_vllm_$(echo $m | sed 's/[:.]/-/g; s/\//_/g')_* >/dev/null 2>&1; then
    echo "### e2e $m $(date +%T)"; .venv/bin/python -m experiments.run_e2e_vllm --model "$m"; fi
done
.venv/bin/python -m experiments.report
echo "=== done $(date +%T)"
