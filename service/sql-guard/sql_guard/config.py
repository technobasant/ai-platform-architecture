"""Runtime configuration, read from environment variables (prefix SQLGUARD_)."""

import os
from dataclasses import dataclass

PROMPT_MODES = (
    "zero",
    "few_rules",
)  # zero = arm A (zero-shot); few_rules = arm C (3 shots + the Trino rules)
BACKENDS = (
    "llama",
    "anthropic",
)  # llama = llama-server (OpenAI-compatible); anthropic = hosted, needs the anthropic SDK (image: build with --build-arg HOSTED=1)
PIPELINES = (
    "single",
    "p6",
)  # single = one prompt, at most one fix-and-retry; p6 = 3 retrieved examples + repair turns
HOSTED_MAX_TOKENS = 16000  # hosted default: max_tokens includes the thinking tokens of the hosted model


def _f(name, default):
    return float(os.environ.get(name, default))


def _i(name, default):
    return int(os.environ.get(name, default))


@dataclass(frozen=True)
class Config:
    model_url: str = "http://127.0.0.1:8097"  # llama-server, OpenAI-compatible
    model_name: str = "qwen3.5-4b"  # llama-server ignores it; sent for clients that log it
    trino_url: str = "http://127.0.0.1:8095"
    trino_user: str = "sql_guard"
    trino_schema: str = "tiny"  # the only schema of the tpch/tpcds catalogs the guard serves
    top_k: int = 5  # tables put in the prompt
    llm_timeout_s: float = 90.0  # includes queueing inside llama-server when all slots are busy
    llm_max_tokens: int = 512
    explain_timeout_s: float = 10.0
    exec_timeout_s: float = 30.0
    default_max_rows: int = 1000
    hard_max_rows: int = 10000
    max_question_chars: int = 1000
    retry_on_explain_error: int = (
        1  # extra model calls after Trino rejects EXPLAIN (0 = off, 1 = one fix-and-retry)
    )
    prompt_mode: str = "zero"  # "zero" | "few_rules"; checked in create_app
    shots_file: str = "data/v2/train.jsonl"  # few-shot pool (few_rules only); relative to the study checkout (/app in the image) unless absolute
    backend: str = "llama"  # "llama" | "anthropic"; checked in create_app
    effort: str = "high"  # anthropic only: output_config effort (the studied hosted reference used high)
    model_sha256: str = ""  # provenance of the served weights; reported in sqlguard_model_info and the log
    pipeline: str = "single"  # "single" | "p6"; checked in create_app
    max_repairs: int = 3  # p6: repair turns after a failed EXPLAIN (P6 of the study used 3)
    retrieval_file: str = "data/v3/train.jsonl"  # p6: pool of the 3 retrieved examples (the pool P6 used); relative to the study checkout (/app in the image)
    context_tokens: int = (
        8192  # p6: stop repairing when the next turn would not fit (llama -c 8192); 0 = no limit
    )
    tokens_file: str = ""  # lines "<principal> <sha256 of the bearer token>"; empty = authentication off
    rate_per_min: float = 0.0  # requests per minute per principal (token bucket); 0 = off

    @staticmethod
    def from_env():
        d = Config()
        backend = os.environ.get("SQLGUARD_BACKEND", d.backend)
        return Config(
            model_url=os.environ.get("SQLGUARD_MODEL_URL", d.model_url).rstrip("/"),
            model_name=os.environ.get("SQLGUARD_MODEL_NAME", d.model_name),
            trino_url=os.environ.get("SQLGUARD_TRINO_URL", d.trino_url).rstrip("/"),
            trino_user=os.environ.get("SQLGUARD_TRINO_USER", d.trino_user),
            trino_schema=os.environ.get("SQLGUARD_TRINO_SCHEMA", d.trino_schema),
            top_k=_i("SQLGUARD_TOP_K", d.top_k),
            llm_timeout_s=_f("SQLGUARD_LLM_TIMEOUT_S", d.llm_timeout_s),
            llm_max_tokens=_i(
                "SQLGUARD_LLM_MAX_TOKENS", HOSTED_MAX_TOKENS if backend == "anthropic" else d.llm_max_tokens
            ),
            explain_timeout_s=_f("SQLGUARD_EXPLAIN_TIMEOUT_S", d.explain_timeout_s),
            exec_timeout_s=_f("SQLGUARD_EXEC_TIMEOUT_S", d.exec_timeout_s),
            default_max_rows=_i("SQLGUARD_DEFAULT_MAX_ROWS", d.default_max_rows),
            hard_max_rows=_i("SQLGUARD_HARD_MAX_ROWS", d.hard_max_rows),
            max_question_chars=_i("SQLGUARD_MAX_QUESTION_CHARS", d.max_question_chars),
            retry_on_explain_error=_i("SQLGUARD_RETRY_ON_EXPLAIN_ERROR", d.retry_on_explain_error),
            prompt_mode=os.environ.get("SQLGUARD_PROMPT_MODE", d.prompt_mode),
            shots_file=os.environ.get("SQLGUARD_SHOTS_FILE", d.shots_file),
            backend=backend,
            effort=os.environ.get("SQLGUARD_EFFORT", d.effort),
            model_sha256=os.environ.get("SQLGUARD_MODEL_SHA256", d.model_sha256),
            pipeline=os.environ.get("SQLGUARD_PIPELINE", d.pipeline),
            max_repairs=_i("SQLGUARD_MAX_REPAIRS", d.max_repairs),
            retrieval_file=os.environ.get("SQLGUARD_RETRIEVAL_FILE", d.retrieval_file),
            context_tokens=_i("SQLGUARD_CONTEXT_TOKENS", d.context_tokens),
            tokens_file=os.environ.get("SQLGUARD_TOKENS_FILE", d.tokens_file),
            rate_per_min=_f("SQLGUARD_RATE_PER_MIN", d.rate_per_min),
        )
