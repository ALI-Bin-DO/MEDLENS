"""vLLM backend for the experiments: start/stop a local OpenAI-compatible vLLM server per model and
generate SQL through it with exactly the production prompt and reply checks.

Why vLLM: continuous batching runs the 135 questions concurrently (several times faster than Ollama's
one-at-a-time serving), and it loads the official Hugging Face checkpoints, so precision can be set
explicitly (BF16, or FP8 for every model of a size series). The production system and Phase 3 use
Ollama; experiments/run_vllm.py includes a bridge run of the baseline on both engines.
"""

import json
import os
import re
import signal
import subprocess
import time
import urllib.request
from pathlib import Path

from backend.app.services.llm_service import (GenerationStats, IncompleteGenerationError, LLMError, LLMService,
                                              SQLGeneration, _classify)
from backend.app.services.ollama_client import post_json

VLLM_BIN = Path.home() / "vllm" / ".venv" / "bin" / "vllm"
PORT = 8100
BASE = f"http://127.0.0.1:{PORT}"
_THINK = re.compile(r"<think>.*?</think>", re.S)


class VLLMServer:
    """One vLLM server process; use as a context manager."""

    def __init__(self, repo: str, precision: str, max_model_len: int, log_path: Path, gpu_util: float = 0.90,
                 extra: list[str] | None = None) -> None:
        self.repo, self.precision, self.max_model_len = repo, precision, max_model_len
        self.log_path, self.gpu_util, self.extra = log_path, gpu_util, extra or []
        self.proc = None
        self.load_seconds = None

    def command(self) -> list[str]:
        cmd = [str(VLLM_BIN), "serve", self.repo, "--port", str(PORT), "--host", "127.0.0.1",
               "--served-model-name", "model", "--max-model-len", str(self.max_model_len),
               "--gpu-memory-utilization", str(self.gpu_util), "--seed", "0", "--max-num-seqs", "64",
               "--generation-config", "vllm",  # ignore the checkpoint's sampling defaults; requests set them
               "--limit-mm-per-prompt", json.dumps({"image": 0, "video": 0, "audio": 0})]
        if self.precision == "fp8" and not self.repo.endswith("-FP8"):
            cmd += ["--quantization", "fp8"]  # online FP8 weight quantization (same method for every model)
        elif self.precision == "bf16":
            cmd += ["--dtype", "bfloat16"]
        return cmd + self.extra

    def __enter__(self) -> "VLLMServer":
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        log = self.log_path.open("w")
        env = {**os.environ, "HF_HUB_OFFLINE": "1", "VLLM_LOGGING_LEVEL": "INFO", "VLLM_USE_V2_MODEL_RUNNER": "0", "VLLM_USE_FLASHINFER_SAMPLER": "0",
               "VLLM_NO_USAGE_STATS": "1", "DO_NOT_TRACK": "1"}
        t0 = time.perf_counter()
        self.proc = subprocess.Popen(self.command(), stdout=log, stderr=subprocess.STDOUT, env=env, start_new_session=True)
        while time.perf_counter() - t0 < 1200:
            if self.proc.poll() is not None:
                raise RuntimeError(f"vLLM exited with {self.proc.returncode}; see {self.log_path}")
            try:
                with urllib.request.urlopen(f"{BASE}/health", timeout=2) as r:
                    if r.status == 200:
                        self.load_seconds = round(time.perf_counter() - t0, 1)
                        return self
            except Exception:  # noqa: BLE001 - not up yet
                pass
            time.sleep(3)
        self.__exit__(None, None, None)
        raise TimeoutError(f"vLLM did not start in 20 minutes; see {self.log_path}")

    def __exit__(self, *exc) -> None:
        if self.proc and self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGINT)
            try:
                self.proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
                self.proc.wait()
        time.sleep(5)  # let the GPU memory be released

    def memory_report(self) -> dict:
        """Weights memory and KV-cache size as logged by vLLM, plus the GPU memory in use."""
        text = self.log_path.read_text(errors="replace")
        weights = re.findall(r"Model loading took ([\d.]+) Gi?B", text)
        kv = re.findall(r"Available KV cache memory: ([\d.]+) Gi?B", text)
        used = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                              capture_output=True, text=True).stdout.strip()
        return {"weights_gib": float(weights[-1]) if weights else None, "kv_cache_gib": float(kv[-1]) if kv else None,
                "gpu_used_mib": int(used) if used.isdigit() else None}


class VLLMLLM(LLMService):
    """Same prompt, temperature 0, token budget and reply classification as production; vLLM transport."""

    def __init__(self, settings, think: str, label: str) -> None:
        super().__init__(settings)
        self.think, self.label = think, label
        self.last_thinking_chars = 0

    @property
    def model_name(self) -> str:
        return self.label

    def _sql_chat(self, prompt) -> SQLGeneration:
        self.check_budget(prompt)
        body = {"model": "model", "temperature": 0, "presence_penalty": 0, "seed": 0,
                "max_tokens": self.settings.ollama_sql_num_predict,
                "messages": [{"role": "system", "content": prompt.system}, {"role": "user", "content": prompt.user}],
                "chat_template_kwargs": {"enable_thinking": self.think == "on"}}
        t0 = time.perf_counter()
        payload = post_json(BASE, "/v1/chat/completions", body, timeout=self.settings.ollama_generation_timeout_seconds, error=LLMError)
        seconds = time.perf_counter() - t0
        choice = (payload.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        content = message.get("content") or ""
        reasoning = message.get("reasoning_content") or message.get("reasoning") or ""
        found = _THINK.findall(content)
        reasoning += "".join(found)
        content = _THINK.sub("", content)
        if "</think>" in content:  # template opened <think> in the prompt; keep only the text after it
            reasoning += content.split("</think>")[0]
            content = content.split("</think>", 1)[1]
        self.last_thinking_chars = len(reasoning)
        usage = payload.get("usage") or {}
        stats = GenerationStats(load_seconds=None, prompt_seconds=None, generation_seconds=seconds, total_seconds=seconds,
                                prompt_tokens=usage.get("prompt_tokens"), output_tokens=usage.get("completion_tokens"),
                                done_reason=choice.get("finish_reason") or "")
        if stats.done_reason == "length":
            raise IncompleteGenerationError(f"Output hit the {self.settings.ollama_sql_num_predict}-token limit")
        if stats.done_reason != "stop":
            raise IncompleteGenerationError(f"finish_reason={stats.done_reason!r}")
        if not content.strip():
            raise LLMError("The model returned empty output")
        return _classify(content, self.label, stats)
