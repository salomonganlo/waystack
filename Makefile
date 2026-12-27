.DEFAULT_GOAL := help
.PHONY: help prepare setup start-database migrate dev run check-env seed test test-postgres lint css db db-down up down website openapi test-website seed-docker seed-docker-test

# Without DATABASE_URL, `dev`, `setup`, `migrate` and `seed` use the developer's waystack_dev on the
# local Postgres. `dev` and `seed` reset only the developer's own database, so agents run the
# commands themselves, with their own DATABASE_URL (CLAUDE.md, Commands).

# The agents' and tests' role of compose.postgres.yaml, with its password for this machine only.
TEST_POSTGRES := postgresql+psycopg://waystack_agent:local-agent@127.0.0.1:54329/waystack_test

help: ## List the targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-17s %s\n", $$1, $$2}'

prepare: ## Install, set git hooks, check env, build the CSS (no database; safe to repeat)
	uv sync
	git config core.hooksPath .githooks
	git config pull.rebase false
	git config pull.ff only
	$(MAKE) check-env css

setup: prepare start-database migrate ## prepare, then start and migrate the local database (safe to repeat)

start-database: ## Start the local Postgres, unless DATABASE_URL names another database
	uv run python scripts/start_database.py

migrate: ## Upgrade the database of DATABASE_URL (default: waystack_dev on the local Postgres) to the latest revision
	uv run python scripts/migrate.py

# npm writes this file at each install, so a changed lockfile makes it old.
WEBSITE_PACKAGES := frontend/node_modules/.package-lock.json

$(WEBSITE_PACKAGES): frontend/package-lock.json
	npm --prefix frontend ci --ignore-scripts
	@touch $@

dev: prepare start-database $(WEBSITE_PACKAGES) ## prepare, start the database, reset it to the demo data (an existing waystack-dev.db is kept), start the app and the new website's dev server (needs Node 24)
	uv run python scripts/seed_demo.py --yes --keep-sqlite-file
	npm --prefix frontend run generate
	@echo "The new website, reloading as you edit it: http://127.0.0.1:5173/app/"
	@trap 'kill $$website' EXIT; trap 'exit 130' INT TERM; \
	(cd frontend && exec node_modules/.bin/vite --logLevel warn) & website=$$!; \
	uv run fastapi dev app/main.py

run: dev ## Alias of dev

check-env: ## Validate the environment like the app does (names only, never values)
	uv run python scripts/check_env.py

seed: ## Reset your dev database (waystack_dev, or the file waystack-dev.db) to the demo data
	uv run python scripts/seed_demo.py --yes

test: ## Run the tests
	uv run pytest

test-postgres: ## Run the tests on the Postgres of `make db`, in 4 processes (one waystack_test_* database per test)
	TEST_DATABASE_URL=$(TEST_POSTGRES) uv run pytest -n 4

website: $(WEBSITE_PACKAGES) ## Build the new website: the app then serves it at /app (needs Node 24)
	npm --prefix frontend run build

openapi: ## Write the API description the website is made from, after a change to app/api/v1/
	uv run python scripts/export_openapi.py

test-website: $(WEBSITE_PACKAGES) ## Check, test and build the new website, then test it in Chrome (needs Node 24)
	npm --prefix frontend run check
	npm --prefix frontend run test
	npm --prefix frontend run build
	npm --prefix frontend run e2e

lint: ## Run ruff and pyright
	uv run ruff check
	uv run pyright

css: ## Rebuild the Tailwind stylesheet
	uv run python scripts/build_css.py

db: ## Start the local Postgres (127.0.0.1:54329) and wait until it is ready
	docker compose -f compose.postgres.yaml up --detach --wait

db-down: ## Stop the local Postgres (its volume is kept)
	docker compose -f compose.postgres.yaml down

up: ## Build and start the dev app in Docker (http://127.0.0.1:8000)
	docker compose up --build

down: ## Stop the Docker apps (the database volumes are kept)
	docker compose --profile test down

seed-docker: ## Reset the Docker database to the demo data, then restart the app
	docker compose run --rm app python scripts/seed_demo.py --yes --configured-database
	docker compose restart app

seed-docker-test: ## Reset the Docker test database (volume waystack-test) to the demo data, then restart app-test
	docker compose --profile test run --rm app-test python scripts/seed_demo.py --yes --configured-database
	docker compose --profile test restart app-test
