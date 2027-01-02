.DEFAULT_GOAL := help
.PHONY: help install lint format typecheck test test-cov check clean \
        sim-build sim-up sim-down sim-logs sim-ps sim-smoke sim-scenario sim-mem \
        api mcp bench frontend-data resolve a2a-up a2a-down a2a-ps a2a-smoke sim-traffic \
        campaign-status campaign-logs campaign-run campaign-stop campaign-pause \
        campaign-resume campaign-install campaign-uninstall

CODE := src tests simulation/src

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

install: ## Create venv and install dev dependencies
	uv sync --extra dev

lint: ## Run Ruff linter
	uv run ruff check $(CODE)

format: ## Auto-format with Ruff
	uv run ruff format $(CODE)
	uv run ruff check --fix $(CODE)

typecheck: ## Run mypy (strict on core, relaxed decorators for sim)
	uv run mypy src simulation/src

test: ## Run the test suite
	uv run pytest

test-cov: ## Run tests with coverage report
	uv run pytest --cov --cov-report=term-missing

check: lint typecheck test ## Run lint + typecheck + tests (CI gate)

clean: ## Remove caches and build artifacts
	rm -rf .pytest_cache .mypy_cache .ruff_cache htmlcov .coverage coverage.xml
	find . -type d -name __pycache__ -prune -exec rm -rf {} +

# --- Simulation (Phase 2) --------------------------------------------------
# SIM_PORT_OFFSET shifts the simulation's host ports (8080-8082 -> 8080+N ...)
# when they are taken; set OPSPILOT_SIM_PORT_OFFSET=N for the API/agents too.
SIM_PORT_OFFSET ?= 0
COMPOSE := OPSPILOT_SIM_GATEWAY_PORT=$$((8080+$(SIM_PORT_OFFSET))) \
           OPSPILOT_SIM_ORDER_PORT=$$((8081+$(SIM_PORT_OFFSET))) \
           OPSPILOT_SIM_PAYMENT_PORT=$$((8082+$(SIM_PORT_OFFSET))) \
           docker compose -f simulation/docker-compose.yml
ARCH ?= router
SCENARIO ?= payment-latency-cascade
SUITE ?= core

sim-build: ## Build the simulation image
	$(COMPOSE) build

sim-up: ## Build + start the 3 simulated services
	$(COMPOSE) up -d --build
	$(COMPOSE) ps

sim-down: ## Stop and remove the simulated services
	$(COMPOSE) down

sim-ps: ## Show simulation container status
	$(COMPOSE) ps

sim-logs: ## Tail simulation logs
	$(COMPOSE) logs -f --tail=50

sim-smoke: ## Drive a healthy checkout through the chain
	uv run python simulation/scenarios/run_scenario.py --smoke --port-offset $(SIM_PORT_OFFSET)

sim-scenario: ## Run a labeled incident scenario (SCENARIO=<id>)
	uv run python simulation/scenarios/run_scenario.py --scenario $(SCENARIO) --port-offset $(SIM_PORT_OFFSET)

sim-traffic: ## Background checkout traffic, 1 req/s (SECONDS=600)
	uv run python simulation/scenarios/run_scenario.py --traffic $(or $(SECONDS),600) --port-offset $(SIM_PORT_OFFSET)

api: ## Run the FastAPI backend (http://127.0.0.1:8000, /docs for Swagger)
	uv run python -m opspilot_ai.api

mcp: ## Run the MCP server (stdio) exposing the investigation tools
	uv run python -m opspilot_ai.mcp_server

bench: ## Benchmark (ARCH=v1|v2|v3|v4|router|router_multi); SUITE=core|held-out|devops|challenge|production|dev|heldout
	uv run python -m opspilot_ai.evaluation --architecture $(ARCH) --suite $(SUITE)

eval-offline: ## Phase-15 deterministic evaluation ($0): datasets, baselines, gate, replay
	uv run python -m opspilot_ai.evaluation.phase15_eval
	uv run python -m opspilot_ai.evaluation.routing_eval

