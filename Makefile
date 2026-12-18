# ranlab developer tasks. Run `make help` for the list.
#
# Python (controller/) lives in a virtualenv at $(VENV); `make venv` creates it.
# C++ (netd/) builds out of source into build/ with the CMake presets in
# netd/CMakePresets.json (dev = Debug + AddressSanitizer + UBSan).
# C (init/) is one file, built with a plain compiler call.

VENV ?= .venv
PY   := $(VENV)/bin/python
BIN  := $(VENV)/bin

PRESET  ?= dev
CXX_SRC := $(shell find netd sdk/cpp -name '*.cpp' -o -name '*.hpp' -o -name '*.h' 2>/dev/null)
PY_SRC  := controller scripts init/tests sdk/python examples

INIT_CFLAGS := -std=c11 -O2 -Wall -Wextra -Wpedantic -Wshadow -Wconversion -Werror

.PHONY: ran-images ran-smoke
.PHONY: all venv lint fmt test schema-check netd netd-test fabric-test init init-static init-test \
	sdk-cpp sdk-cpp-test sdk-cpp-tsan web web-test web-gate \
	e2e openapi serve preflight fabric-demo clean help images images-test compose-gate

all: lint schema-check netd-test test sdk-cpp-test init-test web-test images-test compose-gate ## Everything CI runs (netd first: test uses it)

$(PY):
	python3 -m venv $(VENV)
	$(BIN)/pip install -q --upgrade pip

venv: $(PY) ## Create the virtualenv and install the controller in editable mode
	$(BIN)/pip install -q -e "controller[dev,api]" -e sdk/python

lint: ## Check style: ruff for Python, clang-format for C++
	$(BIN)/ruff check $(PY_SRC)
	$(BIN)/ruff format --check $(PY_SRC)
	$(BIN)/clang-format --dry-run --Werror $(CXX_SRC)

fmt: ## Auto-format Python and C++, apply safe lint fixes
	$(BIN)/ruff format $(PY_SRC)
	$(BIN)/ruff check --fix $(PY_SRC)
	$(BIN)/clang-format -i $(CXX_SRC)

test: ## Run Python unit tests (controller and the Python SDK)
	$(BIN)/pytest -q controller
	$(BIN)/pytest -q sdk/python

# The C++ SDK reuses netd's downloaded nlohmann/json and GoogleTest when present
# (same pinned versions), so it doesn't download them again.
SDK_CPP := build/sdk-cpp
NETD_DEPS := build/netd-dev/_deps
SDK_DEPS = $(if $(wildcard $(NETD_DEPS)/nlohmann_json-src),\
	-DFETCHCONTENT_SOURCE_DIR_NLOHMANN_JSON=$(CURDIR)/$(NETD_DEPS)/nlohmann_json-src \
	-DFETCHCONTENT_SOURCE_DIR_GOOGLETEST=$(CURDIR)/$(NETD_DEPS)/googletest-src)

web/node_modules: web/package.json web/package-lock.json
	cd web && npm ci
	@touch $@

web: web/node_modules ## Build the UI into web/dist
	cd web && npm run build

web-test: web/node_modules ## UI: types, generated client is current, unit tests, live gate
	cd web && npm run -s typecheck && npm run -s check:api && npx vitest run
	$(MAKE) web-gate

web-gate: web/node_modules ## The labs page against a real ranlab-api (starts one)
	cd web && ./scripts/live-gate.sh

sdk-cpp: ## Build the C++ SDK (ASan + UBSan), its tests, driver and examples
	cmake -S sdk/cpp -B $(SDK_CPP) -G Ninja -DCMAKE_BUILD_TYPE=Debug -DRANLAB_SDK_SANITIZE=ON $(SDK_DEPS)
	cmake --build $(SDK_CPP)

sdk-cpp-test: sdk-cpp ## C++ SDK unit tests, then the shared conformance suite (both SDKs)
	cd $(SDK_CPP) && ctest --output-on-failure
	$(BIN)/pytest -q -p no:cacheprovider sdk/conformance

sdk-cpp-tsan: ## The C++ SDK tests and conformance under ThreadSanitizer (clang)
	CXX=clang++ cmake -S sdk/cpp -B build/sdk-cpp-tsan -G Ninja -DCMAKE_BUILD_TYPE=Debug \
		-DRANLAB_SDK_TSAN=ON $(SDK_DEPS)
	cmake --build build/sdk-cpp-tsan
	cd build/sdk-cpp-tsan && TSAN_OPTIONS=halt_on_error=1 ctest --output-on-failure
	RANLAB_SDK_CPP_DIR=$(CURDIR)/build/sdk-cpp-tsan \
		RANLAB_SDK_CPP_DRIVER=$(CURDIR)/build/sdk-cpp-tsan/conformance_driver \
		TSAN_OPTIONS="halt_on_error=1 exitcode=66" $(BIN)/pytest -q -p no:cacheprovider sdk/conformance

netd: ## Configure and build ranlab-netd (PRESET=dev or release)
	cd netd && cmake --preset $(PRESET) && cmake --build --preset $(PRESET)

netd-test: netd ## Build and run the C++ unit tests
	cd netd && ctest --preset $(PRESET)

init: ## Build ranlab-init (static if this C library allows, else dynamic)
	@mkdir -p build/init
	@if $(CC) $(INIT_CFLAGS) -static -o build/init/ranlab-init init/ranlab-init.c 2>/dev/null; then \
		echo "built build/init/ranlab-init (static)"; \
	else \
		$(CC) $(INIT_CFLAGS) -o build/init/ranlab-init init/ranlab-init.c && \
		echo "built build/init/ranlab-init (dynamic: no static libc here; containers need make init-static)"; \
	fi

init-static: ## Build a static, musl-linked ranlab-init in Docker
	docker build -q -f init/Dockerfile --output build/init-static init
	@echo "built build/init-static/ranlab-init"

init-test: init ## Test ranlab-init in user, network and PID namespaces
	$(BIN)/pytest -q init/tests

fabric-test: netd ## Real netd + reconciler scenario in a user namespace
	$(BIN)/pytest -q controller/tests/test_netd_integration.py

e2e: ## End-to-end test with real containers (starts ranlab-netd with sudo)
	$(MAKE) netd PRESET=release
	$(MAKE) init-static
	./tests/e2e/two-node-vlan.sh

openapi: ## Regenerate api/openapi.yaml and the UI's typed client (CI checks both)
	$(PY) scripts/export-openapi.py
	@if [ -d web/node_modules ]; then cd web && npm run -s gen:api; \
	else echo "web/node_modules missing: run make web/node_modules, then make openapi"; fi

images: ## Build the ranlab-api and ranlab-netd images (tag :dev)
	docker build -f docker/netd.Dockerfile -t ranlab-netd:dev .
	docker build -f docker/api.Dockerfile -t ranlab-api:dev .

images-test: ## netd image: unit tests on musl, uid, file capabilities, refuses to run without cap_add
	scripts/images-test.sh

compose-gate: ## docker compose up (dry fabric): UI served, a lab deploys, captures, decodes
	scripts/compose-gate.sh

ran-images: ## Build the 5G base images (OCUDU, Open5GS, srsUE) from source: ~20 min once
	scripts/ran-images.sh

ran-smoke: ## 5G attach without root: core, gNB and UE on Docker networks; UE pings via GTP-U
	scripts/ran-smoke.sh

serve: ## Run ranlab-api on 127.0.0.1:8080
	$(BIN)/ranlab serve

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
