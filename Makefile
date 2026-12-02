.PHONY: status init configure check-inputs enable-connectors plan-foundation apply-foundation plan-governance apply-governance dwd-checklist workspace-actions-checklist jira-checklist confluence-checklist slack-checklist people-checklist hubspot-checklist geap-checklist plan-connectors apply-connectors licenses-dryrun licenses licenses-list verify check-marketing package-marketing deploy-marketing test help

WAIT ?= 15m
CUSTOMER ?=

ifneq ($(strip $(CUSTOMER)),)
CUSTOMER := $(strip $(CUSTOMER))
export _PRISM_CUSTOMER_CHECK := $(CUSTOMER)
ifneq ($(shell python3 -c 'import os, re, sys; sys.exit(0 if re.fullmatch(r"[a-z0-9][a-z0-9_-]*", os.environ.get("_PRISM_CUSTOMER_CHECK", "")) else 1)' && echo ok),ok)
$(error Invalid CUSTOMER '$(CUSTOMER)': must match ^[a-z0-9][a-z0-9_-]*$$)
endif
unexport _PRISM_CUSTOMER_CHECK
DEPLOY_DIR := deployments/$(CUSTOMER)
PLANS_DIR := $(DEPLOY_DIR)/.plans
CUSTOMER_FLAG := --customer $(CUSTOMER)
CREDS_WORKDIR_FLAG := --workdir $(DEPLOY_DIR)
TF_STATE_ARG = $$(if [ ! -f backend.tf ]; then printf '%s' '-state=$(DEPLOY_DIR)/terraform.tfstate'; fi)
TF_CUSTOMER_PLAN_ARGS = -var-file="$$(python3 -c 'import sys; from scripts._prism_config import resolve_config_path; print(resolve_config_path("$(DEPLOY_DIR)"))')" -var="license_allocations_path=$(DEPLOY_DIR)/config/license_allocations.json" $(TF_STATE_ARG)
else
DEPLOY_DIR := .
PLANS_DIR := .plans
CUSTOMER_FLAG :=
CREDS_WORKDIR_FLAG :=
TF_STATE_ARG :=
TF_CUSTOMER_PLAN_ARGS :=
endif

help:
	@echo ""
	@echo "  ═══╗  ╱╲"
	@echo "  ═══╬─╱  ╲──✦   P R I S M   │ Gemini Enterprise Provisioning Engine"
	@echo "  ═══╝╱____╲     v1.0        │ Workspace · Jira · Confluence · Slack · HubSpot · Identity · Licensing"
	@echo ""
	@echo "Available targets (pass CUSTOMER=<id> to isolate under deployments/<id>/):"
	@echo "  status                      - Check deployment status & live phase"
	@echo "  init                        - Scaffold terraform.tfvars.json from defaults without applying"
	@echo "  configure                   - Run interactive connector onboarding & configuration wizard"
	@echo "  check-inputs                - Audit Terraform inputs, missing variables, and Help Center links"
	@echo "  enable-connectors           - Validate prerequisites and enable planned connectors for Stage 3"
	@echo "  plan-foundation             - Generate Stage 1 Foundation plan with plan guard"
	@echo "  apply-foundation            - Apply Stage 1 Foundation plan (0 deletes/replaces)"
	@echo "  dwd-checklist               - Print Google Workspace Domain-Wide Delegation authorization checklist"
	@echo "  workspace-actions-checklist - Print Google Workspace Actions (3LO OAuth + BAP) checklist"
	@echo "  jira-checklist              - Print Atlassian Jira connector onboarding checklist"
	@echo "  confluence-checklist        - Print Atlassian Confluence connector onboarding checklist"
	@echo "  slack-checklist             - Print Slack Enterprise connector onboarding checklist"
	@echo "  people-checklist            - Print Google People Directory connector onboarding checklist"
	@echo "  hubspot-checklist           - Print HubSpot CRM connector onboarding checklist"
	@echo "  geap-checklist              - Print GEAP Agent Governance Foundation readiness & Day-2 handoff manifest"
	@echo "  plan-governance             - Generate guarded GEAP Governance Foundation plan (existing deployments)"
	@echo "  apply-governance            - Apply guarded GEAP Governance Foundation plan (0 deletes/replaces)"
	@echo "  plan-connectors             - Generate Stage 3 Connectors & Engines plan with plan guard"
	@echo "  apply-connectors            - Apply Stage 3 Connectors & Engines plan"
	@echo "  licenses-dryrun             - Dry-run license distribution preflight assertions"
	@echo "  licenses                    - Distribute subscription seats to customer environment projects"
	@echo "  licenses-list               - List active license allocations and seat quotas"
	@echo "  verify                      - Run post-deployment verification (WAIT=$(WAIT))"
	@echo "  check-marketing             - Validate low-code marketing agents & skills catalog (<= 3 items)"
	@echo "  package-marketing           - Build upload-ready Gemini Enterprise marketing skill .zip pack"
	@echo "  deploy-marketing            - Deploy marketing skill & 2 low-code agents via v1alpha API (ARGS='--project <id>')"
	@echo "  test                        - Run test harness and Terraform validation"

