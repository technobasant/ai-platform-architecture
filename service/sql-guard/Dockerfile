# Build context: the repository root, with the study checkout as the named context `study`:
#   docker build --build-context study=<study checkout at the commit in service/sql-guard/STUDY_COMMIT> \
#     -f service/sql-guard/Dockerfile -t sql-guard .
# Compose does the same through build.additional_contexts (service/sql-guard/deploy/compose.yaml, STUDY_DIR).
FROM python:3.13.18-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY service/sql-guard/requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt
# few_rules mode counts shot tokens with Tokenizer.from_file only; --no-deps skips huggingface_hub, which that path never imports
RUN pip install --no-deps tokenizers==0.23.3
# the hosted backend (SQLGUARD_BACKEND=anthropic) needs the SDK: build with --build-arg HOSTED=1 (same pin as the guard group of the repository pyproject)
ARG HOSTED=0
RUN if [ "$HOSTED" = "1" ]; then pip install anthropic==2.20.0; fi
# only what the guard imports from the study: the shared helpers, the prompt builder, the shot picker, the validator, the
# table retrieval, and the table definitions
COPY --from=study sqlgen/__init__.py sqlgen/common.py sqlgen/prompt.py sqlgen/shots.py sqlgen/validate.py sqlgen/retrieval.py sqlgen/
# pipeline p6 imports the evaluation's own functions (eval.pipeline and what it imports), so the prompts are the ones measured
COPY --from=study sqlgen/trino.py sqlgen/keys.py sqlgen/
COPY --from=study eval/__init__.py eval/pipeline.py eval/run_baseline.py eval/score.py eval/fallback_sample.py eval/
COPY --from=study data/schema_ddl.json data/
# few-shot pool for SQLGUARD_PROMPT_MODE=few_rules (the SQLGUARD_SHOTS_FILE default). few_rules also needs the Qwen3.5-4B
# tokenizer.json; deploy/compose.yaml mounts it at /models/tokenizer.json (SLM_TOKENIZER). The guard refuses to start without it.
COPY --from=study data/v2/train.jsonl data/v2/
# retrieval pool of pipeline p6 (the SQLGUARD_RETRIEVAL_FILE default): the pool the study's P6 arm retrieved from
COPY --from=study data/v3/train.jsonl data/v3/
# the service package; canary.py scores against a gold file that deploy/compose.yaml mounts and reuses the load test's helpers
COPY service/sql-guard/sql_guard/*.py sql_guard/
RUN useradd --system --uid 10001 guard
USER guard
EXPOSE 8098
HEALTHCHECK --interval=10s --timeout=3s --retries=5 CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8098/healthz', timeout=2).status == 200 else 1)"
CMD ["uvicorn", "sql_guard.app:app", "--host", "0.0.0.0", "--port", "8098", "--no-access-log"]
