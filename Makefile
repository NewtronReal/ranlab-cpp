# ranlab developer tasks. Run `make help` for the list.

VERSION ?= $(shell git describe --tags --always --dirty 2>/dev/null || echo dev)
COMMIT  ?= $(shell git rev-parse --short HEAD 2>/dev/null || echo none)
PKG     := github.com/NewtronReal/ranlab
LDFLAGS := -s -w -X $(PKG)/internal/version.Version=$(VERSION) -X $(PKG)/internal/version.Commit=$(COMMIT)

# CGO off gives fully static binaries: they run in any container, even FROM scratch.
export CGO_ENABLED := 0

BINARIES := ranlab

.PHONY: all build test fmt fmt-check vet schema-check clean help

all: fmt-check vet schema-check test build ## Everything CI runs

build: ## Build all binaries into bin/
	@mkdir -p bin
	@for b in $(BINARIES); do \
		echo "go build $$b"; \
		go build -trimpath -ldflags '$(LDFLAGS)' -o bin/$$b ./cmd/$$b || exit 1; \
	done

test: ## Run unit tests
	go test ./...

fmt: ## Rewrite Go files with gofmt
	gofmt -w .

fmt-check: ## Fail if any Go file is not gofmt-clean
	@out=$$(gofmt -l .); if [ -n "$$out" ]; then echo "not gofmt-clean:"; echo "$$out"; exit 1; fi

vet: ## Static checks
	go vet ./...

schema-check: ## Validate schemas, examples and schema test fixtures
	python3 -I scripts/validate-schemas.py

clean: ## Remove build output
	rm -rf bin/

help: ## List targets
	@grep -E '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'
