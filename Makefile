# Mainframe Terminal Automation Platform
#
# Every target here is implemented. None of them prints a success it did not
# observe, and none substitutes a fixture for the integration environment:
# `test-integration` reports NOT EXECUTED when the mainframe lab is absent,
# and a NOT EXECUTED stage is not a passing gate.

SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

PY := .venv/bin/python
UV := uv
LAB_ENV := lab/fixtures/gateway.lab.env
FIXTURE_PORT ?= 3271
GATEWAY_PORT ?= 8080
# Where postman-check sends the collection. Override when 8080 is taken:
#   make postman-check BASE_URL=http://127.0.0.1:8090
BASE_URL ?= http://127.0.0.1:$(GATEWAY_PORT)
RUN_DIR := .verification-scratch

export PYTHONDONTWRITEBYTECODE := 1

## ---------------------------------------------------------------- help

.PHONY: help
help: ## Show this help
	@awk 'BEGIN {FS = ":.*##"; printf "\nTargets:\n"} \
	  /^[a-zA-Z0-9_-]+:.*?##/ { printf "  \033[36m%-22s\033[0m %s\n", $$1, $$2 } \
	  /^##@/ { printf "\n\033[1m%s\033[0m\n", substr($$0, 5) }' $(MAKEFILE_LIST)
	@echo

##@ Setup

.PHONY: install
install: ## Create the virtualenv and install everything
	$(UV) sync --all-groups
	@$(PY) -c "import tnz, fastapi, pydantic; print(f'tnz {tnz.__version__}, fastapi {fastapi.__version__}, pydantic {pydantic.VERSION}')"

.PHONY: clean
clean: ## Remove caches and scratch output
	@$(PY) scripts/clean.py

##@ Quality

.PHONY: lint
lint: ## Format check and lint
	.venv/bin/ruff format --check src tests lab scripts
	.venv/bin/ruff check src tests lab scripts

.PHONY: format
format: ## Apply formatting
	.venv/bin/ruff format src tests lab scripts
	.venv/bin/ruff check --fix src tests lab scripts

.PHONY: typecheck
typecheck: ## Type-check the gateway package
	.venv/bin/mypy

##@ Tests

.PHONY: test-unit
test-unit: ## Unit tests: models, policy, framing, coordinates
	.venv/bin/pytest tests/unit -q

.PHONY: test-api
test-api: ## API tests through the FastAPI test client
	.venv/bin/pytest tests/api -q

.PHONY: test-contract
test-contract: ## The OpenAPI document matches the application
	.venv/bin/pytest tests/contract -q

.PHONY: test-protocol
test-protocol: ## The adapter against lab/protocol-server, over real sockets
	.venv/bin/pytest tests/protocol -q -m protocol

.PHONY: test-security
test-security: ## The mandatory negative tests
	.venv/bin/pytest tests/security -q

.PHONY: test-resilience
test-resilience: ## Worker crash, lease expiry, fencing, cleanup
	.venv/bin/pytest tests/resilience -q

.PHONY: test-concurrency
test-concurrency: ## Serial execution and independent concurrent sessions
	.venv/bin/pytest tests/concurrency -q

.PHONY: test
test: test-unit test-api test-contract test-security test-resilience test-concurrency test-protocol ## Everything except integration

.PHONY: test-integration
test-integration: ## Real-host tests. Requires the Hercules/MVS lab
	@scripts/lab/integration.sh

.PHONY: test-tls
test-tls: ## TLS to a host, through lab/tls-proxy. Disturbs the lab's terminals
	@scripts/lab/tls.sh

.PHONY: coverage
coverage: ## Coverage over the security-critical and session-control paths
	.venv/bin/pytest tests/unit tests/api tests/security tests/contract \
	  --cov=mainframe_gateway --cov-report=term-missing

##@ The lab

.PHONY: lab-up
lab-up: ## Start the Hercules/MVS integration environment
	@scripts/lab/hercules.sh up

.PHONY: lab-health
lab-health: ## Check the lab is answering TN3270
	@scripts/lab/hercules.sh health

.PHONY: lab-down
lab-down: ## Stop the lab
	@scripts/lab/hercules.sh down

.PHONY: lab-smoke
lab-smoke: ## End-to-end REST walkthrough against whichever lab target is up
	@scripts/lab/smoke.sh

.PHONY: fixture-up
fixture-up: ## Start the protocol fixture server in the background
	@mkdir -p $(RUN_DIR)
	@$(PY) lab/protocol-server/tn3270_server.py --port $(FIXTURE_PORT) --scenario normal \
	  > $(RUN_DIR)/fixture.log 2>&1 & echo $$! > $(RUN_DIR)/fixture.pid
	@sleep 1
	@$(PY) scripts/lab/probe_tn3270.py --port $(FIXTURE_PORT) --timeout 5

.PHONY: fixture-down
fixture-down: ## Stop the protocol fixture server
	@$(PY) scripts/lab/stop_fixture.py

.PHONY: run
run: ## Run the gateway with the lab configuration
	@set -a; . $(LAB_ENV); set +a; $(PY) -m mainframe_gateway

##@ Release

.PHONY: openapi
openapi: ## Regenerate docs/api/openapi.json from the application
	@$(PY) scripts/export_openapi.py docs/api/openapi.json
	@echo "wrote docs/api/openapi.json"

.PHONY: postman
postman: ## Regenerate examples/postman/ from the OpenAPI document
	@$(PY) scripts/export_postman.py

.PHONY: postman-check
postman-check: ## Send every request in the collection to a running gateway
	@$(PY) scripts/verification/run_postman.py $(BASE_URL)

.PHONY: verify
verify: ## Run every available layer and write verification-report.json
	@$(PY) scripts/verification/run_all.py

.PHONY: sbom
sbom: ## Write a dependency manifest for the locked set
	@mkdir -p $(RUN_DIR)
	$(UV) export --format requirements-txt --no-hashes -o $(RUN_DIR)/requirements.txt
	@echo "dependency list at $(RUN_DIR)/requirements.txt"
