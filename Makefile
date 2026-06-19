# Makefile — ambient-expense-agent
#
# Prerequisites (one-time):
#   brew install uv                        # https://docs.astral.sh/uv/
#   uv tool install google-agents-cli     # agents-cli
#
# Quick start:
#   make install
#   make playground          # opens http://localhost:8000

.DEFAULT_GOAL := help

# ── colours ──────────────────────────────────────────────────────────────────
CYAN  := \033[36m
RESET := \033[0m

.PHONY: help install playground run lint test clean

help:  ## Show this help
	@echo ""
	@echo "  ambient-expense-agent — local development targets"
	@echo ""
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  $(CYAN)%-15s$(RESET) %s\n", $$1, $$2}'
	@echo ""

# ── dependency management ─────────────────────────────────────────────────────

install:  ## Install all dependencies (main + dev + eval + lint extras)
	uv sync --all-extras

# ── local development ─────────────────────────────────────────────────────────

playground:  ## Launch the ADK web playground at http://127.0.0.1:8080/dev-ui/?app=expense_agent
	@echo "→ http://127.0.0.1:8080/dev-ui/?app=expense_agent"
	.venv/bin/adk web . --host 127.0.0.1 --port 8080 --allow_origins '*'

playground-agents-cli:  ## Same via agents-cli (requires uv run to not be memory-constrained)
	agents-cli playground

run:  ## Run the agent once with a JSON payload. Usage: make run MSG='{"amount":50,...}'
	@test -n "$(MSG)" || (echo "Usage: make run MSG='{\"amount\":50,...}'"; exit 1)
	agents-cli run '$(MSG)'

# ── code quality ──────────────────────────────────────────────────────────────

lint:  ## Run ruff + codespell
	agents-cli lint

lint-fix:  ## Auto-fix lint issues
	agents-cli lint --fix

test:  ## Run unit tests
	uv run pytest tests/ -v
# ── evaluation ────────────────────────────────────────────────────────────────

generate-traces: ## Generate evaluation traces
	.venv/bin/python tests/eval/generate_traces.py

grade: ## Run evaluation grading
	agents-cli eval grade --config tests/eval/eval_config.yaml

# ── housekeeping ──────────────────────────────────────────────────────────────

clean:  ## Remove virtualenv and uv cache
	rm -rf .venv
	uv cache clean

run-web:  ## Run the FastAPI web service on port 8080
	@echo "→ Starting FastAPI server on http://127.0.0.1:8080"
	.venv/bin/adk web . --host 127.0.0.1 --port 8080 --allow_origins '*' --no-reload

# ── ambient service ────────────────────────────────────────────────────────
run-ambient: ## Start the FastAPI ambient service on port 8080 (uses uvicorn)
	@echo "→ Starting ambient FastAPI server on http://127.0.0.1:8080"
	# Activate the virtual‑env and launch uvicorn against the FastAPI app
	.venv/bin/uvicorn app.fast_api_app:app --host 127.0.0.1 --port 8080 --log-level info
