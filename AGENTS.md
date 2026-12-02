# Agent Protocol — Prism (Gemini Enterprise Provisioning)

Autonomous agent protocol for Prism: provisioning Gemini Enterprise across customer environments.

## Start Here
Execute `make status ARGS="--json"` (add `CUSTOMER=<id>` for isolated `deployments/<id>/` workspaces). Act on `next_action`. Reference the matching stage in [RUNBOOK.md](RUNBOOK.md).

## Rules of Engagement
- **MUST**:
  1. Run `make status` before and after every action.
  2. Use `make plan-<stage>` and `make apply-<stage>` (always applies guarded saved plans).
  3. Use `make enable-connectors` to validate prerequisites and activate connectors in Stage 2.
  4. Run `make plan-connectors && make apply-connectors` after changing `seat_allocations` in `terraform.tfvars` (to refresh `config/license_allocations.json`), then run `make licenses-dryrun` before `make licenses`.
  5. Stop at human gates (`status.py` exit code 2) and post the designated hand-off template.
  6. Provision all data connectors (Workspace and third-party) in `FEDERATED` mode (`connector_modes = ["FEDERATED"]`, or `["FEDERATED", "ACTIONS"]` when MCP/BAP actions are enabled).
  7. When `enable_workspace_actions = true`, Workspace Actions use Google-managed OAuth (no `TF_VAR_workspace_oauth` needed; optional Workspace Admin allowlist client ID `502998392228-hpelhql0ouj9ckiu3l39lllsir24b02s.apps.googleusercontent.com` under `Security > Access and data control > API controls > Manage app access`), enable BAP write actions (`create_calendar_event`, `update_calendar_event`, etc.), rotate `collection_id` to distinct collection IDs (`*-actions-collection`) with `create_before_destroy = true`, and run `python3 scripts/configure.py --sync-workspace-actions` (chained in `make apply-connectors`) to persist `actionConfig.isActionConfigured = true`.
  8. Preserve supplemental non-Terraform data stores attached to the unified Search Engine via `extra_data_store_ids` in `terraform.tfvars` so `make apply-connectors` never detaches customer BigQuery/GCS or demo stores.
- **MUST NOT**:
  1. Run `terraform destroy` or apply any plan with deletions/replacements.
  2. Modify `.tf` files to bypass guards or remove `deletion_policy = "PREVENT"`.
  3. Flip `enable_connectors = true` without explicit human confirmation.
  4. Use `--skip-preflight` or switch GCP identities/credentials.
  5. Commit `terraform.tfvars`, `terraform.tfvars.json`, `terraform.tfstate`, `config/license_allocations.json`, `backend.hcl`, or any runtime file under `deployments/`.
  6. Provision `DATA_INGESTION` connectors or use `jira_server` / `confluence_server` / `BASIC_AUTH` against Atlassian Cloud (`*.atlassian.net`).
  7. Use `admin.directory.customschema.readonly` in DWD scopes; the valid Admin SDK scope for custom user schemas is `https://www.googleapis.com/auth/admin.directory.userschema.readonly`.
  8. Enable Google internal allowlists, `GOOGLE_INTERNAL` fields, or `custom_mcp` workarounds against `*mcp.googleapis.com`.

