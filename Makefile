PYTHON_VERSION ?= python3
VENV ?= .venv
UV ?= uv
GO ?= go
DOCKER ?= docker
DEBIAN_MIRROR ?=
DEBIAN_SECURITY_MIRROR ?=

HOST ?= 127.0.0.1
PORT ?= 8000
WORKSPACE ?= ./workspace

IOA_PACKAGE ?= github.com/chainreactors/ioa/cmd/ioa
IOA_VERSION ?= main
IOA_REPO ?= chainreactors/ioa
IOA_RELEASE ?= latest
MTP_SPEC ?= meta-tooling-protocol[mcp] @ git+https://github.com/oritera/meta-tooling-protocol.git

ifeq ($(IOA_PACKAGE),github.com/chainreactors/ioa)
IOA_RESOLVED_PACKAGE := github.com/chainreactors/ioa/cmd/ioa
else
IOA_RESOLVED_PACKAGE := $(IOA_PACKAGE)
endif

ifeq ($(IOA_VERSION),master)
IOA_RESOLVED_VERSION := main
else
IOA_RESOLVED_VERSION := $(IOA_VERSION)
endif

BIN_DIR := $(VENV)/bin
PYTHON := $(BIN_DIR)/python
AIDE := $(BIN_DIR)/aide
MTP := $(BIN_DIR)/mtp
IOA := $(BIN_DIR)/ioa
IOA_SPEC := $(IOA_RESOLVED_PACKAGE)@$(IOA_RESOLVED_VERSION)
VERSION := $(shell python -c "import tomllib; print(tomllib.load(open('pyproject.toml','rb'))['project']['version'])")
IMAGE ?= ghcr.io/oritera/aide
IMAGE_TAG ?= $(VERSION)
PLATFORMS ?= linux/amd64,linux/arm64
DOCKER_ENV_FILE ?= .env
DOCKER_ENV_ARGS := $(shell if [ -f "$(DOCKER_ENV_FILE)" ]; then printf '%s' "--env-file $(DOCKER_ENV_FILE)"; fi)

.PHONY: help check-tools venv install install-experimental install-ioa install-all verify package gateway worker docker-build docker-run docker-push docker-publish

help:
	@printf '%s\n' "Aide install targets for Linux, macOS, and WSL"
	@printf '%s\n' ""
	@printf '%s\n' "  make install              Install aide and MTP from GitHub into $(VENV)"
	@printf '%s\n' "  make install-ioa          Install aide, MTP, and IOA CLI into $(BIN_DIR)"
	@printf '%s\n' "  make install-experimental Install optional intent-lang package"
	@printf '%s\n' "  make install-all          Install aide, MTP, IOA, and optional intent-lang"
	@printf '%s\n' "  make verify               Run aide/mtp/ioa help checks when present"
	@printf '%s\n' "  make package              Build clean source zip from pyproject package rules"
	@printf '%s\n' "  make gateway              Start aide gateway"
	@printf '%s\n' "  make docker-build         Build ghcr.io/oritera/aide image locally"
	@printf '%s\n' "  make docker-run           Run the local image as gateway"
	@printf '%s\n' "  make docker-publish       Build and push multi-platform image to GHCR"
	@printf '%s\n' ""
	@printf '%s\n' "Overrides:"
	@printf '%s\n' "  VENV=.venv PYTHON_VERSION=python3 IOA_VERSION=main IOA_RELEASE=latest WORKSPACE=./workspace PORT=8000 IMAGE_TAG=$(VERSION)"

check-tools:
	@command -v "$(UV)" >/dev/null 2>&1 || { echo "uv is required but was not found in PATH."; exit 1; }

venv: check-tools
	$(UV) venv "$(VENV)" --python "$(PYTHON_VERSION)" --seed

