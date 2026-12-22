"""End-to-end check on vLLM: the complete MedLens pipeline (routing, clarification, guards, correction)
on the Phase 3 quality set, with the SQL/routing model served by vLLM instead of Ollama.

No production code is changed. The pipeline's two Ollama /api/chat calls (SQL generation and the
structured intent classifier) are translated, in this process only, to vLLM's OpenAI-compatible
/v1/chat/completions: same messages, temperature 0, same output limit, thinking off, and the
classifier's JSON schema passed as response_format; the reply is returned in Ollama's shape so the
production reply checks run unchanged. Embeddings still use the production embedder (Ollama, nomic).

    python -m experiments.run_e2e_vllm --model Qwen3.5-4B@fp8
"""

import argparse
import os
import re
import sys
import time

from experiments.common import RESULTS_DIR, slug

_THINK = re.compile(r"<think>.*?</think>", re.S)


def make_shim(original):
    from experiments.vllm_engine import BASE

    def shim(base_url, path, body, timeout, error=None):
        if path != "/api/chat":
            return original(base_url, path, body, timeout, error) if error else original(base_url, path, body, timeout)
        opts = body.get("options", {})
        req = {"model": "model", "messages": body["messages"], "temperature": opts.get("temperature", 0),
               "presence_penalty": opts.get("presence_penalty", 0), "seed": 0,
               "max_tokens": opts.get("num_predict", 512),
               "chat_template_kwargs": {"enable_thinking": bool(body.get("think"))}}
        if isinstance(body.get("format"), dict):
            req["response_format"] = {"type": "json_schema", "json_schema": {"name": "routing", "schema": body["format"]}}
        t0 = time.perf_counter()
        resp = original(BASE, "/v1/chat/completions", req, timeout, error) if error else original(BASE, "/v1/chat/completions", req, timeout)
        ns = int((time.perf_counter() - t0) * 1e9)
        choice = (resp.get("choices") or [{}])[0]
        content = (choice.get("message") or {}).get("content") or ""
        content = _THINK.sub("", content)
        if "</think>" in content:
            content = content.split("</think>", 1)[1]
        usage = resp.get("usage") or {}
        return {"model": body.get("model"), "message": {"role": "assistant", "content": content.strip()},
                "done": True, "done_reason": choice.get("finish_reason") or "",
                "prompt_eval_count": usage.get("prompt_tokens"), "eval_count": usage.get("completion_tokens"),
                "total_duration": ns, "eval_duration": ns, "prompt_eval_duration": None, "load_duration": 0}
    return shim


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--model", required=True, help="a label from experiments.run_vllm.PLAN")
    args = p.parse_args()
    os.environ["OLLAMA_SQL_MODEL"] = args.model  # recorded as the model in the result file
    os.environ.setdefault("OLLAMA_SQL_NUM_CTX", "8192")

    from experiments.run_vllm import PLAN
    from experiments.vllm_engine import VLLMServer
    import backend.app.services.llm_service as llm_service

    model = next(m for m in PLAN if m.label == args.model)
    big = model.params_b >= 20
    llm_service.post_json = make_shim(llm_service.post_json)
    with VLLMServer(model.repo, model.precision, 16384, RESULTS_DIR / "vllm_logs" / f"e2e_{slug(model.label)}.log",
                    gpu_util=0.945 if big else 0.90, extra=["--enforce-eager", "--max-num-seqs", "16"] if big else None):
        from evaluation import run_quality_eval
        sys.argv = ["run_quality_eval", "--label", f"e2e_vllm_{slug(model.label)}", "--split", "all"]
        run_quality_eval.main()


if __name__ == "__main__":
    main()