## Cross-Harness Combo-Box Protocol (Stage 0)
When entering Stage 0 (`make status ARGS="--json"` reports `phase: 0`):
0. **Ahead-of-Time Config**: Operators may pre-seed `terraform.tfvars.json` (or `deployments/<id>/terraform.tfvars.json`) via `make init [CUSTOMER=<id>]` or `python3 scripts/configure.py --from-file <path>`.
1. Parse the `interactive_questions` array (`planned_connectors` multi-select, `environments` multi-select, `geap_governance_mode` `"none"` vs `"foundation"`, `enable_workspace_actions` `"false"` vs `"true"`, and `admin_feature_profile` `"opinionated"` vs `"default"`) and Help Center URLs.
2. Query the human operator using your harness native combo-box tool (`ask_question`, `AskUserQuestion`) to select connectors, target environments, GEAP Agent Governance Foundation, Google Workspace Actions, and Admin Feature Profile.
3. **Confirm Foundation Inputs**: Before writing `terraform.tfvars.json` or running `make plan-foundation`, explicitly confirm `customer_id`, `customer_name`, `environments`, `project_id_prefix`, `folder_id`, `billing_account`, and `billing_project` with the operator (agents may propose `gcloud`-discovered `org_id`, `company_domain`, `workspace_customer_id`, `billing_account`, and `billing_project` as suggested defaults, but must never invent `customer_id`, `customer_name`, `environments`, or `project_id_prefix` unconfirmed).
4. Apply user selections non-interactively: `python3 scripts/configure.py --apply-json '<json>'` (or `--from-file <path>`, `--governance-mode <none|foundation> --workspace-actions <true|false>`).
5. Audit remaining variables and warnings (including `billing_project` under user ADC) via `make check-inputs` (and inspect GEAP Day-2 handoff metadata via `make geap-checklist` once provisioned).

## Human Gates
| Stage | Gate Reason | Signal for Resuming | Template |
| :--- | :--- | :--- | :--- |
| **Stage 0** | Missing inputs or invalid credentials | Valid `terraform.tfvars` / active ADC | `inputs` / `identity` |
| **Stage 2** | Domain-Wide Delegation & Workspace Admin access | `enable_connectors = true` | `dwd` |
| **Stage 2** | Atlassian Jira authorization / URI missing | Valid Jira URI & credentials configured | `jira` |
| **Stage 2** | Atlassian Confluence authorization / URI missing | Valid Confluence URI & credentials configured | `confluence` |
| **Stage 2** | Slack Enterprise authorization / URI missing | Valid Slack URI / `team_id` & credentials configured | `slack` |
| **Stage 2** | HubSpot CRM authorization / token missing | `hubspot_auth_type = "OAUTH"` or valid HubSpot service key (`TF_VAR_hubspot_auth`) configured | `hubspot` |
| **Stage 4** | Missing billing subscription IDs | Subscription IDs set in tfvars | `subscription` |

## Phase Detection (`make status ARGS="--json"`)
| Phase | Name | Owner | Condition | Next Action |
| :---: | :--- | :---: | :--- | :--- |
| 0 | `preflight_inputs` | Human | Missing tfvars/credentials/state mismatch | `make configure` or `make check-inputs` |
| 1 | `foundation_apply` | Agent | `project_ids` absent from state | `make plan-foundation && make apply-foundation` |
| 2 | `dwd_authorization` | Human | `enable_connectors == false` | `make dwd-checklist (then make enable-connectors)` |
| 3 | `connectors_and_engines_apply` | Agent | `search_engine_names` absent | `make plan-connectors && make apply-connectors` |
| 4 | `license_distribution` | Agent | `license_config_names` absent | `make licenses` |
| 5 | `verification` | Agent | All components present | `make verify` |

