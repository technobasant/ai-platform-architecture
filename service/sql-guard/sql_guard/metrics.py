"""Prometheus metrics, one registry per app instance (so tests can build many apps)."""

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, Info

REPAIR_TRIGGERS = (
    "explain",
    "no_sql",
)  # why a p6 repair turn was sent: Trino rejected EXPLAIN, or the reply had no SQL
REJECTION_REASONS = (
    "unauthorized",
    "rate_limited",
)  # requests turned away before the pipeline; the principal is never a label
STAGES = ("retrieve", "generate", "validate", "explain", "execute", "retry_generate")
# seconds: validate and retrieve are sub-millisecond, generate and execute run from 100 ms to the 30 s timeout
LAT_BUCKETS = (0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60)
TOKEN_BUCKETS = (8, 16, 32, 64, 96, 128, 192, 256, 384, 512, 768, 1024, 2048)


class Metrics:
    def __init__(self):
        self.registry = CollectorRegistry()
        self.requests = Counter(
            "sqlguard_requests_total",
            "Requests by outcome: ok, rejected:<reason>, model_error, trino_error, timeout, internal_error",
            ["outcome"],
            registry=self.registry,
        )
        self.stage = Histogram(
            "sqlguard_stage_seconds",
            "Latency per pipeline stage",
            ["stage"],
            buckets=LAT_BUCKETS,
            registry=self.registry,
        )
        self.total = Histogram(
            "sqlguard_request_seconds",
            "End-to-end request latency",
            buckets=LAT_BUCKETS,
            registry=self.registry,
        )
        self.completion_tokens = Histogram(
            "sqlguard_completion_tokens",
            "Completion tokens per model call",
            buckets=TOKEN_BUCKETS,
            registry=self.registry,
        )
        self.prompt_tokens = Histogram(
            "sqlguard_prompt_tokens",
            "Prompt tokens per model call",
            buckets=(128, 256, 384, 512, 768, 1024, 1536, 2048, 3072, 4096, 8192),
            registry=self.registry,
        )
        self.trino_errors = Counter(
            "sqlguard_trino_errors_total",
            "Trino error names seen on EXPLAIN or execution",
            ["error"],
            registry=self.registry,
        )
        self.retries = Counter(
            "sqlguard_retries_total",
            "Fix-and-retry after Trino rejected EXPLAIN: fixed (second EXPLAIN "
            "passed) or failed (any other end)",
            ["outcome"],
            registry=self.registry,
        )
        self.repair_turns = Counter(
            "sqlguard_repair_turns_total",
            "Repair turns sent to the model in pipeline p6, by trigger",
            ["trigger"],
            registry=self.registry,
        )
        self.rejections = Counter(
            "sqlguard_rejections_total",
            "Requests refused before the pipeline: unauthorized (missing or "
            "unknown bearer token) or rate_limited",
            ["reason"],
            registry=self.registry,
        )
        self.model = Info(
            "sqlguard_model", "Model and pipeline served by this process (value 1)", registry=self.registry
        )
        self.inflight = Gauge(
            "sqlguard_inflight_requests", "Requests being processed", registry=self.registry
        )
        for s in STAGES:  # make every series exist from the first scrape
            self.stage.labels(s)
        for o in ("fixed", "failed"):
            self.retries.labels(o)
        for t in REPAIR_TRIGGERS:
            self.repair_turns.labels(t)
        for r in REJECTION_REASONS:
            self.rejections.labels(r)
        for o in ("ok", "model_error", "trino_error", "timeout", "internal_error"):
            self.requests.labels(o)

    def set_model_info(self, backend, model, model_sha256, pipeline, prompt_mode):
        self.model.info(
            {
                "backend": backend,
                "model": model,
                "model_sha256": model_sha256 or "unset",
                "pipeline": pipeline,
                "prompt_mode": prompt_mode,
            }
        )
