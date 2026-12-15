# Aftershock
#
# Stage 1 lands the USGS all_day feed in S3 every 15 minutes (ingest/ + infra/).
# Stage 2 models it in Athena with dbt (dbt/ + infra/lake.tf).
#
#   make venv test                     the unit tests, no AWS
#   make fmt validate                  Terraform, no AWS
#   make plan deploy                   needs AWS credentials and infra/terraform.tfvars
#   make invoke ls logs                one manual run, the landed objects, recent log lines
#   make -s output NAME=bucket         one Terraform output (plain `terraform output` can't see the providers)
#   make dbt-venv dbt-build            install dbt, then build and test the models in Athena
#   make destroy                       removes everything, the landed data included
#
# The repo lives in iCloud Drive, so the heavy generated things stay out of it: Terraform's providers and
# local state data dir and the venv go under ~/.cache/aftershock. The state file itself stays in infra/
# (gitignored), next to the config it describes.

SHELL := /bin/bash

CACHE  := $(HOME)/.cache/aftershock
VENV   := $(CACHE)/venv
DBT_VENV := $(CACHE)/dbt-venv
export TF_DATA_DIR := $(CACHE)/terraform
export PYTHONDONTWRITEBYTECODE := 1

REGION := us-east-1
AWS    := aws --region $(REGION)
TF     := terraform -chdir=infra
# extra arguments for plan / deploy / destroy, e.g. make deploy TF_ARGS=-auto-approve
TF_ARGS ?=
# how far back `make logs` reads
SINCE ?= 1h

# The first Python 3.13+ on PATH; the function runs on Lambda's python3.15, CI tests on 3.15.
PYTHON ?= $(shell for p in python3.15 python3.14 python3.13 python3; do \
            command -v $$p >/dev/null 2>&1 && $$p -c 'import sys; sys.exit(sys.version_info < (3, 13))' 2>/dev/null \
            && { echo $$p; break; }; done)

# Read a Terraform output inside a recipe (the shell expands it when the recipe runs, not when make parses).
out = $$($(TF) output -raw $(1))

.PHONY: help venv test fmt init validate plan deploy invoke output ls logs destroy tfvars-check \
        dbt-venv dbt-parse dbt-fresh dbt-build dbt-refresh dashboard-data dashboard-serve dashboard-publish

help:
	@grep -E '^[a-z-]+:.*?## .*$$' $(MAKEFILE_LIST) \
	  | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

# --- local: no AWS ----------------------------------------------------------------------------------------------

venv: ## create the test venv (~/.cache/aftershock/venv) with pytest
	@test -n "$(PYTHON)" || { echo "no Python 3.13+ on PATH (try: brew install python@3.14)"; exit 2; }
	$(PYTHON) -m venv $(VENV)
	$(VENV)/bin/pip install -q --upgrade pip
	$(VENV)/bin/pip install -q -r ingest/requirements-dev.txt
	@echo "venv: $$($(VENV)/bin/python --version) at $(VENV)"

test: ## unit tests for the Lambda and the dashboard export (no network beyond 127.0.0.1, no AWS)
	@test -x $(VENV)/bin/python || { echo "run make venv first"; exit 2; }
	cd ingest && $(VENV)/bin/python -m pytest -q && $(VENV)/bin/python -m pytest -q ../dashboard

fmt: ## terraform fmt (rewrites files)
	terraform fmt -recursive infra

init:
	$(TF) init -input=false

validate: init ## terraform fmt -check and validate
	terraform fmt -check -recursive -diff infra
	$(TF) validate

# --- AWS --------------------------------------------------------------------------------------------------------

tfvars-check:
	@test -f infra/terraform.tfvars || { echo "infra/terraform.tfvars is missing: copy infra/terraform.tfvars.example and fill it in"; exit 2; }

plan: init tfvars-check ## terraform plan
	$(TF) plan -input=false $(TF_ARGS)

deploy: init tfvars-check ## terraform apply (asks for confirmation unless TF_ARGS=-auto-approve)
	$(TF) apply -input=false $(TF_ARGS)

