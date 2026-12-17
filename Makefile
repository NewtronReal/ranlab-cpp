# ranlab developer tasks. Run `make help` for the list.
#
# Python (controller/) lives in a virtualenv at $(VENV); `make venv` creates it.
# C++ (netd/) builds out of source into build/ with the CMake presets in
# netd/CMakePresets.json (dev = Debug + AddressSanitizer + UBSan).

VENV ?= .venv
PY   := $(VENV)/bin/python
BIN  := $(VENV)/bin

PRESET  ?= dev
CXX_SRC := $(shell find netd -name '*.cpp' -o -name '*.hpp' 2>/dev/null)

.PHONY: all venv lint fmt test schema-check netd netd-test preflight fabric-demo clean help

all: lint schema-check test netd-test ## Everything CI runs

$(PY):
	python3 -m venv $(VENV)
	$(BIN)/pip install -q --upgrade pip

venv: $(PY) ## Create the virtualenv and install the controller in editable mode
	$(BIN)/pip install -q -e "controller[dev,api]"

lint: ## Check style: ruff for Python, clang-format for C++
	$(BIN)/ruff check controller scripts
	$(BIN)/ruff format --check controller scripts
	$(BIN)/clang-format --dry-run --Werror $(CXX_SRC)

fmt: ## Auto-format Python and C++, apply safe lint fixes
	$(BIN)/ruff format controller scripts
	$(BIN)/ruff check --fix controller scripts
	$(BIN)/clang-format -i $(CXX_SRC)

test: ## Run Python unit tests
	$(BIN)/pytest -q controller

netd: ## Configure and build ranlab-netd (PRESET=dev or release)
	cd netd && cmake --preset $(PRESET) && cmake --build --preset $(PRESET)

netd-test: netd ## Build and run the C++ unit tests
	cd netd && ctest --preset $(PRESET)

schema-check: ## Validate schemas, examples and schema test fixtures
	$(PY) -I scripts/validate-schemas.py

preflight: ## Check this host can run ranlab
	./scripts/preflight.sh

fabric-demo: ## Build a VLAN lab by hand in a throwaway namespace (no root)
	./scripts/fabric-by-hand.sh

clean: ## Remove build and test output
	rm -rf build/ dist/ .pytest_cache .ruff_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +

help: ## List targets
	@grep -E '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-13s %s\n", $$1, $$2}'
