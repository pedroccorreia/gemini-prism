# Prism — Gemini Enterprise Provisioning Runbook

This runbook defines the authoritative, staged procedure for **Prism**: provisioning Gemini Enterprise (Vertex AI Search) with Google Workspace, Atlassian Jira, Atlassian Confluence, Slack Enterprise, and Google People Directory connectors across customer environments.

It serves both **human operators** and **autonomous AI agents** ([AGENTS.md](AGENTS.md)). Every stage contains machine-checkable preconditions, execution targets via `make`, success criteria, failure handling, and checklist items.

---

## Deployment Lifecycle & State Machine

```mermaid
stateDiagram-v2
  [*] --> S0: Clone Repository
  S0: Stage 0 — Preflight & Inputs (Agent, Human supplies values)
  S1: Stage 1 — Foundation Apply (Agent)
  G2: Stage 2 — DWD Authorization (HUMAN GATE)
  S3: Stage 3 — Connectors, Engine & Assistant (Agent)
  G4: Stage 4 — Subscription IDs Present? (HUMAN GATE if missing)
  S4: Stage 4 — License Distribution & User Store Binding (Agent)
  S5: Stage 5 — Verification & Handoff (Agent, then Human UAT)

  S0 --> S1: make status exit 0
  S1 --> G2: project_ids output present in state
  G2 --> S3: enable_connectors = true in terraform.tfvars
  S3 --> G4: search_engine_names present in state
  G4 --> S4: license_config_id and subscription_id set
  S4 --> S5: license configs ACTIVE across projects
  S5 --> [*]: make verify exit 0
```

---

## State Safety & Disaster Prevention

> [!CAUTION]
> **State Mismatch Protection:** If a local `terraform.tfstate` exists containing `google_project` resources whose `project_id` does not match the customer identifier `${project_id_prefix}${customer_id}-<env>`, running `terraform apply` will destroy those existing projects.
> `scripts/status.py` and `scripts/plan_guard.py` automatically detect state mismatches and refuse plan/apply actions. Never bypass this check by editing `.tf` files or force-applying.

### Configuration Format (`terraform.tfvars.json`) & HCL Migration

Prism uses native **`terraform.tfvars.json`** as its primary configuration format (read and written atomically by `scripts/_prism_config.py`), while remaining backwards-compatible with legacy HCL `terraform.tfvars`.

To migrate an existing HCL `terraform.tfvars` to `terraform.tfvars.json`:

```bash
python3 scripts/_prism_config.py --import-hcl terraform.tfvars
```

- The importer writes `terraform.tfvars.json` and preserves a backup copy at `terraform.tfvars.bak`.
- **Terraform loading order:** When both `terraform.tfvars` and `terraform.tfvars.json` exist in the working directory, Terraform loads both files — `terraform.tfvars.json` loads after `terraform.tfvars` and takes precedence on overlapping keys, while any non-overlapping keys defined only in `terraform.tfvars` remain active.
- Once you verify the imported config (`make status` and a zero-diff `make plan-foundation` / `make plan-connectors`), remove or archive `terraform.tfvars` so only `terraform.tfvars.json` is active.

---

## Multi-Customer Isolation (`CUSTOMER=<id>`) & Opt-In GCS Remote State Migration

### Isolated Per-Customer Deployments (`deployments/<customer>/`)

Pass `CUSTOMER=<id>` (lowercase alphanumeric, `-`, `_`, e.g. `acme`) to any `make` target — or `CUSTOMER=<id> ./bootstrap.sh` — to isolate all runtime artefacts under `deployments/<customer>/` (`terraform.tfvars.json`, `terraform.tfstate`, `.plans/`, `.env.*`, `config/license_allocations.json`, and `backend.hcl`, all gitignored):

```bash
make configure CUSTOMER=acme
make status CUSTOMER=acme
make plan-foundation CUSTOMER=acme && make apply-foundation CUSTOMER=acme
make plan-connectors CUSTOMER=acme && make apply-connectors CUSTOMER=acme
make licenses CUSTOMER=acme
make verify CUSTOMER=acme
```

Omitting `CUSTOMER` preserves existing root-level behaviour unchanged with zero migration required.

### Opt-In GCS Remote State Migration

GCS remote state with native locking is opt-in (`versions.tf` stays unchanged). Require explicit approval per deployment before creating a state bucket or running `-migrate-state`.

1. **Back up local state first (mandatory — never delete this backup during migration):**
   ```bash
   # Root-level deployment:
   cp terraform.tfstate terraform.tfstate.pre-gcs.bak
   # Isolated customer deployment:
   cp deployments/<customer>/terraform.tfstate deployments/<customer>/terraform.tfstate.pre-gcs.bak
   ```
2. **Enable the GCS backend template:**
   ```bash
   cp backend.tf.example backend.tf
   ```
3. **Create `deployments/<customer>/backend.hcl`** (gitignored):
   ```hcl
   bucket = "<your-versioned-state-bucket>"
   prefix = "prism/<customer>"
   ```
