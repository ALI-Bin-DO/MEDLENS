"""Models compared in the experiments, each with the reason it was chosen.

Selection constraints (apply to every model, see experiments/DESIGN.md):
  C1 open weights, run locally through Ollama: patient data must not leave the machine;
  C2 fits one 32 GB GPU (RTX 5090) at the default Ollama quantization (Q4_K_M unless stated);
  C3 instruction-tuned and able to follow the existing SQL prompt without changes.
Every model is run with the same prompt, context, temperature 0 and validator; only the model changes.
Exact parameter counts, quantization and model digests are read from Ollama at run time and stored
with every result, so the tables never rely on the values written here.
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class LLM:
    tag: str
    family: str
    group: str  # experiment(s) the model belongs to
    reason: str
    think: str = "off"  # "off": send think=false; "omit": model has no thinking switch; "low": reasoning model


@dataclass(frozen=True)
class Embedder:
    tag: str
    reason: str
    query_prefix: str = ""
    document_prefix: str = ""
    truncate: bool = False  # True only for models whose context is shorter than our longest chunk
    notes: str = ""


BASELINE_LLM = "qwen3.5:4b"
BASELINE_EMBEDDER = "nomic-embed-text:v1.5"

LLMS: dict[str, LLM] = {m.tag: m for m in [
    # E1 - scaling within one family. Same tokenizer, training recipe and chat template, so the
    # parameter count is the only variable. Qwen3.5 is the baseline family of the Phase 1-3 system.
    LLM("qwen3.5:0.8b", "qwen3.5", "E1", "Smallest Qwen3.5: lower bound of the scaling curve; runs on almost any CPU."),
    LLM("qwen3.5:2b", "qwen3.5", "E1", "Edge-device size; tests whether ~2B is enough for schema-grounded SQL."),
    LLM("qwen3.5:4b", "qwen3.5", "E1,baseline", "Production model of MedLens Phases 1-3 (baseline for every comparison)."),
    LLM("qwen3.5:9b", "qwen3.5", "E1", "Mid-size: largest Qwen3.5 dense model that fits an 8-12 GB consumer GPU."),
    LLM("qwen3.5:27b", "qwen3.5", "E1", "Largest dense Qwen3.5 that fits 32 GB at Q4: upper bound for local dense models."),
    LLM("qwen3.5:35b", "qwen3.5", "E1-moe", "Mixture-of-experts variant: many total, few active parameters; tests whether MoE gives large-model accuracy at small-model latency."),
    # E2 - model family at comparable size (3-9B): architecture and training data vary, size roughly fixed.
    LLM("llama3.2:3b", "llama", "E2", "Meta Llama 3.2 3B: most widely deployed small open model; common baseline in text-to-SQL papers.", think="omit"),
    LLM("llama3.1:8b", "llama", "E2", "Meta Llama 3.1 8B: standard 8B reference model in text-to-SQL literature.", think="omit"),
    LLM("phi4-mini:3.8b", "phi", "E2", "Microsoft Phi-4-mini: trained heavily on synthetic reasoning/code data; same size class as the baseline.", think="omit"),
    LLM("gemma4:e4b", "gemma", "E2", "Google Gemma 4 E4B: newest Google small model, ~4B effective parameters, same size class as the baseline."),
    LLM("granite4:3b", "granite", "E2", "IBM Granite 4: enterprise-oriented model trained for tool use and structured output.", think="omit"),
    LLM("ministral-3:8b", "mistral", "E2", "Mistral Ministral 3 8B: European model family, 8B size class.", think="omit"),
    # E3 - domain specialisation: code- and SQL-tuned models vs general models of the same size.
    LLM("qwen2.5-coder:7b", "qwen-coder", "E3", "Code-specialised Qwen2.5 7B: strong Spider/BIRD results among small open models.", think="omit"),
    LLM("qwen2.5-coder:14b", "qwen-coder", "E3", "Code-specialised 14B: tests whether code specialisation scales.", think="omit"),
    LLM("qwen2.5-coder:32b", "qwen-coder", "E3", "Largest code-specialised dense model that fits 32 GB.", think="omit"),
    LLM("qwen3-coder:30b", "qwen-coder", "E3", "Qwen3-Coder MoE (3B active): newer code model with small active size.", think="omit"),
    LLM("sqlcoder:7b", "sqlcoder", "E3", "Defog SQLCoder 7B: fine-tuned only for text-to-SQL; tests narrow fine-tuning vs modern general models.", think="omit"),
    # E4 - larger general models (12-31B) from other families, to separate family effects from size.
    LLM("gemma4:12b", "gemma", "E4", "Gemma 4 12B: mid-size point for the Gemma family."),
    LLM("gemma4:31b", "gemma", "E4", "Gemma 4 31B: largest Gemma that fits 32 GB."),
    LLM("phi4:14b", "phi", "E4", "Phi-4 14B: larger Phi model, reasoning-oriented training data.", think="omit"),
    LLM("mistral-small3.2:24b", "mistral", "E4", "Mistral Small 3.2 24B: strong instruction following at 24B.", think="omit"),
    # E6 - reasoning model with an always-on chain of thought (cannot be switched off).
    LLM("gpt-oss:20b", "gpt-oss", "E6", "OpenAI open-weight reasoning model (MoE, ~3.6B active); thinking cannot be disabled, run at low effort.", think="low"),
    # E5 - quantization of the same weights (baseline sizes): accuracy vs memory.
    LLM("qwen3.5:4b-q8_0", "qwen3.5", "E5", "Baseline weights at 8-bit: does Q4 quantization cost accuracy?"),
    LLM("qwen3.5:4b-bf16", "qwen3.5", "E5", "Baseline weights unquantized (bf16): reference point for quantization loss."),
    LLM("qwen3.5:9b-q8_0", "qwen3.5", "E5", "9B at 8-bit: Q4 vs Q8 at a second size."),
    LLM("qwen3.5:27b-q8_0", "qwen3.5", "E5", "27B at 8-bit (~28 GB): largest Q8 model that fits 32 GB."),
]}

QWEN_INSTRUCT = ("Instruct: Given a question about a hospital database, retrieve reference material and "
                 "example questions with SQL that answer similar questions\nQuery:")

EMBEDDERS: dict[str, Embedder] = {e.tag: e for e in [
    Embedder("all-minilm:l6-v2", "23M parameters: tiny general sentence encoder, lower bound for retrieval quality.",
             truncate=True, notes="256-token window; longer documentation chunks are truncated (recorded)."),
    Embedder("nomic-embed-text:v1.5", "137M, 8K context: production embedder of MedLens Phases 1-3 (baseline).",
             "search_query: ", "search_document: "),
    Embedder("granite-embedding:278m", "IBM Granite multilingual 278M: enterprise retrieval model, no task prefix."),
    Embedder("embeddinggemma:300m", "Google EmbeddingGemma 300M: newest small embedder designed for on-device RAG.",
             "task: search result | query: ", "title: none | text: "),
    Embedder("mxbai-embed-large:335m", "mixedbread 335M: strong MTEB retrieval score in the BERT-large class.",
             "Represent this sentence for searching relevant passages: ", ""),
    Embedder("snowflake-arctic-embed2:568m", "Snowflake Arctic Embed 2.0 (568M): retrieval-specialised, long context.",
             "query: ", ""),
    Embedder("bge-m3:567m", "BAAI BGE-M3 (568M): widely used multilingual retriever, no prefix needed (dense mode)."),
    Embedder("qwen3-embedding:0.6b", "Qwen3-Embedding 0.6B: LLM-based embedder; smallest of a size series.", QWEN_INSTRUCT, ""),
    Embedder("qwen3-embedding:4b", "Qwen3-Embedding 4B: tests whether embedder size improves retrieval.", QWEN_INSTRUCT, ""),
    Embedder("qwen3-embedding:8b", "Qwen3-Embedding 8B: top of the MTEB leaderboard among open models at release.", QWEN_INSTRUCT, ""),
]}


def slug(tag: str) -> str:
    return tag.replace(":", "_").replace(".", "-").replace("/", "_")
