#!/bin/bash
# End-to-end check (DESIGN.md section 8): run the complete MedLens pipeline (routing, clarification,
# guards, correction) on the Phase 3 quality set with other SQL models. The model is swapped through
# the environment (python-dotenv does not override variables that are already set), the rest of .env
# stays as it is; the production index (storage/qdrant, nomic) is used.
# Usage: experiments/run_e2e.sh qwen3.5:4b qwen3.5:27b ...
set -u
cd "$(dirname "$0")/.."
for m in "$@"; do
  label="e2e_$(echo "$m" | tr ':.' '__')"
  echo "### $(date +%T) $label"
  OLLAMA_SQL_MODEL="$m" OLLAMA_SQL_NUM_CTX=8192 .venv/bin/python -m evaluation.run_quality_eval --label "$label" --split all
done