4. **Migrate state to GCS:**
   - **Root-level local state (`./terraform.tfstate`):**
     ```bash
     terraform init -backend-config=deployments/<customer>/backend.hcl -migrate-state
     ```
   - **Isolated local state (`deployments/<customer>/terraform.tfstate`):**
     ```bash
     terraform init -backend-config=deployments/<customer>/backend.hcl -reconfigure
     terraform state push deployments/<customer>/terraform.tfstate
     ```
5. **Verify zero diff:** Run `make status CUSTOMER=<customer>` and `make plan-connectors CUSTOMER=<customer>` (or omit `CUSTOMER` for root) and confirm 0 unexpected deletes or replacements. Keep `*.pre-gcs.bak` intact.

### Rollback (Returning to Local State)

A code revert alone does **not** move state back from GCS, and the local `.pre-gcs.bak` backup must remain intact:

1. Pull the current remote state (or use `terraform.tfstate.pre-gcs.bak` if no applies occurred after migration):
   ```bash
   terraform state pull > deployments/<customer>/terraform.tfstate.rollback
   ```
2. Remove `backend.tf` (keep `backend.tf.example`).
3. Restore the local state file (`cp deployments/<customer>/terraform.tfstate.rollback deployments/<customer>/terraform.tfstate`, or `cp terraform.tfstate.pre-gcs.bak terraform.tfstate` for root).
4. Re-initialise Terraform locally and verify a zero-diff plan:
   ```bash
   terraform init -reconfigure
   make status CUSTOMER=<customer>
   ```

---

## Stage 0 — Preflight & Inputs

**Owner:** Agent (Human supplies customer values)

