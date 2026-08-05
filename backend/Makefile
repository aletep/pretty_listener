PYTHON ?= python3.11
VENV ?= .venv
BIN := $(VENV)/bin

.PHONY: install stack-up stack-down migrate api worker cleanup outbox test lint format typecheck check

install:
	$(PYTHON) -m venv $(VENV)
	$(BIN)/python -m pip install -e ".[dev]"

stack-up:
	docker compose -f ../infra/compose.yaml up -d --build

stack-down:
	docker compose -f ../infra/compose.yaml down

migrate:
	$(BIN)/alembic -c alembic.ini upgrade head

api:
	$(BIN)/uvicorn pretty_listener_backend.main:app --reload

worker:
	$(BIN)/pretty-listener-worker

cleanup:
	$(BIN)/pretty-listener-cleanup

outbox:
	$(BIN)/pretty-listener-outbox

test:
	$(BIN)/pytest

lint:
	$(BIN)/ruff check .

format:
	$(BIN)/ruff format .

typecheck:
	$(BIN)/mypy pretty_listener_backend

check: lint typecheck test
