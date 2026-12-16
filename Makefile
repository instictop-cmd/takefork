.PHONY: install test lint format typecheck build-ui build-site bundle sample-exports check clean-ui clean-site

install:
	uv sync --extra dev

test:
	uv run pytest -m "not live"

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff format .

typecheck:
	uv run mypy src/takefork

build-ui:
	cd apps/review && npm ci && npm run build

build-site:
	cd apps/site && npm ci && npm run build

bundle:
	uv run python scripts/bundle_assets.py

sample-exports:
	uv run python scripts/build_sample_exports.py

check: lint typecheck test
