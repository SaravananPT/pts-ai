.DEFAULT_GOAL := help
.PHONY: help install lint format typecheck test test-cov check clean

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

install: ## Create venv and install dev dependencies
	uv sync --extra dev

lint: ## Run Ruff linter
	uv run ruff check src tests

format: ## Auto-format with Ruff
	uv run ruff format src tests
	uv run ruff check --fix src tests

typecheck: ## Run mypy (strict)
	uv run mypy src

test: ## Run the test suite
	uv run pytest

test-cov: ## Run tests with coverage report
	uv run pytest --cov --cov-report=term-missing

check: lint typecheck test ## Run lint + typecheck + tests (CI gate)

clean: ## Remove caches and build artifacts
	rm -rf .pytest_cache .mypy_cache .ruff_cache htmlcov .coverage coverage.xml
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