**Preconditions (machine-checkable):**
- Tools check: `terraform version` (>= 1.5.0), `gcloud --version`, `python3 --version` (>= 3.9).
- Identity check: `gcloud auth application-default print-access-token` returns a valid token for a **customer Workspace domain user** who holds:
  - GCP IAM roles: `roles/resourcemanager.projectCreator` and `roles/billing.user`.
  - Google Workspace Admin role: **Groups Admin** (or Super Admin) in [Workspace Admin Console > Admin roles](https://admin.google.com/ac/roles) (required to create `google_cloud_identity_group`).

**Do:**
1. Check live status and blockers:
   ```bash
   make status
   ```
2. Configure input variables, select planned enterprise connectors, and choose whether to enable or skip the optional **GEAP Agent Governance Foundation (`geap_governance_mode`)**:
   - **Ahead-of-Time Scaffolding (Humans / Pre-seeded)**: Scaffold `terraform.tfvars.json` (or `deployments/<id>/terraform.tfvars.json`) without mutating GCP:
     ```bash
     make init CUSTOMER=<id>
     ```
     Edit the generated file directly with your `customer_id`, `customer_name`, `environments`, `project_id_prefix`, `folder_id`, `billing_account`, and `billing_project`, or apply a JSON file via `python3 scripts/configure.py --from-file <path>`.
   - **Interactive Terminal Wizard (Humans)**: Run the zero-dependency onboarding wizard:
     ```bash
     make configure
     ```
     Prompts first for `planned_connectors` (`[↑/↓]`, `[Space]`, `?` help) and second for **GEAP Agent Governance** (`"foundation"` to enable Agent Registry, Agent Identity, Gateway, Model Armor & Topology APIs + Admin IAM, or `"none"` to skip and deploy Gemini Enterprise only).
   - **Cross-Harness Combo-Box (Agents)**: Inspect the `interactive_questions` array (`planned_connectors`, `environments`, `geap_governance_mode`, `enable_workspace_actions`, `admin_feature_profile`) via `make status ARGS="--json"` or `make check-inputs ARGS="--json"`. Present questions through native harness tools (`ask_question`, `AskUserQuestion`), explicitly confirm `customer_id`, `customer_name`, `environments`, `project_id_prefix`, `folder_id`, `billing_account`, and `billing_project` with the operator before writing `terraform.tfvars.json`, and apply answers non-interactively:
     ```bash
     python3 scripts/configure.py --apply-json '{"planned_connectors": ["workspace", "jira"], "environments": ["non-prod", "prod"], "geap_governance_mode": "foundation", "customer_id": "acme"}'
     ```
3. Audit configured vs. missing variables (and any `billing_project` ADC warnings):
   ```bash
   make check-inputs
   ```
   Audits `terraform.tfvars.json` (or legacy `terraform.tfvars`) against `planned_connectors`, surfacing missing/placeholder variables, step-by-step lookup guides, Admin Console URLs, CLI lookup commands, required IAM roles, and official Help Center links.
4. Stage 0 Deployment Safety Guard:
   Verify that `planned_connectors` records customer intent (e.g. `["workspace", "jira"]`), while `enable_connectors = false`, `enable_jira_connector = false`, and `enable_people_directory_connector = false` remain `false` during Stage 0 to protect Stage 1 Foundation and Stage 2 Human Gates.
5. Run Terraform initialization and validation:
   ```bash
   terraform init
   terraform validate
   ```

**Done when:**
- `make check-inputs` returns exit code 0 (`Audit Status: ALL CONFIGURED`).
- `make status` returns exit code 0 and indicates readiness for Stage 1 (`foundation_apply`).

**If it fails:**
- Missing CLI tools: Install required packages (`terraform`, `gcloud`, `python3`).
- Missing or placeholder variables: Run `make configure` or `make check-inputs` to view resolution guides and console URLs.
- Authentication failure: Escalate using the **identity** template; run `gcloud auth application-default login` and `gcloud auth login`.
- State mismatch detected: Escalate using the **state_mismatch** template. Reconcile or back up foreign state before proceeding.

**Checklist:**
- [ ] Required tools verified in PATH
- [ ] Active GCP account authenticated with Workspace **Groups Admin** rights
- [ ] `planned_connectors` selected and `terraform.tfvars.json` (or legacy `terraform.tfvars`) populated with non-placeholder values
- [ ] `make check-inputs` audits clean with 0 missing variables
- [ ] Initial `terraform init` and `terraform validate` pass

---

## Stage 1 — Foundation Infrastructure Apply

**Owner:** Agent

**Preconditions (machine-checkable):**
- `make status` returns exit code 0 (`phase: 1, phase_name: "foundation_apply"`).
- `enable_connectors` is `false` in `terraform.tfvars`.

**Do:**
1. Generate and guard the foundation plan:
   ```bash
   make plan-foundation
   ```
2. Apply the guarded plan:
   ```bash
   make apply-foundation
   ```

**Done when:**
- `terraform output -json project_ids` contains all configured environments.
- `config/license_allocations.json` is automatically generated by Terraform.
- Re-plan produces zero diff (`make status` exits with code 2, signalling Stage 2 gate).

**If it fails:**
- `plan_guard` stops on deletions: Check why existing resources would be modified. Do not set `ALLOW_DESTROY=1` unless destruction is intended.
- `google_cloud_identity_group` 403 Forbidden: Provisioner principal lacks Groups Admin role in Google Workspace Admin Console. Escalate using **permissions** template.
- Project creation quota / billing link failure: Escalate to GCP organization billing admin.

**Checklist:**
- [ ] `make plan-foundation` generated `.plans/foundation.tfplan` with 0 deletes/replaces
- [ ] Foundation resources successfully applied across all environments
- [ ] Discovery Engine service agent identities created (`service-<PROJECT_NUMBER>@gcp-sa-discoveryengine.iam.gserviceaccount.com`)
- [ ] Cloud Identity Admin & User Groups created (`<customer_id>-<env>-admins@<domain>` and `<customer_id>-<env>-users@<domain>`)
- [ ] Location IdP configured to `GSUITE`
- [ ] *(If `geap_governance_mode = "foundation"`)* 16 GEAP Foundation APIs enabled, 4 Primary GEAP P4SAs pre-warmed, and 6 GEAP Admin/Topology IAM roles bound (`make geap-checklist`; to enable later on an already-provisioned Stage 3–5 deployment without touching running connectors, run `make plan-governance && make apply-governance`)

---

## Stage 2 — Workspace, Atlassian Jira, Confluence, Slack & HubSpot Authorization Gate

**Owner:** Human (Workspace Super Admin, Atlassian Admin, Slack Admin & HubSpot Admin Gate)

**Preconditions (machine-checkable):**
- `make status` returns exit code 2 (`phase: 2`, `phase_name: "dwd_authorization"`, `"jira_authorization"`, `"confluence_authorization"`, `"slack_authorization"`, or `"hubspot_authorization"`).
- Foundation projects and Discovery Engine service agents exist.

**Do:**
1. Retrieve the authorization parameters (including the **21-digit numeric `client_id`**):
   ```bash
   make dwd-checklist
   ```
   > **Where does the 21-digit numeric Client ID come from?**
   > `service-<PROJECT_NUMBER>@gcp-sa-discoveryengine.iam.gserviceaccount.com` is a Google-managed Service Agent and does not appear in the standard Cloud Console *Service Accounts* list. `make dwd-checklist` automatically resolves its 21-digit numeric OAuth2 `uniqueId` via the Service Usage API (`POST https://serviceusage.googleapis.com/v1beta1/projects/<PROJECT_NUMBER>/services/discoveryengine.googleapis.com:generateServiceIdentity`).
2. Open the [Google Workspace Admin Console - Domain-Wide Delegation](https://admin.google.com/ac/owl/domainwidedelegation).
3. Click **Add new** API client for each environment project:
   - **Client ID**: The 21-digit numeric `client_id` (`uniqueId`) or `service_agent_email` from `make dwd-checklist`.
   - **OAuth Scopes**: Copy and paste the comma-separated scope string from `dwd-checklist`:
     ```
     https://www.googleapis.com/auth/admin.directory.user.readonly,https://www.googleapis.com/auth/admin.directory.group.readonly,https://www.googleapis.com/auth/admin.directory.group.member.readonly,https://www.googleapis.com/auth/admin.directory.orgunit.readonly,https://www.googleapis.com/auth/admin.directory.userschema.readonly,https://www.googleapis.com/auth/directory.readonly,https://www.googleapis.com/auth/gmail.readonly,https://www.googleapis.com/auth/calendar.readonly,https://www.googleapis.com/auth/drive.readonly,https://www.googleapis.com/auth/chat.spaces.readonly,https://www.googleapis.com/auth/chat.messages.readonly,https://www.googleapis.com/auth/chat.memberships.readonly
     ```
   - Click **Authorize**.
4. In Workspace Admin Console (`https://admin.google.com`):
   - Under **Security > Access and data control > API controls > Google Cloud Core Services**, allow access for the environment GCP project IDs if prompted.
   - Under **Generative AI > Gemini Enterprise**, verify that Google Workspace data access is enabled for target Organizational Units / groups.
5. If Atlassian Jira is planned (`"jira"` in `planned_connectors` or `enable_jira_connector = true`):
   - Run `make jira-checklist` to view the Jira instance URI, resolved `cloudId` (`instance_id`), required OAuth scopes, and redirect URLs.
   - Ensure `connector_modes = ["FEDERATED"]` is configured in `jira_config`.
   - For Jira Cloud (`*.atlassian.net`, OAuth 2.0 3LO, v3): Register an OAuth 2.0 (3LO) app in [Atlassian Developer Console](https://developer.atlassian.com/console/myapps/) with callback URL `https://vertexaisearch.cloud.google.com/console/oauth/jira_oauth.html` (and `https://vertexaisearch.cloud.google.com/oauth-redirect` if Actions are enabled), configure the scopes from `jira-checklist`, and supply `client_id`, `client_secret`, and `instance_id` via `export TF_VAR_jira_auth='{"client_id":"...","client_secret":"...","instance_id":"..."}'` or `terraform.tfvars`.
   - Update `jira_config.instance_uri` and `jira_config.instance_id` in `terraform.tfvars`.
6. If Atlassian Confluence is planned (`"confluence"` in `planned_connectors` or `enable_confluence_connector = true`):
   - Run `make confluence-checklist` to view the Confluence instance URI, resolved `cloudId` (`instance_id`), required OAuth scopes, and redirect URLs.
   - Ensure `connector_modes = ["FEDERATED"]` is configured in `confluence_config`.
   - For Confluence Cloud (`*.atlassian.net`, OAuth 2.0 3LO, v4): Register/configure an OAuth 2.0 (3LO) app in [Atlassian Developer Console](https://developer.atlassian.com/console/myapps/) with callback URL `https://vertexaisearch.cloud.google.com/console/oauth/confluence_oauth.html` (and `https://vertexaisearch.cloud.google.com/oauth-redirect` if Actions are enabled), configure the scopes from `confluence-checklist`, and supply `client_id`, `client_secret`, and `instance_id` via `export TF_VAR_confluence_auth='{"client_id":"...","client_secret":"...","instance_id":"..."}'` or `terraform.tfvars`. (If Confluence shares the same Atlassian tenant and 3LO app as Jira, `TF_VAR_confluence_auth` and instance URI automatically fall back to `jira_auth` and `jira_config`.)
   - Update `confluence_config.instance_uri` and `confluence_config.instance_id` in `terraform.tfvars` (or omit to inherit from Jira).
7. If Slack Enterprise is planned (`"slack"` in `planned_connectors` or `enable_slack_connector = true`):
   - Run `make slack-checklist` to view the Slack workspace URI, `team_id`, OAuth callback URL (`https://vertexaisearch.cloud.google.com/oauth-redirect`), target federated entities (`conversation`, `message`, `file`), and scopes.
   - **Option A — Default Google-Managed OAuth (`slack_auth_type = "OAUTH"`, `v3` Federated + Actions):** No `TF_VAR_slack_auth` secret is required; set `slack_config.instance_uri` (e.g. `https://your-workspace.slack.com`) and optional `slack_config.team_id` (`T...` or `E...`) in `terraform.tfvars`. End users authorize Slack directly via **Sources → Connect** in the Gemini Enterprise Web App.
   - **Option B — Custom BYO Slack OAuth App (`slack_auth_type = "OAUTH"`):** Create a Slack App at [api.slack.com/apps](https://api.slack.com/apps) with redirect URL `https://vertexaisearch.cloud.google.com/oauth-redirect`, configure scopes from `make slack-checklist`, and export `export TF_VAR_slack_auth='{"client_id":"...","client_secret":"...","team_id":"T01234567"}'`.
8. If HubSpot CRM is planned (`"hubspot"` in `planned_connectors` or `enable_hubspot_connector = true`):
   - Run `make hubspot-checklist` to view the HubSpot CRM API endpoint (`https://api.hubapi.com`), target federated entities (`contacts`, `companies`, `deals`, `tickets`), write actions (`manage_crm_objects`), and required scopes.
   - **Option A — Google-Managed OAuth (`hubspot_auth_type = "OAUTH"`):** Requires **no** `TF_VAR_hubspot_auth` secret. After Stage 3 (`make apply-connectors`), the HubSpot Admin clicks **Authorize** on the HubSpot data store in the Google Cloud Console (`Gemini Enterprise > Data Stores`), and end users click **Connect** next to HubSpot in the Gemini Enterprise Web App (`Sources` panel).
   - **Option B — HubSpot Service Key (`hubspot_auth_type = "SERVICE_KEY"`):** In [HubSpot > Development > Keys > Service Keys](https://app.hubspot.com), create a Service Key (`pat-ap1-...`) with CRM read scopes (`crm.objects.contacts.read`, `crm.objects.companies.read`, `crm.objects.deals.read`, `crm.objects.owners.read`, `crm.objects.tickets.read`, `tickets`) and CRM write scopes (`crm.objects.contacts.write`, `crm.objects.companies.write`, `crm.objects.deals.write`, `crm.objects.tickets.write` when `enable_actions = true`), and supply it via `export TF_VAR_hubspot_auth='{"service_key":"pat-ap1-..."}'`.
9. If Google People & Org Directory is planned (`"people_directory"` in `planned_connectors` or `enable_people_directory_connector = true`):
   - Run `make people-checklist` to view directory configuration, target entities, and sync parameters.
   - People Directory reuses the DWD authorization above; ensure all Directory scopes (`user.readonly`, `orgunit.readonly`, `userschema.readonly`, `directory.readonly`) are authorized.
10. Enable planned connectors via Stage 2 Enablement Helper:
   ```bash
   make enable-connectors
   ```
   The enablement helper verifies that all prerequisites and credentials for `planned_connectors` are configured and valid (Workspace domain and customer ID, Jira/Confluence instance URI and OAuth credentials, Slack workspace URI, HubSpot OAuth or service key, People Directory scopes), then automatically flips the corresponding `enable_* = true` flags in `terraform.tfvars` (`enable_connectors`, `enable_jira_connector`, `enable_confluence_connector`, `enable_slack_connector`, `enable_hubspot_connector`, and/or `enable_people_directory_connector`). Alternatively, set flags manually in `terraform.tfvars`.

**Done when:**
- Planned connectors are validated and matching `enable_* = true` flags are enabled in `terraform.tfvars` via `make enable-connectors` (or manually set).
- If `enable_jira_connector = true`, `jira_config.instance_uri` is non-empty and non-placeholder.
- If `enable_confluence_connector = true`, `confluence_config.instance_uri` (or inherited `jira_config.instance_uri`) is non-empty and non-placeholder.
- If `enable_slack_connector = true`, `slack_config.instance_uri` (and/or `slack_config.team_id`) is non-empty and non-placeholder.
- If `enable_hubspot_connector = true`, either `hubspot_auth_type = "OAUTH"` is set (Google-Managed OAuth) or `TF_VAR_hubspot_auth` (or `.env.hubspot`) is configured with a valid service key (`pat-...`).
- `make status` returns exit code 0 (`phase: 3, phase_name: "connectors_and_engines_apply"`).

**If it fails:**
- DWD authorization rejected by Admin Console: Verify executing human is a Workspace Super Admin and use the 21-digit numeric `client_id` from `make dwd-checklist`.
- Incomplete scopes: Ensure all 12 required scopes are pasted without trailing spaces.
- Jira OAuth/Token rejection: Verify Atlassian 3LO app redirect URI and scopes match `make jira-checklist`, and credentials in `TF_VAR_jira_auth` have access to the target Jira Cloud instance.
- Confluence OAuth/Token rejection: Verify Atlassian 3LO app redirect URI and scopes match `make confluence-checklist`, and credentials in `TF_VAR_confluence_auth` (or fallback `TF_VAR_jira_auth`) have access to the target Confluence Cloud instance.
- Slack OAuth rejection: Verify `slack_config.instance_uri` and `slack_config.team_id` match the target workspace, and (if using BYO OAuth) verify `TF_VAR_slack_auth` `client_id` / `client_secret` and redirect URL match `make slack-checklist`.
- HubSpot token rejection: Verify the Service Key (`pat-ap1-...`) in `TF_VAR_hubspot_auth` has the required CRM read and write scopes from `make hubspot-checklist`.
- Enablement helper reports missing prerequisites: Run `make check-inputs` to identify unresolved variables and consult the Help Center reference table below.

### Connector Help Center Reference Table

| Connector | Mode | Official Help Center & Guides | Admin Consoles | Required IAM Roles & Credentials |
| :--- | :--- | :--- | :--- | :--- |
| **Google Workspace** (Gmail, Calendar, Drive, Chat) | `FEDERATED` + `ACTIONS` | [Workspace Connectors Guide](https://docs.cloud.google.com/gemini/enterprise/docs/connectors/introduction-to-connectors-and-data-stores)<br/>[Gmail Guide](https://docs.cloud.google.com/gemini/enterprise/docs/connectors/gmail)<br/>[Drive Guide](https://docs.cloud.google.com/gemini/enterprise/docs/connectors/drive) | [Workspace DWD Console](https://admin.google.com/ac/owl/domainwidedelegation)<br/>[Core Services](https://admin.google.com/ac/owl) | Google Workspace Super Admin<br/>21-digit numeric Client ID (`uniqueId`); Actions use Google-managed OAuth (0 secrets) |
| **Atlassian Jira Cloud** | `FEDERATED` | [Jira Cloud Connector Guide](https://docs.cloud.google.com/gemini/enterprise/docs/connectors/jira-cloud) | [Atlassian Developer Console](https://developer.atlassian.com/console/myapps/)<br/>[Atlassian Admin Console](https://admin.atlassian.com) | Atlassian Org Admin / Site Admin<br/>OAuth 2.0 (3LO) App / Token (`TF_VAR_jira_auth`) |
| **Atlassian Confluence** | `FEDERATED` | [Confluence Cloud Connector Guide](https://docs.cloud.google.com/gemini/enterprise/docs/connectors/confluence-cloud) | [Atlassian Developer Console](https://developer.atlassian.com/console/myapps/) | Atlassian Org Admin / Site Admin<br/>OAuth 2.0 (3LO) or Shared Jira credentials |
| **Slack Enterprise** | `FEDERATED` + `ACTIONS` | [Slack Connector Guide](https://docs.cloud.google.com/gemini/enterprise/docs/connectors/slack) | [Slack API Apps Console](https://api.slack.com/apps)<br/>[Slack Workspace Admin](https://app.slack.com/manage) | Slack Workspace Owner / Org Admin<br/>Google-Managed OAuth (0 secrets) or BYO OAuth App (`TF_VAR_slack_auth`) |
| **HubSpot CRM** | `FEDERATED` + `ACTIONS` | [HubSpot Connector Guide](https://docs.cloud.google.com/gemini/enterprise/docs/connectors/hubspot) | [HubSpot App Console](https://app.hubspot.com) | HubSpot Super Admin<br/>Service Key (`TF_VAR_hubspot_auth`) or OAuth |
| **Google People Directory** | `DATA_INGESTION` (Incremental) | [Google Directory API Guide](https://developers.google.com/admin-sdk/directory/v1/guides)<br/>[Cloud Identity Docs](https://cloud.google.com/identity/docs/) | [Workspace DWD Console](https://admin.google.com/ac/owl/domainwidedelegation) | Google Workspace Super Admin<br/>Service Agent DWD (0 additional credentials) |

**Checklist:**
- [ ] Retrieved 21-digit numeric `client_id`, service agent email, and scope CSV via `make dwd-checklist`
- [ ] Authorized DWD client for each environment in Google Workspace Admin Console (including Directory scopes)
- [ ] Allowed GCP projects under Google Cloud Core Services
- [ ] Configured Jira OAuth app / API token via `make jira-checklist` (if Jira planned)
- [ ] Configured Confluence OAuth app / credentials via `make confluence-checklist` (if Confluence planned)
- [ ] Configured Slack workspace URI / `team_id` (and optional BYO OAuth app) via `make slack-checklist` (if Slack planned)
- [ ] Configured HubSpot Service Key (`TF_VAR_hubspot_auth`) via `make hubspot-checklist` (if HubSpot planned)
- [ ] Inspected People Directory settings via `make people-checklist` (if People Directory planned)
- [ ] Validated prerequisites and enabled planned connectors via `make enable-connectors` (or flipped `enable_* = true` in `terraform.tfvars`)

---

## Stage 3 — Workspace, Jira, Confluence, Slack & HubSpot Connectors, Search Engines & Assistants

**Owner:** Agent (after Stage 2 Human Gate)

**Preconditions (machine-checkable):**
- `make status` returns exit code 0 (`phase: 3, phase_name: "connectors_and_engines_apply"`).
- `enable_connectors` is `true` in `terraform.tfvars` (or `enable_jira_connector`, `enable_confluence_connector`, `enable_slack_connector`, `enable_hubspot_connector`, or `enable_people_directory_connector` is `true` with valid configuration).

**Do:**
1. Generate and guard the connectors plan:
   ```bash
   make plan-connectors
   ```
2. Apply the guarded plan:
   ```bash
   make apply-connectors
   ```
   *(Connector credential files `.env.workspace`, `.env.jira`, `.env.confluence`, `.env.slack`, and `.env.hubspot` are stored as `0600` JSON and loaded automatically by `Makefile` via `scripts/credentials.py` without shell sourcing.)*

**Done when:**
- `terraform output -json search_engine_names` contains all configured environments.
- `terraform output -json assistant_names` contains all configured environments.
- All provisioned connectors (Workspace, Jira, Confluence, Slack, HubSpot, and/or People Directory) exist in state.
- Re-plan produces zero diff.

**If it fails:**
- Connector creation fails with `PERMISSION_DENIED` or `unauthorized_client`: Domain-Wide Delegation OAuth tokens can take up to 5–15 minutes to propagate. Wait 5 minutes and retry `make apply-connectors`.
- Jira, Confluence, or HubSpot connector fails with authentication/network error: Verify instance URI is reachable, allowlist static IPs if enabled, and verify `TF_VAR_jira_auth` / `TF_VAR_confluence_auth` / `TF_VAR_hubspot_auth`.
- Slack connector fails with `INITIALIZING` state update error or `400`: Wait for initial BAP connection provisioning to reach `ACTIVE`, and ensure `entities` uses `["conversation", "message", "file"]`.
- If permission failure persists after 15 minutes: Escalate with the **dwd**, **jira**, **confluence**, **slack**, or **hubspot** template to re-verify Client ID and scope entries.
- `google_discovery_engine_assistant.default` fails with `400` / `409` (`Only one assistant per engine is allowed` / `Already Exists`): Provisioning a search engine with `SEARCH_ADD_ON_LLM` automatically creates `default_assistant` on the backend. Re-run `make plan-connectors && make apply-connectors` — `make plan-connectors` automatically runs `scripts/adopt_assistant.py` before `terraform plan` to detect and import any backend-created `default_assistant` into state (using each environment's configured `location`) so the retry updates it cleanly with no manual `terraform import`.
- **Workspace Actions report `ActionState: CREATING` or `ActionConfigured: False`**: Run `python3 scripts/configure.py --sync-workspace-actions` (chained automatically in `make apply-connectors`). Workspace Actions use Google-managed OAuth (no `TF_VAR_workspace_oauth` needed); if your Workspace org restricts OAuth apps, allowlist client ID `502998392228-hpelhql0ouj9ckiu3l39lllsir24b02s.apps.googleusercontent.com` as **Trusted** in Workspace Admin Console (**Security > Access and data control > API controls > Manage app access**).
- **`make apply-connectors` fails during `--sync-workspace-actions` after Terraform apply succeeds**: `make apply-connectors` chains `terraform apply` and `python3 scripts/configure.py --sync-workspace-actions`, so any failed action-config PATCH or missing GCP access token causes `make apply-connectors` to exit non-zero even after Terraform resources are applied. This step is safely resumable: resolve the auth or API error and re-run `python3 scripts/configure.py --sync-workspace-actions` (or re-run `make apply-connectors`).
- **Web Grounding missing in Web App / Canvas reports *"Google Search isn't available in this app"***: Ensure `google_discovery_engine_search_engine.engines` (`APP_TYPE_INTRANET`) configures `search_tier = "SEARCH_TIER_ENTERPRISE"` and `required_subscription_tier = "SUBSCRIPTION_TIER_SEARCH_AND_ASSISTANT"` so `WidgetConfig.assistantSettings` is populated, and keep `assistant_web_grounding_type = "WEB_GROUNDING_TYPE_GOOGLE_SEARCH"` (note: `"WEB_GROUNDING_TYPE_ENTERPRISE_WEB_SEARCH"` provides text-only grounding for strict ZDR/VPC-SC compliance and does not supply web images in Canvas slides).

**Checklist:**
- [ ] `make plan-connectors` generated `.plans/connectors.tfplan` with 0 deletes/replaces
- [ ] Workspace data connectors provisioned (`google_mail`, `google_calendar`, `google_drive`, `google_chat`)
- [ ] Atlassian Jira connector provisioned with multi-entity data stores (if enabled)
- [ ] Atlassian Confluence connector provisioned with multi-entity federated data stores (if enabled)
- [ ] Slack Enterprise federated connector provisioned with `conversation`, `message`, and `file` data stores (if enabled)
- [ ] HubSpot CRM federated connector provisioned with `contacts`, `companies`, `deals`, and `tickets` data stores (if enabled)
- [ ] Unified Search Engine provisioned (`SEARCH_TIER_ENTERPRISE` + `SUBSCRIPTION_TIER_SEARCH_AND_ASSISTANT`) with flattened connector data stores
- [ ] Governed Gemini Enterprise Assistant provisioned with `assistant_web_grounding_type` (default `WEB_GROUNDING_TYPE_GOOGLE_SEARCH`)
- [ ] Engine-scoped IAM permissions granted to User Cloud Identity Groups

---

## Stage 4 — License Seat Distribution & User Store Binding

**Owner:** Agent (Human gate only if subscription IDs are missing)

**Preconditions (machine-checkable):**
- `license_config_id` and `subscription_id` in `terraform.tfvars` are populated with active billing subscription IDs. (If only the subscription name is visible in Cloud Console, run `python3 scripts/allocate_licenses.py --discover` to look up both UUIDs from the Billing Account.)
- `make status` returns exit code 0 (`phase: 4, phase_name: "license_distribution"`).

**Do:**
1. *(Optional)* Auto-discover active subscription and `license_config_id` from the Billing Account:
   ```bash
   python3 scripts/allocate_licenses.py --discover
   ```
2. Perform preflight checks and dry-run distribution:
   ```bash
   make licenses-dryrun
   ```
3. Execute seat distribution from Cloud Billing Account pool to environment projects (`make licenses` automatically binds `default_user_store` auto-registration and writes `license_config_names` back to `terraform.tfvars`):
   ```bash
   make licenses
   ```
4. List active project license configurations:
   ```bash
   make licenses-list
   ```
5. **Reconcile Terraform state:** Run `make plan-connectors && make apply-connectors` so `google_discovery_engine_user_store.default_license_config` reconciles against the `license_config_names` automatically written to `terraform.tfvars` (you can still run `python3 scripts/allocate_licenses.py --emit-tfvars` to inspect the block manually).

**Done when:**
- `make licenses-list` shows `ACTIVE` state with the expected seat allocations for each environment.
- `make status` returns exit code 0 (`phase: 5, phase_name: "verification"`).

**If it fails:**
- Missing subscription IDs: Run `python3 scripts/allocate_licenses.py --discover`. If no active subscription exists on the Billing Account, `make status` exits with code 2; escalate with the **subscription** template.
- Project number mismatch: Preflight assertions fail loudly. Verify that `config/license_allocations.json` project numbers match Cloud Resource Manager metadata.
- Insufficient pool capacity / Scaling seats:
  1. When changing `seat_allocations` in `terraform.tfvars`, run `make plan-connectors && make apply-connectors` first so `config/license_allocations.json` is updated before running `make licenses-dryrun && make licenses`.
  2. When increasing order seats via `cloudcommerceconsumerprocurement.googleapis.com/v1/billingAccounts/<BA>/orders/<ORDER_ID>:modify`, if `orderState` is `ORDER_STATE_PENDING_CANCELLATION`, first send `LINE_ITEM_CHANGE_TYPE_REVERT_CANCELLATION`, then send `LINE_ITEM_CHANGE_TYPE_UPDATE` with parameter `"name": "quantity"` and the existing `"offer"` URI. Wait **~5 minutes** (`LINE_ITEM_CHANGE_STATE_ACTIVATING`) for `billingAccountLicenseConfigs` `licenseCount` to update.
  3. **Single-Project Auto-Routing:** If only 1 project exists in `licenseConfigDistributions` when the billing order quantity increases, Discovery Engine auto-routes the new seats into that project's `licenseConfig`. Call `:retractLicenseConfig` (`fullRetract: false, licenseCount: "<delta>"`) on that project to return the seats to the billing pool before distributing to a new project.

**Checklist:**
- [ ] `make licenses-dryrun` passed preflight project verification and capacity checks
- [ ] `make licenses` distributed seats across environment projects, bound `default_user_store` auto-registration, and wrote `license_config_names` back to `terraform.tfvars`
- [ ] Terraform state reconciled via `make plan-connectors && make apply-connectors`

---

## Stage 5 — Verification & End-User Handoff

**Owner:** Agent, then Human (User Acceptance Testing)

**Preconditions (machine-checkable):**
- `make status` returns exit code 0 (`phase: 5, phase_name: "verification"`).

**Do:**
1. Run end-to-end verification (polls with timeout for connectors to transition to `ACTIVE`):
   ```bash
   make verify WAIT=15m
   ```
2. Review the printed summary table and Vertex AI Search console URLs (and if `geap_governance_mode = "foundation"`, inspect the GEAP Governance readiness & Day-2 handoff manifest via `make geap-checklist`).
3. Conduct User Acceptance Testing (Human):
   - Add pilot users to the provisioned Cloud Identity User Group (`<customer_id>-<env>-users@<domain>`).
   - Allow **1–3 minutes** for Cloud Identity group membership and User Store license auto-assignment to propagate.
   - Open the Vertex AI Search application console in an Incognito browser window.
   - If Slack Enterprise (or another 3rd-party federated connector) is enabled, open **Sources** in the Web App prompt bar and click **Connect** once to authorize your user account, then start a **New chat**.
   - Verify search queries across Gmail, Calendar, Drive, Chat, Jira, and Slack.
   - Verify Gemini Enterprise Assistant answers and web grounding.

**Done when:**
- `make verify` exits with code 0 (all components report `ACTIVE`).
- Pilot users can log in and execute search queries successfully.

**If it fails:**
- Connectors stuck in `INITIALIZING`: Allow up to 15–30 minutes for initial Workspace connector federation handshakes.
- User login denied or license not yet assigned: Wait 1–3 minutes for group membership propagation, and verify user store auto-registration is `true`.

**Checklist:**
- [ ] `make verify` passes with all components `ACTIVE`
- [ ] Console URLs confirmed accessible
- [ ] Pilot users granted access via Cloud Identity group
- [ ] End-to-end user search verification completed

---

## Enabling Google Workspace Actions (BAP + Google-Managed OAuth)

Prism supports Google Workspace Actions across all 4 connectors (`google_calendar`, `google_mail`, `google_drive`, `google_chat`) using Discovery Engine BAP Integration Connectors with **Google-managed OAuth** (0 customer secrets — no `TF_VAR_workspace_oauth` or custom GCP Web OAuth client required). Default actions cover Calendar (create/update/delete events), Gmail (send/reply/draft/label), Drive (create folder, copy/upload/share), and Chat (send/reply/add member — no `create_space`):

1. **(Optional) Allowlist Google-Managed OAuth App in Workspace Admin Console:**
   - Only required if your Workspace org restricts third-party or OAuth apps. Run `make workspace-actions-checklist` or open [Workspace Admin Console > API controls > Manage app access](https://admin.google.com/ac/owl/list?tab=configuredApps) (**Security > Access and data control > API controls > Manage app access**).
   - Add and mark client ID `502998392228-hpelhql0ouj9ckiu3l39lllsir24b02s.apps.googleusercontent.com` as **Trusted**.
2. **Enable Workspace Actions in `terraform.tfvars`:**
   ```hcl
   enable_workspace_actions = true
   ```
   *(When transitioning an existing `FEDERATED`-only connector, collection IDs automatically default to `*-actions-collection` to cleanly provision fresh collections.)*
3. **Deploy & Verify:**
   - Run `make plan-connectors && make apply-connectors` (which chains `python3 scripts/configure.py --sync-workspace-actions` to persist `actionConfig.isActionConfigured = true`).
   - Run `make verify` to confirm all Workspace connectors report `Action state: ACTIVE`, `ActionConfigured: True`, and `Modes: FEDERATED,ACTIONS`.