install: venv
	$(UV) pip install --python "$(PYTHON)" "$(MTP_SPEC)"
	$(UV) pip install --python "$(PYTHON)" -e "."
	@printf '%s\n' ""
	@printf '%s\n' "Install complete."
	@printf '%s\n' "Run: source $(BIN_DIR)/activate"
	@printf '%s\n' "Run: $(AIDE) --help"
	@printf '%s\n' "Run: $(MTP) --help"

install-experimental: install
	$(UV) pip install --python "$(PYTHON)" -e "./src/intent_lang"
	@printf '%s\n' "Experimental intent-lang DSL installed."

install-ioa: install
	@command -v "$(GO)" >/dev/null 2>&1 || { echo "Go is required to install IOA but was not found in PATH."; exit 1; }
	@if [ "$(IOA_PACKAGE)" = "github.com/chainreactors/ioa" ]; then \
		echo "IOA CLI lives under cmd/ioa; using package $(IOA_RESOLVED_PACKAGE)"; \
	fi
	@if [ "$(IOA_VERSION)" = "master" ]; then \
		echo "IOA upstream does not publish a master revision; using version $(IOA_RESOLVED_VERSION)"; \
	fi
	@mkdir -p "$(BIN_DIR)"
	GOBIN="$(abspath $(BIN_DIR))" $(GO) install "$(IOA_SPEC)"
	@test -x "$(IOA)" || { echo "IOA CLI was not installed at $(IOA)."; exit 1; }
	@printf '%s\n' "Run: $(IOA) --help"

install-all: install-experimental install-ioa

verify:
	@test -x "$(AIDE)" || { echo "$(AIDE) is missing. Run make install first."; exit 1; }
	@test -x "$(MTP)" || { echo "$(MTP) is missing. Run make install first."; exit 1; }
	"$(AIDE)" --help >/dev/null
	"$(MTP)" --help >/dev/null
	@if [ -x "$(IOA)" ]; then "$(IOA)" --help >/dev/null; else echo "$(IOA) is not installed; skip IOA help check."; fi
	@printf '%s\n' "CLI verification passed."

package:
	$(UV) run --no-project python scripts/package_clean.py

gateway:
	"$(AIDE)" gateway --workspace "$(WORKSPACE)" --host "$(HOST)" --port "$(PORT)"

worker:
	"$(AIDE)" worker --workspace "$(WORKSPACE)" --host "$(HOST)" --port "$(PORT)"

docker-build:
	$(DOCKER) build \
		--build-arg "DEBIAN_MIRROR=$(DEBIAN_MIRROR)" \
		--build-arg "DEBIAN_SECURITY_MIRROR=$(DEBIAN_SECURITY_MIRROR)" \
		--build-arg "IOA_REPO=$(IOA_REPO)" \
		--build-arg "IOA_RELEASE=$(IOA_RELEASE)" \
		-t "$(IMAGE):$(IMAGE_TAG)" \
		-t "$(IMAGE):latest" \
		.

docker-run:
	$(DOCKER) run --rm -it \
		-p "$(PORT):8000" \
		-v "$(abspath $(WORKSPACE)):/workspace" \
		-v aide-data:/data \
		$(DOCKER_ENV_ARGS) \
		"$(IMAGE):$(IMAGE_TAG)"

docker-push:
	$(DOCKER) push "$(IMAGE):$(IMAGE_TAG)"
	$(DOCKER) push "$(IMAGE):latest"

docker-publish:
	$(DOCKER) buildx build \
		--platform "$(PLATFORMS)" \
		--build-arg "DEBIAN_MIRROR=$(DEBIAN_MIRROR)" \
		--build-arg "DEBIAN_SECURITY_MIRROR=$(DEBIAN_SECURITY_MIRROR)" \
		--build-arg "IOA_REPO=$(IOA_REPO)" \
		--build-arg "IOA_RELEASE=$(IOA_RELEASE)" \
		-t "$(IMAGE):$(IMAGE_TAG)" \
		-t "$(IMAGE):latest" \
		--push \
		.
