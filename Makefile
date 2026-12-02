.PHONY: status configure check-inputs enable-connectors plan-foundation apply-foundation plan-governance apply-governance dwd-checklist workspace-actions-checklist jira-checklist confluence-checklist slack-checklist people-checklist hubspot-checklist geap-checklist plan-connectors apply-connectors licenses-dryrun licenses licenses-list verify check-marketing package-marketing deploy-marketing test help

WAIT ?= 15m

help:
	@echo ""
	@echo "  ═══╗  ╱╲"
	@echo "  ═══╬─╱  ╲──✦   P R I S M   │ Gemini Enterprise Provisioning Engine"
	@echo "  ═══╝╱____╲     v1.0        │ Workspace · Jira · Confluence · Slack · HubSpot · Identity · Licensing"
	@echo ""
	@echo "Available targets:"
	@echo "  status                      - Check deployment status & live phase"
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
	python3 scripts/status.py $(ARGS)

configure:
	python3 scripts/configure.py $(ARGS)

check-inputs:
	python3 scripts/configure.py --check $(ARGS)

enable-connectors:
	python3 scripts/configure.py --enable-connectors $(ARGS)

plan-foundation:
	@mkdir -m 0700 -p .plans && chmod 0700 .plans
	(umask 077 && python3 scripts/credentials.py --with-token --exec -- terraform plan -input=false -var="enable_connectors=false" -var="enable_jira_connector=false" -var="enable_confluence_connector=false" -var="enable_slack_connector=false" -var="enable_people_directory_connector=false" -var="enable_hubspot_connector=false" -out=.plans/foundation.tfplan) && chmod 0600 .plans/foundation.tfplan
	python3 scripts/plan_guard.py .plans/foundation.tfplan

apply-foundation:
	python3 scripts/plan_guard.py .plans/foundation.tfplan
	python3 scripts/credentials.py --with-token --exec -- terraform apply -input=false .plans/foundation.tfplan

dwd-checklist:
	@python3 scripts/status.py --dwd-checklist

workspace-actions-checklist:
	@python3 scripts/status.py --workspace-actions-checklist

jira-checklist:
	@python3 scripts/status.py --jira-checklist

confluence-checklist:
	@python3 scripts/status.py --confluence-checklist

slack-checklist:
	@python3 scripts/status.py --slack-checklist

people-checklist:
	@python3 scripts/status.py --people-directory-checklist

hubspot-checklist:
	@python3 scripts/status.py --hubspot-checklist

geap-checklist:
	@python3 scripts/status.py --geap-checklist

plan-governance:
	@mkdir -m 0700 -p .plans && chmod 0700 .plans
	(umask 077 && python3 scripts/credentials.py --with-token --exec -- terraform plan -input=false -target=google_project_service.services -target=google_project_service_identity.geap_sa -target=google_project_iam_member.group_admins_geap -out=.plans/governance.tfplan) && chmod 0600 .plans/governance.tfplan
	python3 scripts/plan_guard.py .plans/governance.tfplan

apply-governance:
	python3 scripts/plan_guard.py .plans/governance.tfplan
	python3 scripts/credentials.py --with-token --exec -- terraform apply -input=false .plans/governance.tfplan

plan-connectors:
	@mkdir -m 0700 -p .plans && chmod 0700 .plans
	python3 scripts/adopt_assistant.py
	(umask 077 && python3 scripts/credentials.py --with-token --exec -- terraform plan -input=false -out=.plans/connectors.tfplan) && chmod 0600 .plans/connectors.tfplan
	python3 scripts/plan_guard.py .plans/connectors.tfplan

apply-connectors:
	python3 scripts/plan_guard.py .plans/connectors.tfplan
	python3 scripts/credentials.py --with-token --exec -- terraform apply -input=false .plans/connectors.tfplan && python3 scripts/configure.py --sync-workspace-actions

licenses-dryrun:
	python3 scripts/allocate_licenses.py --distribute --dry-run

licenses: licenses-dryrun
	python3 scripts/allocate_licenses.py --distribute

licenses-list:
	python3 scripts/allocate_licenses.py --list

verify:
	python3 scripts/verify.py --wait $(WAIT)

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