status:
	python3 scripts/status.py$(if $(CUSTOMER_FLAG), $(CUSTOMER_FLAG)) $(ARGS)

init:
	python3 scripts/configure.py --init$(if $(CUSTOMER_FLAG), $(CUSTOMER_FLAG)) $(ARGS)

configure:
	python3 scripts/configure.py$(if $(CUSTOMER_FLAG), $(CUSTOMER_FLAG)) $(ARGS)

check-inputs:
	python3 scripts/configure.py --check$(if $(CUSTOMER_FLAG), $(CUSTOMER_FLAG)) $(ARGS)

enable-connectors:
	python3 scripts/configure.py --enable-connectors$(if $(CUSTOMER_FLAG), $(CUSTOMER_FLAG)) $(ARGS)

plan-foundation:
	@mkdir -m 0700 -p $(PLANS_DIR) && chmod 0700 $(PLANS_DIR)
	(umask 077 && python3 scripts/credentials.py$(if $(CREDS_WORKDIR_FLAG), $(CREDS_WORKDIR_FLAG)) --with-token --exec -- terraform plan -input=false$(if $(TF_CUSTOMER_PLAN_ARGS), $(TF_CUSTOMER_PLAN_ARGS)) -var="enable_connectors=false" -var="enable_jira_connector=false" -var="enable_confluence_connector=false" -var="enable_slack_connector=false" -var="enable_people_directory_connector=false" -var="enable_hubspot_connector=false" -out=$(PLANS_DIR)/foundation.tfplan) && chmod 0600 $(PLANS_DIR)/foundation.tfplan
	python3 scripts/plan_guard.py $(PLANS_DIR)/foundation.tfplan

apply-foundation:
	python3 scripts/plan_guard.py $(PLANS_DIR)/foundation.tfplan
	python3 scripts/credentials.py$(if $(CREDS_WORKDIR_FLAG), $(CREDS_WORKDIR_FLAG)) --with-token --exec -- terraform apply -input=false$(if $(TF_STATE_ARG), $(TF_STATE_ARG)) $(PLANS_DIR)/foundation.tfplan

dwd-checklist:
	@python3 scripts/status.py --dwd-checklist$(if $(CUSTOMER_FLAG), $(CUSTOMER_FLAG))

workspace-actions-checklist:
	@python3 scripts/status.py --workspace-actions-checklist$(if $(CUSTOMER_FLAG), $(CUSTOMER_FLAG))

jira-checklist:
	@python3 scripts/status.py --jira-checklist$(if $(CUSTOMER_FLAG), $(CUSTOMER_FLAG))

confluence-checklist:
	@python3 scripts/status.py --confluence-checklist$(if $(CUSTOMER_FLAG), $(CUSTOMER_FLAG))

slack-checklist:
	@python3 scripts/status.py --slack-checklist$(if $(CUSTOMER_FLAG), $(CUSTOMER_FLAG))