## Hand-off Templates
### `inputs`
```text
ACTION REQUIRED: Customer configuration variables missing or placeholder in terraform.tfvars.
Run `make configure` for the interactive wizard or `make check-inputs` to view step-by-step lookup guides.
```
### `dwd`
```text
ACTION REQUIRED (Workspace Super Admin): Authorize Domain-Wide Delegation in https://admin.google.com/ac/owl/domainwidedelegation.
Add API Client using the 21-digit numeric Client ID (uniqueId) and service agent email from `make dwd-checklist` with OAuth scopes CSV.
In https://admin.google.com, allow GCP projects under Security > Access and data control > API controls > Google Cloud Core Services, and verify Workspace data access under Generative AI > Gemini Enterprise. Set enable_connectors = true when done.
```
### `workspace_actions`
```text
OPTIONAL (Workspace Super Admin): Workspace Actions use Google-managed OAuth (0 secrets; no TF_VAR_workspace_oauth needed).
If your org restricts OAuth apps, run `make workspace-actions-checklist` and allowlist client ID 502998392228-hpelhql0ouj9ckiu3l39lllsir24b02s.apps.googleusercontent.com as Trusted in https://admin.google.com/ac/owl/list?tab=configuredApps (Security > Access and data control > API controls > Manage app access).
```
### `jira`
```text
ACTION REQUIRED (Atlassian Admin): Configure Atlassian Jira authorization.
Run `make jira-checklist` to view the OAuth 2.0 (3LO) callback URL, required scopes, and instance URI.
Configure Atlassian Developer Console app or API token, set TF_VAR_jira_auth, and update jira_config.instance_uri in terraform.tfvars.
```
### `confluence`
```text
ACTION REQUIRED (Atlassian Admin): Configure Atlassian Confluence authorization.
Run `make confluence-checklist` to view the OAuth 2.0 (3LO) callback URL, required scopes, and instance URI.
Configure Atlassian Developer Console app or API token, set TF_VAR_confluence_auth (or reuse TF_VAR_jira_auth), and update confluence_config.instance_uri in terraform.tfvars.
```
### `slack`
```text
ACTION REQUIRED (Slack Admin): Configure Slack Enterprise authorization.
Run `make slack-checklist` to view the Federated + MCP Actions setup, OAuth redirect URL, and target entities.
Set slack_config.instance_uri (and optional team_id) in terraform.tfvars; optionally create a BYO Slack App in https://api.slack.com/apps and set TF_VAR_slack_auth.
```
### `hubspot`
```text
ACTION REQUIRED (HubSpot Admin): Configure HubSpot CRM authorization.
Run `make hubspot-checklist` to view the required CRM read/write scopes and target entities (contacts, companies, deals, tickets).
Either set hubspot_auth_type = "OAUTH" in terraform.tfvars for Google-Managed OAuth (Admin authorizes in GCP Console Data Stores UI), or create a Service Key in https://app.hubspot.com (Development > Keys > Service Keys) (pat-ap1-...) and set TF_VAR_hubspot_auth='{"oauth_access_token":"pat-ap1-..."}'.
```
### `permissions`
```text
ACTION REQUIRED (IAM & Workspace Admin): The executing principal lacks required permissions.
Grant GCP roles (roles/resourcemanager.projectCreator, roles/billing.user) AND Workspace Groups Admin in https://admin.google.com/ac/roles.
```
### `subscription`
```text
ACTION REQUIRED (Billing Admin): Gemini Enterprise subscription IDs are missing.
Purchase subscription on Billing Account (or run `python3 scripts/allocate_licenses.py --discover`) and set license_config_id and subscription_id in terraform.tfvars.
```
### `state_mismatch`
```text
CRITICAL (Human Intervention): Local state contains projects from another deployment.
Do not apply. Backup or isolate current state before proceeding (see RUNBOOK.md §State Safety).
```
### `identity`
```text
ACTION REQUIRED: Active GCP credentials not found.
Run `gcloud auth application-default login` and `gcloud auth login` with a customer domain identity that holds Workspace Groups Admin.
```

