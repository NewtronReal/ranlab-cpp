# ranlab developer tasks. Run `make help` for the list.
#
# Python (controller/) lives in a virtualenv at $(VENV); `make venv` creates it.
# C++ (netd/) targets arrive with the netd skeleton.

VENV ?= .venv
PY   := $(VENV)/bin/python
BIN  := $(VENV)/bin

.PHONY: all venv lint fmt test schema-check preflight clean help

all: lint schema-check test ## Everything CI runs

$(PY):
	python3 -m venv $(VENV)
	$(BIN)/pip install -q --upgrade pip

venv: $(PY) ## Create the virtualenv and install the controller in editable mode
	$(BIN)/pip install -q -e "controller[dev,api]"

lint: ## Check Python style and common bugs (ruff)
	$(BIN)/ruff check controller scripts
	$(BIN)/ruff format --check controller scripts

fmt: ## Auto-format Python and apply safe lint fixes
	$(BIN)/ruff format controller scripts
	$(BIN)/ruff check --fix controller scripts

test: ## Run unit tests
	$(BIN)/pytest -q controller

schema-check: ## Validate schemas, examples and schema test fixtures
	$(PY) -I scripts/validate-schemas.py

preflight: ## Check this host can run ranlab
	./scripts/preflight.sh

clean: ## Remove build and test output
	rm -rf build/ dist/ .pytest_cache .ruff_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +

help: ## List targets
	@grep -E '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-13s %s\n", $$1, $$2}'
