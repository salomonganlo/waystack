.DEFAULT_GOAL := help
.PHONY: help setup migrate dev run check-env seed test lint css up down seed-docker

help: ## List the targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

setup: ## Install, set git hooks, check env, migrate the database, build the CSS (safe to repeat)
	uv sync
	git config core.hooksPath .githooks
	git config pull.rebase false
	git config pull.ff only
	$(MAKE) check-env migrate css

migrate: ## Upgrade the local database to the latest revision
	uv run python scripts/migrate.py

dev: setup seed ## Run setup, seed the demo data, start the dev server
	uv run fastapi dev app/main.py

run: dev ## Alias of dev

check-env: ## Validate the environment like the app does (names only, never values)
	uv run python scripts/check_env.py

seed: ## Reset the local database to the demo data
	uv run python scripts/seed_demo.py --yes

test: ## Run the tests
	uv run pytest

lint: ## Run ruff and pyright
	uv run ruff check
	uv run pyright

css: ## Rebuild the Tailwind stylesheet
	uv run python scripts/build_css.py

up: ## Build and start the app in Docker (http://127.0.0.1:8000)
	docker compose up --build

down: ## Stop the Docker app (the database volume is kept)
	docker compose down

seed-docker: ## Reset the Docker database to the demo data, then restart the app
	docker compose run --rm app python scripts/seed_demo.py --yes --configured-database
	docker compose restart app
