"""Shared helpers for the experiments: settings per run, embedders with the right prefixes,
one Qdrant index per embedding model, the SQL generator with per-model thinking control,
and Ollama metadata (parameter count, quantization, digest, VRAM)."""

import dataclasses
import datetime as dt
import json
import subprocess
from pathlib import Path

from backend.app.config import Settings, get_settings
from backend.app.services.llm_service import LLMError, LLMService, SQLGeneration, _classify
from backend.app.services.ollama_client import get_json, post_json
from backend.app.services.rag.embedding_service import EmbeddingService, _check_texts, _validate_vectors

from experiments.registry import EMBEDDERS, Embedder, LLMS, LLM, slug

ROOT = Path(__file__).resolve().parent.parent
EXP_DIR = ROOT / "experiments"
RESULTS_DIR = EXP_DIR / "results"
INDEX_ROOT = ROOT / "storage" / "qdrant_exp"
REFERENCE_TIME = "2024-01-15T10:00:00"
TS_DATABASE = "medlens_ts"


def reference_time() -> dt.datetime:
    return dt.datetime.fromisoformat(REFERENCE_TIME).astimezone()


def run_settings(llm: str | None = None, embedder: str | None = None, num_ctx: int | None = None,
                 num_predict: int | None = None, database: str | None = None, timeout: float | None = None) -> Settings:
    """The .env settings with the experiment's model, embedder, index folder and limits swapped in."""
    s = get_settings()
    changes = {}
    if llm:
        changes["ollama_sql_model"] = llm
    if embedder:
        changes["ollama_embedding_model"] = embedder
        changes["qdrant_path"] = INDEX_ROOT / slug(embedder)
        changes["qdrant_collection"] = "medlens_knowledge"
        changes["ollama_timeout_seconds"] = max(s.ollama_timeout_seconds, 300)
    if num_ctx:
        changes["ollama_sql_num_ctx"] = num_ctx
    if num_predict:
        changes["ollama_sql_num_predict"] = num_predict
    if database:
        changes["mysql_database"] = database
    if timeout:
        changes["ollama_generation_timeout_seconds"] = timeout
    return dataclasses.replace(s, **changes)


class PrefixedEmbeddingService(EmbeddingService):
    """EmbeddingService with the query/document prefixes each embedding model was trained with.

    The production service hard-codes nomic's "search_query: "/"search_document: " prefixes; using
    them with other models would handicap those models, so every embedder gets its own (registry.py).
    """

    def __init__(self, settings: Settings, embedder: Embedder) -> None:
        super().__init__(settings)
        self.embedder = embedder
        self.truncated_inputs = 0

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._embed([self.embedder.document_prefix + t for t in _check_texts(texts)])

    def embed_query(self, question: str) -> list[float]:
        return self._embed([self.embedder.query_prefix + t for t in _check_texts([question])])[0]

    def _request(self, inputs: list[str]) -> list[list[float]]:
        payload = post_json(self.settings.ollama_base_url, "/api/embed",
                            {"model": self.model_name, "input": inputs, "truncate": self.embedder.truncate},
                            timeout=self.settings.ollama_timeout_seconds, error=LLMError)
        return _validate_vectors(payload, expected=len(inputs))


def ensure_index(embedder_tag: str, rebuild: bool = False) -> dict:
    """Build (once) the index for one embedding model in storage/qdrant_exp/<slug>. Returns its info."""
    from backend.app.repositories.vector_repository import VectorRepository
    from backend.app.services.rag.chunker import chunk_documents
    from backend.app.services.rag.document_loader import load_documents

    settings = run_settings(embedder=embedder_tag)
    embedder = EMBEDDERS[embedder_tag]
    chunks = chunk_documents(load_documents())
    marker = settings.qdrant_path / "built.json"
    if marker.exists() and not rebuild:
        info = json.loads(marker.read_text())
        if info.get("chunks") == len(chunks):
            return info
    service = PrefixedEmbeddingService(settings, embedder)
    started = dt.datetime.now()
    vectors = service.embed_documents([c.content for c in chunks])
    seconds = (dt.datetime.now() - started).total_seconds()
    settings.qdrant_path.mkdir(parents=True, exist_ok=True)
    with VectorRepository(settings) as repo:
        repo.sync(chunks, vectors, embedding_model=embedder_tag)
    info = {"embedder": embedder_tag, "chunks": len(chunks), "dimension": len(vectors[0]),
            "index_seconds": round(seconds, 2), "built": started.isoformat(timespec="seconds"),
            "query_prefix": embedder.query_prefix, "document_prefix": embedder.document_prefix,
            "truncate": embedder.truncate, "ollama": model_meta(embedder_tag)}
    marker.write_text(json.dumps(info, indent=2))
    return info