eval-check: ## CI gate: offline evaluation must reproduce the committed results
	uv run python -m opspilot_ai.evaluation.phase15_eval --check
	uv run python -m opspilot_ai.evaluation.routing_eval --check
	uv run python -m opspilot_ai.evaluation.retrieval_eval --check
	uv run python -m opspilot_ai.evaluation.mcp_eval --check
	uv run python -m opspilot_ai.evaluation.heldout_v2 --check
	uv run python -m opspilot_ai.evaluation.ten_services --check
	uv run python -m opspilot_ai.evaluation.hard_cases --check
	uv run python -m opspilot_ai.evaluation.hard_cases_v2 --check
	uv run python -m opspilot_ai.evaluation.hard_cases_v3 --check
	uv run python -m opspilot_ai.evaluation.ablation --check

security-check: ## Security regression gate: auth/JWT/replay/limits/workflow/cancel tests + secret scan
	uv run pytest -q -p no:cacheprovider tests/test_security.py tests/test_a2a_auth.py \
		tests/test_api_limits.py tests/test_remediation_workflow.py \
		tests/test_remediation_hardening.py tests/test_a2a_cancel_trace.py \
		tests/test_api_console.py tests/test_retrieval_memory.py
	uv run python scripts/secret_scan.py

frontend-data: ## Regenerate dashboard benchmark data from benchmarks/report.json
	uv run python -m opspilot_ai.evaluation.frontend
	uv run python -m opspilot_ai.evaluation.demo_data

A2A_COMPOSE := docker compose -f a2a-compose.yml

console: ## Console UI (Vite, :5173) for an API on API_PORT (default 8000): make api in another shell
	cd frontend && VITE_API_BASE=http://127.0.0.1:$${API_PORT:-8000} npx vite --port 5173

api-container-smoke: ## Build + smoke-test the API container (offline, mock LLM)
	./scripts/api_container_smoke.sh

a2a-up: ## Build + start the 2 V5 A2A specialist agent containers
	$(A2A_COMPOSE) up -d --build
	$(A2A_COMPOSE) ps

a2a-down: ## Stop and remove the A2A specialist agents
	$(A2A_COMPOSE) down

a2a-ps: ## Show A2A agent container status
	$(A2A_COMPOSE) ps

a2a-smoke: ## Prove cross-container A2A (discover + delegate to both agents; 2 LLM calls)
	uv run python scripts/a2a_smoke.py

resolve: ## Live autonomous resolution demo (SCENARIO=<id>, auto-approve)
	uv run python -m opspilot_ai.remediation --scenario $(SCENARIO) --auto

sim-mem: ## Show per-container memory usage
	docker stats --no-stream --format "table {{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}" \
		opspilot-api-gateway opspilot-order-service opspilot-payment-service

# --- Live benchmark campaign (free tier, global quota gate, launchd) ----------
CAMPAIGN := uv run python -m opspilot_ai.evaluation.campaign
campaign-status: ## Campaign progress, today's quota use, LaunchAgent state
	@$(CAMPAIGN) status
campaign-logs: ## Tail today's campaign log (Pacific day)
	@tail -n 60 $$(ls -t benchmarks/live/logs/*-PT.log | head -1)
campaign-run: ## Safe manual run now (same lock, caps and checks as the schedule)
	$(CAMPAIGN) tick
campaign-stop: ## Ask the active run to stop after its current case
	@$(CAMPAIGN) stop
campaign-pause: ## Pause scheduled runs (ticks exit without calling the provider)
	@$(CAMPAIGN) pause
campaign-resume: ## Resume scheduled runs
	@$(CAMPAIGN) resume
campaign-install: ## Install + load the user LaunchAgent (hourly tick at :45)
	@$(CAMPAIGN) install --uv "$$(command -v uv)"
campaign-uninstall: ## Unload and remove the LaunchAgent
	@$(CAMPAIGN) uninstall