people-checklist:
	@python3 scripts/status.py --people-directory-checklist$(if $(CUSTOMER_FLAG), $(CUSTOMER_FLAG))

hubspot-checklist:
	@python3 scripts/status.py --hubspot-checklist$(if $(CUSTOMER_FLAG), $(CUSTOMER_FLAG))

geap-checklist:
	@python3 scripts/status.py --geap-checklist$(if $(CUSTOMER_FLAG), $(CUSTOMER_FLAG))

plan-governance:
	@mkdir -m 0700 -p $(PLANS_DIR) && chmod 0700 $(PLANS_DIR)
	(umask 077 && python3 scripts/credentials.py$(if $(CREDS_WORKDIR_FLAG), $(CREDS_WORKDIR_FLAG)) --with-token --exec -- terraform plan -input=false$(if $(TF_CUSTOMER_PLAN_ARGS), $(TF_CUSTOMER_PLAN_ARGS)) -target=google_project_service.services -target=google_project_service_identity.geap_sa -target=google_project_iam_member.group_admins_geap -out=$(PLANS_DIR)/governance.tfplan) && chmod 0600 $(PLANS_DIR)/governance.tfplan
	python3 scripts/plan_guard.py $(PLANS_DIR)/governance.tfplan

apply-governance:
	python3 scripts/plan_guard.py $(PLANS_DIR)/governance.tfplan
	python3 scripts/credentials.py$(if $(CREDS_WORKDIR_FLAG), $(CREDS_WORKDIR_FLAG)) --with-token --exec -- terraform apply -input=false$(if $(TF_STATE_ARG), $(TF_STATE_ARG)) $(PLANS_DIR)/governance.tfplan

plan-connectors:
	@mkdir -m 0700 -p $(PLANS_DIR) && chmod 0700 $(PLANS_DIR)
	python3 scripts/adopt_assistant.py$(if $(CUSTOMER_FLAG), $(CUSTOMER_FLAG))
	(umask 077 && python3 scripts/credentials.py$(if $(CREDS_WORKDIR_FLAG), $(CREDS_WORKDIR_FLAG)) --with-token --exec -- terraform plan -input=false$(if $(TF_CUSTOMER_PLAN_ARGS), $(TF_CUSTOMER_PLAN_ARGS)) -out=$(PLANS_DIR)/connectors.tfplan) && chmod 0600 $(PLANS_DIR)/connectors.tfplan
	python3 scripts/plan_guard.py $(PLANS_DIR)/connectors.tfplan

apply-connectors:
	python3 scripts/plan_guard.py $(PLANS_DIR)/connectors.tfplan
	python3 scripts/credentials.py$(if $(CREDS_WORKDIR_FLAG), $(CREDS_WORKDIR_FLAG)) --with-token --exec -- terraform apply -input=false$(if $(TF_STATE_ARG), $(TF_STATE_ARG)) $(PLANS_DIR)/connectors.tfplan && python3 scripts/configure.py --sync-workspace-actions$(if $(CUSTOMER_FLAG), $(CUSTOMER_FLAG))

licenses-dryrun:
	python3 scripts/allocate_licenses.py --distribute --dry-run$(if $(CUSTOMER_FLAG), $(CUSTOMER_FLAG))

licenses: licenses-dryrun
	python3 scripts/allocate_licenses.py --distribute$(if $(CUSTOMER_FLAG), $(CUSTOMER_FLAG))

licenses-list:
	python3 scripts/allocate_licenses.py --list$(if $(CUSTOMER_FLAG), $(CUSTOMER_FLAG))

verify:
	python3 scripts/verify.py --wait $(WAIT)$(if $(CUSTOMER_FLAG), $(CUSTOMER_FLAG))

check-marketing:
	python3 scripts/package_marketing_assets.py --check $(ARGS)

package-marketing:
	python3 scripts/package_marketing_assets.py --build $(ARGS)

deploy-marketing:
	python3 scripts/deploy_marketing_assets.py $(ARGS)

test:
	python3 scripts/package_marketing_assets.py --check
	python3 scripts/test_red.py
	terraform fmt -check
	terraform validate