## Troubleshooting
| Error Signature | Cause | Remediation |
| :--- | :--- | :--- |
| `plan_guard: DESTRUCTIVE CHANGES` | Resources would be deleted/replaced | Inspect diff; verify customer IDs; never bypass |
| `DWD: Invalid scope customschema` | Wrong Admin SDK schema scope name | Use `https://www.googleapis.com/auth/admin.directory.userschema.readonly` |
| `google_cloud_identity_group: 403` | Missing Groups Admin permission | Post `permissions` template (requires Workspace Groups Admin) |
| `connectors: PERMISSION_DENIED` | DWD token propagation latency | Wait 5 minutes and retry `make apply-connectors` |
| `Workspace Actions: ActionState CREATING / ActionConfigured False` | Terraform omitted `OUTPUT_ONLY` field `actionConfig.isActionConfigured` or Google-managed OAuth app blocked by org | Run `python3 scripts/configure.py --sync-workspace-actions` (chained in `make apply-connectors`); if org restricts OAuth apps, allowlist `502998392228-hpelhql0ouj9ckiu3l39lllsir24b02s.apps.googleusercontent.com` in Workspace Admin API controls |
| `jira: 401/403/UNAUTHORIZED` | Invalid Jira credentials or scopes | Post `jira` template; verify `TF_VAR_jira_auth` |
| `confluence: 401/403/UNAUTHORIZED` | Invalid Confluence credentials or scopes | Post `confluence` template; verify `TF_VAR_confluence_auth` / `TF_VAR_jira_auth` |
| `slack: 401/403/invalid_auth` | Invalid Slack OAuth credentials or scopes | Post `slack` template; verify `slack_config` & `TF_VAR_slack_auth` |
| `hubspot: 401/403/UNAUTHORIZED` | Invalid HubSpot service key or scopes | Post `hubspot` template; verify `TF_VAR_hubspot_auth` |
| `DataStore ... is being deleted` | Async GCP deletion after collection removal (up to 2h) | Use a distinct `collection_id` in connector config |
| `Error 400: DataStore ... currently exists in list at index N of Engine` | Deleting an existing connector before detaching its data store from `google_discovery_engine_search_engine` | Keep `lifecycle { create_before_destroy = true }` on `google_discovery_engine_data_connector.connectors` so the Engine updates before old collections are destroyed |
| `DeleteCollection: 500 / spanner: value not found` | Deleting a `FEDERATED` connector while `state == "CREATING"` | Wait ~5m for BAP connection to reach `ACTIVE` or `FAILED` before deleting |
| `assistant: 409 ALREADY_EXISTS` | Engine auto-creates `default_assistant` | Re-run `make plan-connectors && make apply-connectors` (`make plan-connectors` runs `scripts/adopt_assistant.py` pre-plan to auto-import) |
| `Google Search isn't available in this app / WidgetConfig assistantSettings null` | `APP_TYPE_INTRANET` engine missing `required_subscription_tier = "SUBSCRIPTION_TIER_SEARCH_AND_ASSISTANT"` or Canvas missing `WEB_GROUNDING_TYPE_GOOGLE_SEARCH` | Ensure `search_engine_config` sets `SEARCH_TIER_ENTERPRISE` + `SUBSCRIPTION_TIER_SEARCH_AND_ASSISTANT` and `assistant_web_grounding_type = "WEB_GROUNDING_TYPE_GOOGLE_SEARCH"` |
| `missing license_config_id` | Console only displays Subscription ID | Run `python3 scripts/allocate_licenses.py --discover` |
| `distributeLicenseConfig: Insufficient` | Billing pool out of seats or auto-routed to 1st project | Increase order `quantity` (takes ~5m to activate) or partial-retract (`fullRetract: false`) auto-routed seats |
| `Procurement Order: 400 on modify` | Order in `ORDER_STATE_PENDING_CANCELLATION` or wrong param | Revert cancellation first, then update `quantity` with `offer` URI |

## Repository Map
- `assets/`: Vector SVGs (`prism-banner.svg`, `prism-logo.svg`, `prism-icon.svg`) and high-res brand artwork.
- `Makefile`, `RUNBOOK.md`: Unified command surface (`make status`, `make plan-*`, `make apply-*`) and staged deployment runbook.
- `main.tf`, `variables.tf`, `outputs.tf`, `backend.tf.example`: Core Terraform configuration and opt-in GCS backend template.
- `scripts/configure.py`: Interactive connector onboarding wizard and variable audit engine.
- `scripts/status.py`, `scripts/plan_guard.py`: Live phase detection engine and `.tfplan` destructive change guard.
- `scripts/allocate_licenses.py`, `scripts/verify.py`: Seat distribution tool and post-deployment validation script.