class ExperimentLLM(LLMService):
    """LLMService whose SQL request sets "think" per model (registry.LLM.think), or as overridden.

    "off": think=false (production setting); "omit": no think field (models without a thinking switch);
    "on": think=true; "low"/"medium"/"high": reasoning effort for models whose thinking cannot be disabled.
    Everything else (prompt, temperature 0, budget and reply checks) is the production code path.
    """

    def __init__(self, settings: Settings, think: str) -> None:
        super().__init__(settings)
        self.think = think
        self.last_thinking_chars = 0

    def _sql_chat(self, prompt) -> SQLGeneration:
        self.check_budget(prompt)
        body = {
            "model": self.model_name, "stream": False,
            "messages": [{"role": "system", "content": prompt.system}, {"role": "user", "content": prompt.user}],
            "options": {"num_ctx": self.settings.ollama_sql_num_ctx, "num_predict": self.settings.ollama_sql_num_predict,
                        "temperature": 0, "presence_penalty": 0},
        }
        if self.think == "off":
            body["think"] = False
        elif self.think == "on":
            body["think"] = True
        elif self.think in ("low", "medium", "high"):
            body["think"] = self.think
        payload = post_json(self.settings.ollama_base_url, "/api/chat", body,
                            timeout=self.settings.ollama_generation_timeout_seconds, error=LLMError)
        output, stats = self._read_reply(payload, self.settings.ollama_sql_num_predict)
        thinking = (payload.get("message") or {}).get("thinking") if isinstance(payload, dict) else None
        self.last_thinking_chars = len(thinking or "")
        return _classify(output, self.model_name, stats)


def model_meta(tag: str) -> dict:
    """Parameter count, quantization, family and digest as reported by Ollama for one model."""
    settings = get_settings()
    try:
        show = post_json(settings.ollama_base_url, "/api/show", {"model": tag}, timeout=30, error=LLMError)
    except LLMError as exc:
        return {"error": str(exc)}
    details = show.get("details", {}) if isinstance(show, dict) else {}
    info = show.get("model_info", {}) if isinstance(show, dict) else {}
    tags = get_json(settings.ollama_base_url, "/api/tags", timeout=30, error=LLMError)
    digest = next((m.get("digest") for m in tags.get("models", []) if m.get("name") == tag), None)
    size = next((m.get("size") for m in tags.get("models", []) if m.get("name") == tag), None)
    param_count = next((v for k, v in info.items() if k.endswith(".parameter_count")), None)
    expert_used = next((v for k, v in info.items() if k.endswith(".expert_used_count")), None)
    expert_count = next((v for k, v in info.items() if k.endswith(".expert_count")), None)
    return {"parameter_size": details.get("parameter_size"), "parameter_count": param_count,
            "quantization": details.get("quantization_level"), "family": details.get("family"),
            "format": details.get("format"), "digest": digest, "file_bytes": size,
            "experts": expert_count, "experts_used": expert_used,
            "capabilities": show.get("capabilities") if isinstance(show, dict) else None}


def loaded_vram(tag: str) -> dict:
    """VRAM and total memory Ollama reports for a loaded model (GET /api/ps)."""
    ps = get_json(get_settings().ollama_base_url, "/api/ps", timeout=10, error=LLMError)
    for m in ps.get("models", []):
        if m.get("name") == tag or m.get("model") == tag:
            return {"size_bytes": m.get("size"), "vram_bytes": m.get("size_vram"), "context_length": m.get("context_length")}
    return {}


def unload(tag: str) -> None:
    """Ask Ollama to unload a model so the next one starts with a free GPU."""
    try:
        post_json(get_settings().ollama_base_url, "/api/generate", {"model": tag, "keep_alive": 0}, timeout=60, error=LLMError)
    except LLMError:
        pass


def gpu_info() -> dict:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
        name, mem, driver = [x.strip() for x in out.split(",")]
        return {"gpu": name, "memory": mem, "driver": driver}
    except Exception as exc:  # noqa: BLE001 - informational only
        return {"error": str(exc)}


def ollama_version() -> str | None:
    try:
        return get_json(get_settings().ollama_base_url, "/api/version", timeout=5, error=LLMError).get("version")
    except LLMError:
        return None


__all__ = ["EMBEDDERS", "LLMS", "LLM", "Embedder", "slug"]
