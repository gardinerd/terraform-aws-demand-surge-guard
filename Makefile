# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
#
# Wraps the verification commands documented in README.md so that CI and a
# developer run exactly the same checks. Everything here is free: no AWS
# credentials, no AWS account, no external API quota.

TERRAFORM ?= terraform
PYTHON    ?= python3
MMDC      ?= npx -y @mermaid-js/mermaid-cli
POLLER    := src/poller
DIAGRAMS  := diagrams
TARGETS   := . ./modules/surge-policy ./examples/insurtech-cat-claims ./examples/fintech-payment-surge
BUILD_DIR := .build

.DEFAULT_GOAL := help
.PHONY: help fmt fmt-check init validate test worker-deps worker-lint worker-test worker-demo verify diagrams package clean

help: ## Show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[1m%-14s\033[0m %s\n", $$1, $$2}'

fmt: ## Rewrite every Terraform and Python file into canonical form
	$(TERRAFORM) fmt -recursive
	cd $(POLLER) && $(PYTHON) -m ruff format .

fmt-check: ## TC-01: fail if anything is not canonically formatted
	$(TERRAFORM) fmt -check -recursive -diff
	cd $(POLLER) && $(PYTHON) -m ruff format --check .

init: ## Initialise the root module, sub-module and both examples, with no backend
	@set -e; for target in $(TARGETS); do \
		echo "==> terraform init $$target"; \
		$(TERRAFORM) -chdir=$$target init -backend=false -input=false; \
	done

validate: init ## TC-01: validate the root module, sub-module and both examples
	@set -e; for target in $(TARGETS); do \
		echo "==> terraform validate $$target"; \
		$(TERRAFORM) -chdir=$$target validate; \
	done

test: ## TC-02 to TC-05: native Terraform tests against a mocked AWS provider
	$(TERRAFORM) test

worker-deps: ## Install the worker development dependencies
	cd $(POLLER) && $(PYTHON) -m pip install --disable-pip-version-check -r requirements-dev.txt

worker-lint: ## Lint the worker
	cd $(POLLER) && $(PYTHON) -m ruff check .

worker-test: ## TC-06 to TC-08: worker unit and fixture tests
	cd $(POLLER) && $(PYTHON) -m pytest

worker-demo: ## Show the decisions every bundled fixture produces, with no AWS calls
	@set -e; for bundle in $(POLLER)/fixtures/*.json; do \
		echo "==> $$bundle"; \
		(cd $(POLLER) && $(PYTHON) -m surge_guard.cli --fixture "$${bundle#$(POLLER)/}" --now 2026-12-10T15:00:00Z); \
		echo; \
	done

verify: fmt-check validate test worker-lint worker-test ## Run every zero-cost verification layer
	@echo "All verification layers passed. Layer 4 (TC-09) is a manual sandbox check."

diagrams: ## Re-render every Mermaid source in diagrams/ to a PNG
	@for source in $(DIAGRAMS)/*.mmd; do \
		echo "==> $$source"; \
		$(MMDC) -i "$$source" -o "$${source%.mmd}.png" -c $(DIAGRAMS)/mermaid.config.json -b white -s 2; \
	done

# The archive is byte-identical for a given commit: the timestamps it carries
# are the commit's own, not the checkout's, so a build here and a build in CI
# are the same bytes and a published checksum is one an operator can reproduce.
SOURCE_DATE_EPOCH ?= $(shell git log -1 --pretty=%ct 2>/dev/null || echo 0)
package: ## Build a reproducible worker deployment zip at .build/dsg-worker.zip
	@mkdir -p $(BUILD_DIR)
	@find $(POLLER) -name '__pycache__' -type d -prune -exec rm -rf {} +
	cd $(POLLER) && find surge_guard fixtures -exec touch -h -d "@$(SOURCE_DATE_EPOCH)" {} + \
		&& zip -q -r -X ../../$(BUILD_DIR)/dsg-worker.zip surge_guard fixtures \
		-x '*__pycache__*' -x '*.pyc'
	@echo "Built $(BUILD_DIR)/dsg-worker.zip"
	@echo "Pass it to the module with -var lambda_package_path=$(BUILD_DIR)/dsg-worker.zip"

clean: ## Remove build output, Terraform working directories and caches
	rm -rf $(BUILD_DIR)
	find . -name '.terraform' -type d -prune -exec rm -rf {} +
	find . -name '.terraform.lock.hcl' -type f -delete
	find . -name '__pycache__' -type d -prune -exec rm -rf {} +
	find . -name '.pytest_cache' -type d -prune -exec rm -rf {} +
	find . -name '.ruff_cache' -type d -prune -exec rm -rf {} +