invoke: ## run the function once now and print the key it wrote (or found already landed)
	@mkdir -p $(CACHE); response=$(CACHE)/invoke.json; \
	fn=$(call out,function_name); \
	meta=$$($(AWS) lambda invoke --function-name "$$fn" --cli-binary-format raw-in-base64-out \
	        --payload '{"trigger":"manual"}' --query FunctionError --output text "$$response") || exit 1; \
	if [ "$$meta" != "None" ]; then echo "function error ($$meta):"; cat "$$response"; echo; exit 1; fi; \
	python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); print(r["key"], r["event_count"], "events", r["bytes"], "bytes", "" if r.get("new", True) else "(already landed, left as it was)")' "$$response"

# TF_DATA_DIR is set above, so a bare `terraform -chdir=infra output` from a shell finds no providers and fails.
output: ## print one Terraform output: make -s output NAME=bucket (or function_name, ingest_role_arn, ...)
	@test -n "$(NAME)" || { echo "usage: make -s output NAME=bucket"; exit 2; }
	@$(TF) output -raw $(NAME) && echo

ls: ## list the landed objects (newest last)
	@$(AWS) s3 ls "s3://$(call out,bucket)/raw/usgs/all_day/" --recursive

logs: ## the function's log lines since SINCE (default 1h)
	@$(AWS) logs tail "$(call out,log_group)" --since $(SINCE) --format short

# --- Stage 2: dbt on Athena --------------------------------------------------------------------------------------

# target/ and logs/ are generated on every run, so they stay out of iCloud too.
DBT = cd dbt && DBT_PROFILES_DIR=. DBT_TARGET_PATH=$(CACHE)/dbt-target DBT_LOG_PATH=$(CACHE)/dbt-logs \
      DBT_SEND_ANONYMOUS_USAGE_STATS=false $(DBT_VENV)/bin/dbt
# extra arguments, e.g. make dbt-build DBT_ARGS="--select quakes"
DBT_ARGS ?=

dbt-venv: ## create the dbt venv (~/.cache/aftershock/dbt-venv)
	$(PYTHON) -m venv $(DBT_VENV)
	$(DBT_VENV)/bin/pip install -q --upgrade pip
	$(DBT_VENV)/bin/pip install -q -r dbt/requirements.txt -c dbt/constraints.txt

dbt-parse: ## check the dbt project without AWS
	@AFTERSHOCK_LAKE_BUCKET=unused; export AFTERSHOCK_LAKE_BUCKET; $(DBT) parse

dbt-fresh: ## fail if no snapshot has landed for two hours
	@AFTERSHOCK_LAKE_BUCKET="$(call out,lake_bucket)"; export AFTERSHOCK_LAKE_BUCKET; $(DBT) source freshness $(DBT_ARGS)

dbt-build: ## build the models and run every test, loading only new snapshots
	@AFTERSHOCK_LAKE_BUCKET="$(call out,lake_bucket)"; export AFTERSHOCK_LAKE_BUCKET; $(DBT) build $(DBT_ARGS)

dbt-refresh: ## rebuild everything from the raw files
	@AFTERSHOCK_LAKE_BUCKET="$(call out,lake_bucket)"; export AFTERSHOCK_LAKE_BUCKET; $(DBT) build --full-refresh $(DBT_ARGS)

destroy: init tfvars-check ## terraform destroy: both buckets go too, with everything landed and modelled
	$(TF) destroy -input=false $(TF_ARGS)

# --- Stage 4: the dashboard -----------------------------------------------------------------------------------
PORTFOLIO ?= ../../jdoan5.github.io

dashboard-data: ## query the tables and write dashboard/data/snapshot.json, the page's fallback copy
	$(DBT_VENV)/bin/python dashboard/export_snapshot.py dashboard/data/snapshot.json

dashboard-serve: ## serve the page at http://127.0.0.1:5290/ until Ctrl-C
	cd dashboard && python3 -m http.server 5290 --bind 127.0.0.1

dashboard-publish: ## copy the page into the portfolio's aftershock/ folder (no commit, no push)
	@test -f $(PORTFOLIO)/CNAME || { echo "no portfolio repository at $(PORTFOLIO)"; exit 2; }
	mkdir -p $(PORTFOLIO)/aftershock
	cp -R dashboard/index.html dashboard/assets dashboard/data $(PORTFOLIO)/aftershock/
