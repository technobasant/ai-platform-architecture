# Entry points of the sql-guard service. GNU make; run `make -C service/sql-guard` for the target list.
#
# STUDY_DIR is the checkout of https://github.com/technobasant/lakehouse-sql-slm at the commit in STUDY_COMMIT: the service
# imports that repository's `sqlgen` and `eval` packages and reads its data files. Targets that run Python use the `guard`
# dependency group of the repository pyproject (uv run --group guard).

SHELL := /bin/bash
.DEFAULT_GOAL := help

REPO        := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))../..)
SERVICE     := $(REPO)/service/sql-guard
COMPOSE     := $(SERVICE)/deploy/compose.yaml
GUARD_URL   ?= http://127.0.0.1:8098
PROM_IMAGE  ?= prom/prometheus:v3.16.0
PY          := cd $(REPO) && PYTHONPATH="$(STUDY_DIR):$(SERVICE)" uv run --group guard python

.PHONY: help need-study test serve-up serve-down smoke loadtest canary-once rules-check compose-check acl-check

help: ## Show this list
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z_-]+:.*## / {printf "  %-14s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

need-study:
	@test -n "$(STUDY_DIR)" || { echo "set STUDY_DIR to the study checkout (commit in service/sql-guard/STUDY_COMMIT)"; exit 2; }

test: need-study ## Unit tests of the service (tests/sql_guard); needs STUDY_DIR
	cd $(REPO) && STUDY_DIR="$(STUDY_DIR)" uv run --group guard pytest -q tests/sql_guard

serve-up: need-study ## Start Trino with access control, the guard, Prometheus, Grafana and the canary (llama-server must already run on 8097)
	STUDY_DIR="$(STUDY_DIR)" docker compose -f $(COMPOSE) up -d --build

serve-down: need-study ## Stop the serving stack
	STUDY_DIR="$(STUDY_DIR)" docker compose -f $(COMPOSE) down

smoke: need-study ## Send the smoke questions to a running guard (GUARD_URL)
	$(PY) -m sql_guard.smoke --url $(GUARD_URL)

loadtest: need-study ## Load test a running guard; needs LABEL=<name>, optional OUT=<dir> (see sql_guard/loadtest.py run --help)
	@test -n "$(LABEL)" || { echo "usage: make loadtest LABEL=<run name> [OUT=results/sql-guard/<dir>]"; exit 2; }
	$(PY) -m sql_guard.loadtest run --url $(GUARD_URL) --label "$(LABEL)" $(if $(OUT),--out-dir $(OUT),)

canary-once: need-study ## Run the canary sample once against a running guard and print the ratios
	$(PY) -m sql_guard.canary --url $(GUARD_URL) --once

rules-check: ## promtool check rules on deploy/prometheus/alerts.yml (runs a short-lived container)
	docker run --rm --entrypoint promtool -v "$(SERVICE)/deploy/prometheus:/r:ro" $(PROM_IMAGE) check rules /r/alerts.yml

compose-check: need-study ## Validate the compose files (this service and the study's lab Trino) without starting anything
	STUDY_DIR="$(STUDY_DIR)" docker compose -f $(COMPOSE) config -q
	docker compose -f $(STUDY_DIR)/docker/compose.yaml config -q

acl-check: need-study ## Run the Trino access-control conformance cases against TRINO_URL (default 127.0.0.1:8095; needs the deploy Trino)
	$(PY) $(SERVICE)/deploy/check_acl.py --url $${TRINO_URL:-http://127.0.0.1:8095}
