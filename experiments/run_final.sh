#!/bin/bash
# Final stage of the approved plan (after experiments.run_vllm): engine bridge at BF16, end-to-end pipeline
# for the baseline and the best model of each family (Ollama, the production engine), the slow 27B
# thinking run, then the report.
set -u
cd "$(dirname "$0")/.."
export OLLAMA_HOST=127.0.0.1:11434
echo "=== start $(date +%T)"
for m in qwen2.5-coder:14b gemma4:12b; do ~/opt/ollama/bin/ollama pull "$m" > /dev/null 2>&1 && echo "pulled $m"; done
.venv/bin/python -m experiments.run_sweep --exp BRIDGE_ollama --llms qwen3.5:4b-bf16 --repeats 3
experiments/run_e2e.sh qwen3.5:4b qwen3.5:27b qwen2.5-coder:14b gemma4:12b
for m in qwen3.5:4b qwen3.5:27b qwen2.5-coder:14b gemma4:12b nomic-embed-text:v1.5; do
  curl -s http://127.0.0.1:11434/api/generate -d "{\"model\":\"$m\",\"keep_alive\":0}" > /dev/null; done
sleep 10
.venv/bin/python -m experiments.run_vllm --only Qwen3.5-27B@fp8
.venv/bin/python -m experiments.report
echo "=== done $(date +%T)"
