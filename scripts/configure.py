#!/usr/bin/env python3
"""
Interactive Connector Onboarding Wizard & Input Variable Configuration Engine.

Provides:
- Mode A (Cross-Harness Combo-Box Integration): Machine-readable schema (--check --json)
  with interactive_questions array, paired with non-interactive application (--apply-json, --connectors, --set).
- Mode B (Interactive Terminal Combo-Box): Arrow-key ([↑/↓]) and spacebar ([Space])
  multi-select combo-box ([✓] / [ ]) with automatic fallback to numbered selection on non-TTY streams,
  and inline contextual help ('?') rendering boxed console links and Help Center guides.
- Stage-Aware Deployment Safety: Stage 0 prevents bypass of Foundation and Human Gates
  by enforcing enable_* = false while recording planned_connectors.
- Missing Variable Audit (--check / make check-inputs): Audits variables against Help Center guides.
- Stage 2 Enablement Helper (--enable-connectors / make enable-connectors): Validates prerequisites
  and flips enable_* = true for planned connectors.

100% Python Standard Library (zero external pip dependencies).
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

try:
    from scripts import _prism_config, credentials
    from scripts.status import determine_status as _determine_status
except ImportError:
    import _prism_config
    import credentials
    from status import determine_status as _determine_status

# Optional POSIX raw terminal support
try:
    import select
    import termios
    import tty
    TERMIOS_AVAILABLE = True
except ImportError:
    TERMIOS_AVAILABLE = False


CONNECTOR_OPTIONS = [
    {
        "value": "workspace",
        "label": "Google Workspace (Gmail, Drive, Docs)",
        "description": "Domain-Wide Delegation connector for corporate email and files",
        "docs_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/drive",
        "help_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/drive",
        "doc_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/drive",
        "admin_url": "https://admin.google.com/ac/owl/domainwidedelegation",
        "lookup_command": "gcloud auth list",
        "required_roles": ["Google Workspace Super Admin"],
        "default": True,
        "enable_flag": "enable_connectors",
    },
    {
        "value": "jira",
        "label": "Jira Cloud",
        "description": "Atlassian Jira Cloud project and issue search connector",
        "docs_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/jira-cloud",
        "help_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/jira-cloud",
        "doc_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/jira-cloud",
        "admin_url": "https://developer.atlassian.com/console/myapps/",
        "lookup_command": "curl -s https://<site>.atlassian.net/_edge/tenant_info | jq -r .cloudId",
        "required_roles": ["Atlassian Site Administrator"],
        "default": False,
        "enable_flag": "enable_jira_connector",
    },
    {
        "value": "confluence",
        "label": "Atlassian Confluence Cloud",
        "description": "Atlassian Confluence spaces, pages, and blogposts federated search connector",
        "docs_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/confluence-cloud",
        "help_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/confluence-cloud",
        "doc_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/confluence-cloud",
        "admin_url": "https://developer.atlassian.com/console/myapps/",
        "lookup_command": "curl -s https://<site>.atlassian.net/_edge/tenant_info | jq -r .cloudId",
        "required_roles": ["Atlassian Site Administrator"],
        "default": False,
        "enable_flag": "enable_confluence_connector",
    },
    {
        "value": "slack",
        "label": "Slack Enterprise",
        "description": "Slack channels, messages, files, and MCP actions federated search connector",
        "docs_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/slack",
        "help_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/slack",
        "doc_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/slack",
        "admin_url": "https://api.slack.com/apps",
        "lookup_command": "echo 'https://<workspace>.slack.com'",
        "required_roles": ["Slack Workspace Owner / Org Admin"],
        "default": False,
        "enable_flag": "enable_slack_connector",
    },
    {
        "value": "people_directory",
        "label": "Google Workspace People Directory",
        "description": "User profile and directory search connector",
        "docs_url": "https://developers.google.com/admin-sdk/directory/v1/guides",
        "help_url": "https://developers.google.com/admin-sdk/directory/v1/guides",
        "doc_url": "https://developers.google.com/admin-sdk/directory/v1/guides",
        "admin_url": "https://admin.google.com/ac/owl/domainwidedelegation",
        "lookup_command": "echo 'people-directory-collection'",
        "required_roles": ["Google Workspace Super Admin"],
        "default": False,
        "enable_flag": "enable_people_directory_connector",
    },
    {
        "value": "hubspot",
        "label": "HubSpot CRM",
        "description": "HubSpot CRM contacts, companies, deals, tickets, and CRM actions federated search connector",
        "docs_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/hubspot",
        "help_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/hubspot",
        "doc_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/hubspot",
        "admin_url": "https://app.hubspot.com",
        "lookup_command": "echo 'export TF_VAR_hubspot_auth={\"oauth_access_token\":\"pat-ap1-...\"}'",
        "required_roles": ["HubSpot Super Admin"],
        "default": False,
        "enable_flag": "enable_hubspot_connector",
    },
]

GEAP_GOVERNANCE_OPTIONS = [
    {
        "value": "none",
        "label": "Skip GEAP Governance (Gemini Enterprise Only)",
        "description": "Provisions Gemini Enterprise Search, Assistant, and Federated Connectors only",
        "docs_url": "https://docs.cloud.google.com/gemini/enterprise/docs/overview",
        "help_url": "https://docs.cloud.google.com/gemini/enterprise/docs/overview",
        "doc_url": "https://docs.cloud.google.com/gemini/enterprise/docs/overview",
        "default": True,
    },
    {
        "value": "foundation",
        "label": "Enable GEAP Governance Foundation (Agent Registry, Gateway, Model Armor & Topology)",
        "description": "Enables underlying GEAP Registry, Identity, Gateway, Model Armor & Topology APIs, pre-warms P4SAs, and binds GEAP Admin IAM (zero deployed agents required)",
        "docs_url": "https://docs.cloud.google.com/agent-registry/overview",
        "help_url": "https://docs.cloud.google.com/agent-registry/overview",
        "doc_url": "https://docs.cloud.google.com/agent-registry/overview",
        "default": False,
    },
]

ADMIN_FEATURE_PROFILE_OPTIONS = [
    {
        "value": "opinionated",
        "label": "(Recommended) Opinionated Enterprise Setup — Enable Skills, Skill Sharing, Projects, Canvas & Model Selector",
        "description": "Enables skills, skill-sharing (without admin approval), Projects (disable-projects=OFF), Canvas, model-selector, session/group sharing, and speech-to-text",
        "docs_url": "https://docs.cloud.google.com/gemini/enterprise/docs/overview",
        "help_url": "https://docs.cloud.google.com/gemini/enterprise/docs/overview",
        "doc_url": "https://docs.cloud.google.com/gemini/enterprise/docs/overview",
        "default": True,
    },
    {
        "value": "default",
        "label": "GCP Default Setup — Leave Out-of-the-Box Defaults",
        "description": "Leaves Discovery Engine Search Engine feature flags at GCP defaults (skills and projects disabled unless overridden in engine_features_override)",
        "docs_url": "https://docs.cloud.google.com/gemini/enterprise/docs/overview",
        "help_url": "https://docs.cloud.google.com/gemini/enterprise/docs/overview",
        "doc_url": "https://docs.cloud.google.com/gemini/enterprise/docs/overview",
        "default": False,
    },
]

WORKSPACE_ACTIONS_OPTIONS = [
    {
        "value": "false",
        "label": "Federated Search Only — Standard DWD Read Baseline",
        "description": "Provisions Gmail, Calendar, Drive, and Chat in FEDERATED search mode via Domain-Wide Delegation",
        "docs_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/drive",
        "help_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/drive",
        "doc_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/drive",
        "default": False,
    },
    {
        "value": "true",
        "label": "(Recommended) Enable Workspace Actions (BAP Write Actions + 3LO Web OAuth)",
        "description": "Enables create/update events in Calendar, send/reply/label in Gmail, folder/copy/upload in Drive, and space/reply in Chat via 3LO Web OAuth (TF_VAR_workspace_oauth)",
        "docs_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/calendar",
        "help_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/calendar",
        "doc_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/calendar",
        "default": True,
    },
]

HUBSPOT_ACTIONS_OPTIONS = [
    {
        "value": "false",
        "label": "Federated Search Only — CRM Read Baseline",
        "description": "Provisions HubSpot CRM contacts, companies, deals, and tickets in FEDERATED read-only search mode",
        "docs_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/hubspot",
        "help_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/hubspot",
        "doc_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/hubspot",
        "default": False,
    },
    {
        "value": "true",
        "label": "(Recommended) Enable HubSpot CRM Actions (Create & Update Contacts, Companies, Deals & Tickets)",
        "description": "Enables FEDERATED + ACTIONS mode with BAP CRM write actions (requires crm.objects.*.write scopes on Service Key)",
        "docs_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/hubspot",
        "help_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/hubspot",
        "doc_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/hubspot",
        "default": True,
    },
]

PLACEHOLDER_STRINGS = {
    "example-customer",
    "example customer",
    "example.com",
    "c01234567",
    "0x1xxx-xxxxxx-xxxxxx",
    "00000000-0000-0000-0000-000000000000",
    "t00000000",
    "e00000000",
}

VARIABLE_METADATA = {
    "customer_id": {
        "name": "customer_id",
        "title": "Customer Slug",
        "description": "Unique lowercase alphanumeric customer slug (e.g. 'acme')",
        "connector": "foundation",
        "where_to_get": "Choose a short unique slug (alphanumeric, lowercase, hyphenated). Used in project IDs (${customer_id}-${env}).",
        "admin_url": "https://console.cloud.google.com",
        "lookup_command": "echo 'acme'",
        "required_roles": ["roles/resourcemanager.projectCreator"],
        "help_center_url": "https://cloud.google.com/resource-manager/docs/creating-managing-projects",
    },
    "customer_name": {
        "name": "customer_name",
        "title": "Customer Display Name",
        "description": "Human-readable display name of the customer organization",
        "connector": "foundation",
        "where_to_get": "Customer's official organization display name.",
        "admin_url": "https://admin.google.com/ac/accountsettings",
        "lookup_command": "echo 'Acme Corporation'",
        "required_roles": ["roles/resourcemanager.projectCreator"],
        "help_center_url": "https://support.google.com/a/answer/10070793",
    },
    "company_domain": {
        "name": "company_domain",
        "title": "Google Workspace Domain",
        "description": "Primary domain name of Google Workspace tenant (e.g. acme.com)",
        "connector": "foundation",
        "where_to_get": "Primary Google Workspace domain registered to your tenant.",
        "admin_url": "https://admin.google.com/ac/domains/manage",
        "lookup_command": "gcloud organizations list",
        "required_roles": ["Google Workspace Super Admin", "Groups Admin"],
        "help_center_url": "https://support.google.com/a/answer/182081",
    },
    "workspace_customer_id": {
        "name": "workspace_customer_id",
        "title": "Google Workspace Customer ID",
        "description": "Google Workspace Customer ID (e.g. C01234567)",
        "connector": "foundation",
        "where_to_get": "Alphanumeric Google Workspace Customer ID. In Admin Console: Account > Account settings > Profile > Customer ID.",
        "admin_url": "https://admin.google.com/ac/accountsettings",
        "lookup_command": "gcloud organizations list --format='value(owner.directoryCustomerId)'",
        "required_roles": ["Google Workspace Super Admin"],
        "help_center_url": "https://support.google.com/a/answer/10070793",
    },
    "billing_account": {
        "name": "billing_account",
        "title": "GCP Cloud Billing Account ID",
        "description": "GCP Cloud Billing Account ID in format 0X1XXX-XXXXXX-XXXXXX",
        "connector": "foundation",
        "where_to_get": "Google Cloud Console > Billing > Billing account management.",
        "admin_url": "https://console.cloud.google.com/billing",
        "lookup_command": "gcloud billing accounts list --format='table(name,displayName,open)'",
        "required_roles": ["roles/billing.admin", "roles/billing.user"],
        "help_center_url": "https://cloud.google.com/billing/docs/how-to/find-billing-account-id",
    },
    "jira_instance_uri": {
        "name": "jira_instance_uri",
        "title": "Atlassian Jira Site URL",
        "description": "Atlassian Jira base URL (e.g. https://<site>.atlassian.net)",
        "connector": "jira",
        "where_to_get": "Atlassian Admin Console or your Jira Cloud site URL.",
        "admin_url": "https://developer.atlassian.com/console/myapps/",
        "lookup_command": "echo 'https://<your-domain>.atlassian.net'",
        "required_roles": ["Atlassian Site Administrator"],
        "help_center_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/jira-cloud",
    },
    "jira_auth": {
        "name": "jira_auth",
        "title": "Atlassian Jira Credentials",
        "description": "Atlassian Jira credentials (client_id, client_secret, instance_id or api_token)",
        "connector": "jira",
        "where_to_get": "Atlassian Developer Console (OAuth 2.0 3LO App) or API Tokens.",
        "admin_url": "https://developer.atlassian.com/console/myapps/",
        "lookup_command": "curl -s https://<site>.atlassian.net/_edge/tenant_info | jq -r .cloudId",
        "required_roles": ["Atlassian Site Administrator"],
        "help_center_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/jira-cloud",
    },
    "slack_instance_uri": {
        "name": "slack_instance_uri",
        "title": "Slack Workspace URL",
        "description": "Slack workspace base URL (e.g. https://<workspace>.slack.com)",
        "connector": "slack",
        "where_to_get": "Slack Workspace or Enterprise Grid URL (https://<workspace>.slack.com).",
        "admin_url": "https://app.slack.com/manage",
        "lookup_command": "echo 'https://<your-workspace>.slack.com'",
        "required_roles": ["Slack Workspace Owner / Org Admin"],
        "help_center_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/slack",
    },
    "hubspot_auth": {
        "name": "hubspot_auth",
        "title": "HubSpot CRM Service Key",
        "description": "HubSpot Service Key (e.g. pat-ap1-...) passed via TF_VAR_hubspot_auth",
        "connector": "hubspot",
        "where_to_get": "HubSpot > Development > Keys > Service Keys (create Service Key with CRM read and write scopes and copy access token).",
        "admin_url": "https://app.hubspot.com",
        "lookup_command": "echo 'export TF_VAR_hubspot_auth={\"oauth_access_token\":\"pat-ap1-...\"}'",
        "required_roles": ["HubSpot Super Admin"],
        "help_center_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/hubspot",
    },
    "workspace_oauth": {
        "name": "workspace_oauth",
        "title": "Google Workspace OAuth 2.0 Web Client",
        "description": "Google Cloud Web Application OAuth 2.0 Client credentials (client_id, client_secret) for Workspace Actions",
        "connector": "workspace",
        "where_to_get": "Google Cloud Console > APIs & Services > Credentials > Create Credentials > OAuth client ID (Web application) with redirect URIs https://vertexaisearch.cloud.google.com/console/oauth/default_oauth.html and https://vertexaisearch.cloud.google.com/oauth-redirect.",
        "admin_url": "https://console.cloud.google.com/apis/credentials",
        "lookup_command": "echo '{\"client_id\":\"...\",\"client_secret\":\"...\"}'",
        "required_roles": ["roles/oauthconfig.editor", "roles/serviceusage.serviceUsageAdmin"],
        "help_center_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/calendar",
    },
    "workspace_admin_email": {
        "name": "workspace_admin_email",
        "title": "Google Workspace Admin Email",
        "description": "Email address of a Google Workspace Administrator (required for People Directory connector)",
        "connector": "people_directory",
        "where_to_get": "Primary email address of a Google Workspace Super Admin or delegated admin user (e.g. admin@yourdomain.com).",
        "admin_url": "https://admin.google.com/ac/users",
        "lookup_command": "echo 'admin@<your-domain>'",
        "required_roles": ["Google Workspace Super Admin"],
        "help_center_url": "https://docs.cloud.google.com/gemini/enterprise/docs/connectors/people-directory",
    },
}


def is_workspace_actions_enabled(tfvars):
    """Return True if Google Workspace Actions are enabled globally or on any Workspace connector."""
    if not tfvars:
        return False
    if bool(tfvars.get("enable_workspace_actions", False)):
        return True
    wcfg = tfvars.get("workspace_actions_config")
    if isinstance(wcfg, dict):
        for _conn, cfg in wcfg.items():
            if isinstance(cfg, dict) and bool(cfg.get("enable_actions", False)):
                return True
    return False


def is_placeholder(val):
    """Check if value is None, empty, or an unresolved example placeholder."""
    if val is None:
        return True
    s = str(val).strip().lower()
    if not s:
        return True
    if s in PLACEHOLDER_STRINGS:
        return True
    if any(p in s for p in ["0x1xxx", "example-customer", "example.com", "example.atlassian.net", "example.slack.com"]):
        return True
    return False


def is_valid_workspace_admin_email(val):
    """Return True if val is a non-placeholder Workspace admin email containing '@'."""
    if is_placeholder(val):
        return False
    s = str(val).strip()
    if "@" not in s:
        return False
    local_part, _, domain_part = s.partition("@")
    return bool(local_part and domain_part)


def get_interactive_questions():
    """
    Return interactive_questions schema array for coding harness agents (ask_question, AskUserQuestion).
    """
    return [
        {
            "id": "planned_connectors",
            "header": "Planned Connectors",
            "question": "Which data connectors do you plan to onboard for Gemini Enterprise?",
            "type": "multi_select",
            "is_multi_select": True,
            "options": [
                {
                    "value": opt["value"],
                    "label": opt["label"],
                    "description": opt["description"],
                    "docs_url": opt["docs_url"],
                    "help_url": opt["docs_url"],
                    "doc_url": opt["docs_url"],
                }
                for opt in CONNECTOR_OPTIONS
            ],
            "default": ["workspace"],
        },
        {
            "id": "environments",
            "header": "Target Environments",
            "question": "Which GCP environments do you want to provision for this deployment?",
            "type": "multi_select",
            "is_multi_select": True,
            "options": [
                {
                    "value": "non-prod",
                    "label": "Non-Production (non-prod)",
                    "description": "Provisions a dedicated non-prod project, groups, Search Engine, and connectors",
                    "docs_url": "https://cloud.google.com/resource-manager/docs/creating-managing-projects",
                    "help_url": "https://cloud.google.com/resource-manager/docs/creating-managing-projects",
                    "doc_url": "https://cloud.google.com/resource-manager/docs/creating-managing-projects",
                },
                {
                    "value": "prod",
                    "label": "Production (prod)",
                    "description": "Provisions a dedicated prod project, groups, Search Engine, and connectors",
                    "docs_url": "https://cloud.google.com/resource-manager/docs/creating-managing-projects",
                    "help_url": "https://cloud.google.com/resource-manager/docs/creating-managing-projects",
                    "doc_url": "https://cloud.google.com/resource-manager/docs/creating-managing-projects",
                },
            ],
            "default": ["non-prod", "prod"],
        },
        {
            "id": "geap_governance_mode",
            "header": "GEAP Agent Governance",
            "question": "Do you want to enable the GEAP Agent Governance Foundation (Agent Registry, Gateway, Model Armor & Topology APIs) during onboarding, or skip it?",
            "type": "single_select",
            "is_multi_select": False,
            "options": [
                {
                    "value": opt["value"],
                    "label": opt["label"],
                    "description": opt["description"],
                    "docs_url": opt["docs_url"],
                    "help_url": opt["docs_url"],
                    "doc_url": opt["docs_url"],
                }
                for opt in GEAP_GOVERNANCE_OPTIONS
            ],
            "default": "none",
        },
        {
            "id": "enable_workspace_actions",
            "header": "Google Workspace Actions",
            "question": "Do you want to enable Google Workspace Actions (create/update Calendar events, send/reply/label Gmail, folder/copy/upload Drive files, manage Chat spaces) across the Workspace connectors?",
            "type": "single_select",
            "is_multi_select": False,
            "options": [
                {
                    "value": opt["value"],
                    "label": opt["label"],
                    "description": opt["description"],
                    "docs_url": opt["docs_url"],
                    "help_url": opt["docs_url"],
                    "doc_url": opt["docs_url"],
                }
                for opt in WORKSPACE_ACTIONS_OPTIONS
            ],
            "default": "false",
        },
        {
            "id": "admin_feature_profile",
            "header": "Admin Feature Profile",
            "question": "Do you want the Opinionated Enterprise Setup (enables Skills, Skill Sharing, Projects, Canvas, Model Selector) or the GCP Default Setup?",
            "type": "single_select",
            "is_multi_select": False,
            "options": [
                {
                    "value": opt["value"],
                    "label": opt["label"],
                    "description": opt["description"],
                    "docs_url": opt["docs_url"],
                    "help_url": opt["docs_url"],
                    "doc_url": opt["docs_url"],
                }
                for opt in ADMIN_FEATURE_PROFILE_OPTIONS
            ],
            "default": "opinionated",
        },
    ]


def audit_inputs(tfvars=None, planned_connectors=None, workdir="."):
    """
    Audit configured vs missing/placeholder variables.
    Returns dictionary with status ('ok' | 'missing_variables'), configured_variables, and missing_variables.
    """
    if tfvars is None:
        tfvars = {}
    if planned_connectors is None:
        planned_connectors = tfvars.get("planned_connectors", ["workspace"])

    configured_variables = {}
    missing_variables = []

    # 1. Foundation variables
    foundation_keys = ["customer_id", "customer_name", "company_domain", "workspace_customer_id", "billing_account"]
    for k in foundation_keys:
        meta = VARIABLE_METADATA.get(k)
        val = tfvars.get(k)
        if is_placeholder(val):
            missing_variables.append({
                "name": k,
                "description": meta["description"],
                "connector": meta["connector"],
                "where_to_get": meta["where_to_get"],
                "admin_url": meta["admin_url"],
                "lookup_command": meta["lookup_command"],
                "required_roles": meta["required_roles"],
                "required_iam_roles": meta["required_roles"],
                "help_center_url": meta["help_center_url"],
                "help_url": meta["help_center_url"],
            })
        else:
            configured_variables[k] = val

    # 2. Jira variables if planned
    if "jira" in planned_connectors:
        jira_cfg = tfvars.get("jira_config", {})
        uri = jira_cfg.get("instance_uri") or tfvars.get("jira_instance_uri")
        meta_uri = VARIABLE_METADATA["jira_instance_uri"]
        if is_placeholder(uri):
            missing_variables.append({
                "name": "jira_instance_uri",
                "description": meta_uri["description"],
                "connector": meta_uri["connector"],
                "where_to_get": meta_uri["where_to_get"],
                "admin_url": meta_uri["admin_url"],
                "lookup_command": meta_uri["lookup_command"],
                "required_roles": meta_uri["required_roles"],
                "required_iam_roles": meta_uri["required_roles"],
                "help_center_url": meta_uri["help_center_url"],
                "help_url": meta_uri["help_center_url"],
            })
        else:
            configured_variables["jira_instance_uri"] = uri

        has_jira_cred = credentials.has_connector_credentials(workdir, "jira", tfvars=tfvars)
        meta_auth = VARIABLE_METADATA["jira_auth"]
        if not has_jira_cred:
            missing_variables.append({
                "name": "jira_auth",
                "description": meta_auth["description"],
                "connector": meta_auth["connector"],
                "where_to_get": meta_auth["where_to_get"],
                "admin_url": meta_auth["admin_url"],
                "lookup_command": meta_auth["lookup_command"],
                "required_roles": meta_auth["required_roles"],
                "required_iam_roles": meta_auth["required_roles"],
                "help_center_url": meta_auth["help_center_url"],
                "help_url": meta_auth["help_center_url"],
            })
        else:
            configured_variables["jira_auth"] = "********"

    # 3. Slack variables if planned (default Google-Managed OAuth requires only workspace URI)
    if "slack" in planned_connectors:
        slack_cfg = tfvars.get("slack_config", {})
        slack_uri = slack_cfg.get("instance_uri") or tfvars.get("slack_instance_uri")
        meta_slack_uri = VARIABLE_METADATA["slack_instance_uri"]
        if is_placeholder(slack_uri):
            missing_variables.append({
                "name": "slack_instance_uri",
                "description": meta_slack_uri["description"],
                "connector": meta_slack_uri["connector"],
                "where_to_get": meta_slack_uri["where_to_get"],
                "admin_url": meta_slack_uri["admin_url"],
                "lookup_command": meta_slack_uri["lookup_command"],
                "required_roles": meta_slack_uri["required_roles"],
                "required_iam_roles": meta_slack_uri["required_roles"],
                "help_center_url": meta_slack_uri["help_center_url"],
                "help_url": meta_slack_uri["help_center_url"],
            })
        else:
            configured_variables["slack_instance_uri"] = slack_uri

    # 4. HubSpot variables if planned
    if "hubspot" in planned_connectors:
        hs_auth_type = str(tfvars.get("hubspot_auth_type", "SERVICE_KEY")).strip().upper()
        has_hubspot_cred = credentials.has_connector_credentials(workdir, "hubspot", tfvars=tfvars)
        meta_hs_auth = VARIABLE_METADATA["hubspot_auth"]
        if has_hubspot_cred:
            configured_variables["hubspot_auth"] = "********"
        elif hs_auth_type in ("OAUTH", "OAUTH2"):
            configured_variables["hubspot_auth"] = "Google-Managed OAuth (UI Authorize)"
        else:
            missing_variables.append({
                "name": "hubspot_auth",
                "description": meta_hs_auth["description"],
                "connector": meta_hs_auth["connector"],
                "where_to_get": meta_hs_auth["where_to_get"],
                "admin_url": meta_hs_auth["admin_url"],
                "lookup_command": meta_hs_auth["lookup_command"],
                "required_roles": meta_hs_auth["required_roles"],
                "required_iam_roles": meta_hs_auth["required_roles"],
                "help_center_url": meta_hs_auth["help_center_url"],
                "help_url": meta_hs_auth["help_center_url"],
            })

    # 5. People Directory variables if planned
    if "people_directory" in planned_connectors:
        admin_email = tfvars.get("workspace_admin_email")
        meta_admin = VARIABLE_METADATA["workspace_admin_email"]
        if not is_valid_workspace_admin_email(admin_email):
            missing_variables.append({
                "name": "workspace_admin_email",
                "description": meta_admin["description"],
                "connector": meta_admin["connector"],
                "where_to_get": meta_admin["where_to_get"],
                "admin_url": meta_admin["admin_url"],
                "lookup_command": meta_admin["lookup_command"],
                "required_roles": meta_admin["required_roles"],
                "required_iam_roles": meta_admin["required_roles"],
                "help_center_url": meta_admin["help_center_url"],
                "help_url": meta_admin["help_center_url"],
            })
        else:
            configured_variables["workspace_admin_email"] = str(admin_email).strip()

    # 6. Workspace Actions OAuth variables if workspace actions enabled
    if is_workspace_actions_enabled(tfvars):
        has_ws_oauth = credentials.has_connector_credentials(workdir, "workspace", tfvars=tfvars)
        meta_ws_oauth = VARIABLE_METADATA["workspace_oauth"]
        if not has_ws_oauth:
            missing_variables.append({
                "name": "workspace_oauth",
                "description": meta_ws_oauth["description"],
                "connector": meta_ws_oauth["connector"],
                "where_to_get": meta_ws_oauth["where_to_get"],
                "admin_url": meta_ws_oauth["admin_url"],
                "lookup_command": meta_ws_oauth["lookup_command"],
                "required_roles": meta_ws_oauth["required_roles"],
                "required_iam_roles": meta_ws_oauth["required_roles"],
                "help_center_url": meta_ws_oauth["help_center_url"],
                "help_url": meta_ws_oauth["help_center_url"],
            })
        else:
            configured_variables["workspace_oauth"] = "********"

    # Add other configured variables from tfvars
    missing_names = {m["name"] for m in missing_variables}
    for k, v in tfvars.items():
        if k not in configured_variables and k not in missing_names and not is_placeholder(v):
            if k not in ["jira_config", "confluence_config", "slack_config", "people_directory_config", "hubspot_config", "workspace_actions_config", "extra_data_store_ids"]:
                configured_variables[k] = v

    gov_mode = str(tfvars.get("geap_governance_mode", "none")).strip().lower() or "none"
    if gov_mode not in ("none", "foundation"):
        missing_variables.append({
            "name": "geap_governance_mode",
            "description": "Optional GEAP Agent Governance posture ('none' or 'foundation')",
            "connector": "foundation",
            "where_to_get": "Choose 'foundation' to enable Agent Registry, Gateway, Model Armor & Topology APIs + Admin IAM, or 'none' to skip.",
            "admin_url": "https://console.cloud.google.com/agent-registry",
            "lookup_command": "echo 'foundation'",
            "required_roles": ["roles/serviceusage.serviceUsageAdmin", "roles/resourcemanager.projectIamAdmin"],
            "required_iam_roles": ["roles/serviceusage.serviceUsageAdmin", "roles/resourcemanager.projectIamAdmin"],
            "help_center_url": "https://docs.cloud.google.com/agent-registry/overview",
            "help_url": "https://docs.cloud.google.com/agent-registry/overview",
        })
    else:
        configured_variables["geap_governance_mode"] = gov_mode

    for k in ("environments", "project_id_prefix", "folder_id", "billing_project"):
        if k in tfvars and k not in configured_variables:
            configured_variables[k] = tfvars[k]

    warnings = []
    if not tfvars.get("billing_project") and not tfvars.get("sa_email"):
        warnings.append(
            "billing_project is unset (null); local user ADC may fail with 403 quota-project errors "
            "on Cloud Identity and Discovery Engine APIs. Set billing_project to an existing GCP project ID."
        )
    if is_placeholder(tfvars.get("workspace_admin_email")):
        warnings.append(
            "workspace_admin_email is still a placeholder; set it to a real Workspace Super Admin email."
        )

    status = "ok" if not missing_variables else "missing_variables"
    return {
        "status": status,
        "configured_variables": configured_variables,
        "missing_variables": missing_variables,
        "warnings": warnings,
        "planned_connectors": planned_connectors,
        "geap_governance_mode": gov_mode if gov_mode in ("none", "foundation") else "none",
    }


def print_boxed_help(topic=None):
    """Render formatted boxed 'Where to find this' guide with Help Center URLs and console links."""
    width = 78
    print()
    print("┌" + "─" * (width - 2) + "┐")
    print("│ " + "WHERE TO FIND THIS — Gemini Enterprise Help Center & Credentials".center(width - 4) + " │")
    print("├" + "─" * (width - 2) + "┤")
    print("│ 1. Google Workspace (Gmail, Calendar, Drive, Chat)                         │")
    print("│    • Help Center: https://docs.cloud.google.com/gemini/enterprise/docs/    │")
    print("│      connectors/drive                                                      │")
    print("│    • Workspace Admin Console: https://admin.google.com/ac/owl/             │")
    print("│      domainwidedelegation                                                  │")
    print("│    • Required IAM: Google Workspace Super Admin                            │")
    print("│                                                                            │")
    print("│ 2. Atlassian Jira Cloud                                                    │")
    print("│    • Help Center: https://docs.cloud.google.com/gemini/enterprise/docs/    │")
    print("│      connectors/jira-cloud                                                 │")
    print("│    • Developer Console: https://developer.atlassian.com/console/myapps/   │")
    print("│    • Lookup Cloud ID: curl -s https://<site>.atlassian.net/_edge/          │")
    print("│      tenant_info | jq -r .cloudId                                          │")
    print("│    • Required Auth: OAuth 2.0 (3LO) App with read:jira-work scopes         │")
    print("│                                                                            │")
    print("│ 3. Slack Enterprise                                                        │")
    print("│    • Help Center: https://docs.cloud.google.com/gemini/enterprise/docs/    │")
    print("│      connectors/slack                                                      │")
    print("│    • Slack Apps Console: https://api.slack.com/apps                        │")
    print("│    • Default Auth: Google-Managed OAuth 2.0 (v3 Federated + MCP Actions)   │")
    print("│                                                                            │")
    print("│ 4. HubSpot CRM                                                             │")
    print("│    • Help Center: https://docs.cloud.google.com/gemini/enterprise/docs/    │")
    print("│      connectors/hubspot                                                    │")
    print("│    • HubSpot Console: https://app.hubspot.com                              │")
    print("│    • Required Auth: Service Key (pat-ap1-...)                              │")
    print("│                                                                            │")
    print("│ 5. Google Workspace People Directory                                       │")
    print("│    • Guide: https://developers.google.com/admin-sdk/directory/v1/guides    │")
    print("│    • Workspace Admin: https://admin.google.com/ac/owl/domainwidedelegation │")
    print("│    • Required Scopes: Directory API user.readonly, orgunit.readonly        │")
    print("│                                                                            │")
    print("│ 6. Google Cloud Core Parameters                                            │")
    print("│    • Billing Account ID: https://console.cloud.google.com/billing           │")
    print("│      (Lookup command: gcloud billing accounts list)                        │")
    print("│    • Workspace Customer ID: https://admin.google.com/ac/accountsettings     │")
    print("│      (Account settings > Profile > Customer ID, e.g. C01234567)            │")
    print("│                                                                            │")
    print("│ 6. Optional GEAP Agent Governance Foundation (Mode 2: 'foundation')        │")
    print("│    • Agent Registry Docs: https://docs.cloud.google.com/agent-registry/    │")
    print("│      overview                                                              │")
    print("│    • Enables 16 GEAP APIs, 4 P4SAs & Admin Group IAM (0 agents required)   │")
    print("└" + "─" * (width - 2) + "┘")
    print()


def fallback_combo_box(prompt_title, options, default_values=None):
    """
    Numbered fallback selection for non-TTY streams or environments without termios.
    """
    if default_values is None:
        default_values = ["workspace"]
    print(f"\n{prompt_title}")
    for idx, opt in enumerate(options, 1):
        is_def = opt["value"] in default_values
        mark = " [default: YES]" if is_def else ""
        print(f"  [{idx}] {opt['label']}{mark}")
        print(f"      {opt['description']}")
    print()
    print("Type numbers to toggle (e.g. '1', '1,2'), '?' for help, or Enter to accept default:")

    while True:
        sys.stdout.write("Selection [default: 1]: ")
        sys.stdout.flush()
        line = sys.stdin.readline()
        if not line:
            print()
            return list(default_values)
        line = line.strip()
        if not line:
            return list(default_values)
        if line == "?":
            print_boxed_help()
            print("Type numbers to toggle (e.g. '1', '1,2'), '?' for help, or Enter to accept default:")
            continue

        tokens = [t.strip().lower() for t in re.split(r'[, ]+', line) if t.strip()]
        selected = []
        for t in tokens:
            if t.isdigit():
                idx = int(t) - 1
                if 0 <= idx < len(options):
                    val = options[idx]["value"]
                    if val not in selected:
                        selected.append(val)
            else:
                for opt in options:
                    if t == opt["value"].lower() or t in opt["label"].lower():
                        if opt["value"] not in selected:
                            selected.append(opt["value"])
        if selected:
            return selected
        print("Invalid selection. Please enter numbers matching options above, or '?' for help.")


class RawTerminal:
    """Context manager for POSIX raw/cbreak terminal mode."""

    def __init__(self, stream=None):
        self.stream = stream or sys.stdin
        self.fd = None
        self.old_settings = None

    def __enter__(self):
        if TERMIOS_AVAILABLE and hasattr(self.stream, "fileno") and self.stream.isatty():
            try:
                self.fd = self.stream.fileno()
                self.old_settings = termios.tcgetattr(self.fd)
                tty.setcbreak(self.fd)
            except Exception:
                self.fd = None
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.fd is not None and self.old_settings is not None:
            try:
                termios.tcsetattr(self.fd, termios.TCSADRAIN, self.old_settings)
            except Exception:
                pass


def read_terminal_key(stream=None):
    """Read a single keypress or escape sequence from terminal stream."""
    s = stream or sys.stdin
    ch = s.read(1)
    if ch == "\x1b":
        if select.select([s], [], [], 0.05)[0]:
            ch2 = s.read(1)
            if ch2 == "[":
                ch3 = s.read(1)
                if ch3 == "A":
                    return "UP"
                elif ch3 == "B":
                    return "DOWN"
                elif ch3 == "C":
                    return "RIGHT"
                elif ch3 == "D":
                    return "LEFT"
            return "ESC"
        return "ESC"
    elif ch in ("\r", "\n"):
        return "ENTER"
    elif ch == " ":
        return "SPACE"
    elif ch == "?":
        return "?"
    elif ch in ("q", "Q"):
        return "QUIT"
    elif ch == "\x03":
        raise KeyboardInterrupt
    return ch


def interactive_combo_box(prompt_title, options, default_values=None):
    """
    Render ANSI arrow-key ([↑/↓]) and spacebar ([Space]) multi-select combo-box ([✓] / [ ]).
    Falls back gracefully if raw terminal is unavailable.
    """
    if not (TERMIOS_AVAILABLE and sys.stdin.isatty() and sys.stdout.isatty()):
        return fallback_combo_box(prompt_title, options, default_values)

    selected = set(default_values or ["workspace"])
    cursor = 0
    show_help = False
    last_line_count = 0

    def render():
        nonlocal last_line_count
        lines = []
        if last_line_count > 0:
            for _ in range(last_line_count):
                sys.stdout.write("\033[F\033[K")

        lines.append(f"\n{prompt_title}")
        for i, opt in enumerate(options):
            val = opt["value"]
            is_sel = val in selected
            is_cur = (i == cursor)
            check = "[✓]" if is_sel else "[ ]"
            pointer = "❯ " if is_cur else "  "
            lines.append(f" {pointer}{check} {opt['label']}")
            lines.append(f"      {opt['description']}")
        lines.append("")
        lines.append(" [↑/↓] Navigate   [Space] Toggle   [?] Help Guide   [Enter] Confirm")

        if show_help:
            lines.append("┌" + "─" * 76 + "┐")
            lines.append("│ WHERE TO FIND THIS — Gemini Enterprise Help Center & Credentials".center(78) + "│")
            lines.append("├" + "─" * 76 + "┤")
            lines.append("│ • Workspace:  https://docs.cloud.google.com/gemini/enterprise/docs/connectors/drive      │")
            lines.append("│ • Jira:       https://docs.cloud.google.com/gemini/enterprise/docs/connectors/jira-cloud │")
            lines.append("│ • Confluence: https://docs.cloud.google.com/gemini/enterprise/docs/connectors/confluence-cloud │")
            lines.append("│ • Slack:      https://docs.cloud.google.com/gemini/enterprise/docs/connectors/slack      │")
            lines.append("│ • HubSpot:    https://docs.cloud.google.com/gemini/enterprise/docs/connectors/hubspot    │")
            lines.append("│ • Directory:  https://developers.google.com/admin-sdk/directory/v1/guides                │")
            lines.append("└" + "─" * 76 + "┘")

        output_str = "\n".join(lines) + "\n"
        sys.stdout.write(output_str)
        sys.stdout.flush()
        last_line_count = len(lines) + 1

    try:
        with RawTerminal():
            render()
            while True:
                key = read_terminal_key()
                if key in ("UP", "k"):
                    cursor = (cursor - 1) % len(options)
                    render()
                elif key in ("DOWN", "j"):
                    cursor = (cursor + 1) % len(options)
                    render()
                elif key == "SPACE":
                    val = options[cursor]["value"]
                    if val in selected:
                        selected.remove(val)
                    else:
                        selected.add(val)
                    render()
                elif key == "?":
                    show_help = not show_help
                    render()
                elif key == "ENTER":
                    break
                elif key == "QUIT":
                    break
    except Exception:
        return fallback_combo_box(prompt_title, options, default_values)

    return [opt["value"] for opt in options if opt["value"] in selected]


def fallback_single_select(prompt_title, options, default_value="none"):
    """
    Numbered single-select fallback for non-TTY streams or environments without termios.
    """
    default_idx = 1
    for idx, opt in enumerate(options, 1):
        if opt["value"] == default_value:
            default_idx = idx
            break

    print(f"\n{prompt_title}")
    for idx, opt in enumerate(options, 1):
        is_def = opt["value"] == default_value
        mark = " [default: YES]" if is_def else ""
        print(f"  [{idx}] {opt['label']}{mark}")
        print(f"      {opt['description']}")
    print()
    print(f"Type 1-{len(options)} (or 'none'/'foundation'), '?' for help, or Enter to accept default:")

    while True:
        sys.stdout.write(f"Selection [default: {default_idx}]: ")
        sys.stdout.flush()
        line = sys.stdin.readline()
        if not line:
            print()
            return default_value
        line = line.strip()
        if not line:
            return default_value
        if line == "?":
            print_boxed_help()
            print(f"Type 1-{len(options)} (or 'none'/'foundation'), '?' for help, or Enter to accept default:")
            continue

        token = line.lower()
        if token.isdigit():
            idx = int(token) - 1
            if 0 <= idx < len(options):
                return options[idx]["value"]
        else:
            if token in ("skip", "no", "false"):
                for opt in options:
                    if opt["value"] in ("none", "false"):
                        return opt["value"]
                return "none"
            if token in ("enable", "yes", "true"):
                for opt in options:
                    if opt["value"] in ("foundation", "true"):
                        return opt["value"]
                return "foundation"
            for opt in options:
                if token == opt["value"].lower() or token in opt["label"].lower():
                    return opt["value"]
        print("Invalid selection. Please enter a number matching an option above, or '?' for help.")


def interactive_single_select(prompt_title, options, default_value="none"):
    """
    Render ANSI arrow-key ([↑/↓]) radio-button single-select UI ((●) / ( )).
    Falls back gracefully if raw terminal is unavailable.
    """
    if not (TERMIOS_AVAILABLE and sys.stdin.isatty() and sys.stdout.isatty()):
        return fallback_single_select(prompt_title, options, default_value)

    cursor = 0
    for i, opt in enumerate(options):
        if opt["value"] == default_value:
            cursor = i
            break
    selected_val = options[cursor]["value"]
    show_help = False
    last_line_count = 0

    def render():
        nonlocal last_line_count
        lines = []
        if last_line_count > 0:
            for _ in range(last_line_count):
                sys.stdout.write("\033[F\033[K")

        lines.append(f"\n{prompt_title}")
        for i, opt in enumerate(options):
            val = opt["value"]
            is_sel = (val == selected_val)
            is_cur = (i == cursor)
            radio = "(●)" if is_sel else "( )"
            pointer = "❯ " if is_cur else "  "
            lines.append(f" {pointer}{radio} {opt['label']}")
            lines.append(f"      {opt['description']}")
        lines.append("")
        lines.append(" [↑/↓] Navigate   [Space] Select   [?] Help Guide   [Enter] Confirm")

        if show_help:
            lines.append("┌" + "─" * 76 + "┐")
            lines.append("│ GEAP AGENT GOVERNANCE — Mode 1 ('none') vs Mode 2 ('foundation')".center(78) + "│")
            lines.append("├" + "─" * 76 + "┤")
            lines.append("│ • Mode 1 ('none'):       Gemini Enterprise Search, Assistant & Connectors │")
            lines.append("│ • Mode 2 ('foundation'): Enables Agent Registry, Agent Identity, Gateway, │")
            lines.append("│                          Model Armor & Topology APIs + Admin Group IAM    │")
            lines.append("│ • Docs: https://docs.cloud.google.com/agent-registry/overview             │")
            lines.append("└" + "─" * 76 + "┘")

        output_str = "\n".join(lines) + "\n"
        sys.stdout.write(output_str)
        sys.stdout.flush()
        last_line_count = len(lines) + 1

    try:
        with RawTerminal():
            render()
            while True:
                key = read_terminal_key()
                if key in ("UP", "k"):
                    cursor = (cursor - 1) % len(options)
                    selected_val = options[cursor]["value"]
                    render()
                elif key in ("DOWN", "j"):
                    cursor = (cursor + 1) % len(options)
                    selected_val = options[cursor]["value"]
                    render()
                elif key == "SPACE":
                    selected_val = options[cursor]["value"]
                    render()
                elif key == "?":
                    show_help = not show_help
                    render()
                elif key == "ENTER":
                    selected_val = options[cursor]["value"]
                    break
                elif key == "QUIT":
                    break
    except Exception:
        return fallback_single_select(prompt_title, options, default_value)

    return selected_val


def print_human_audit(stage, planned_connectors, audit_data):
    """Print human-readable variable audit status table."""
    gov_mode = audit_data.get("geap_governance_mode", "none")
    gov_label = "foundation (Enabled — Underlying APIs, P4SAs & Admin IAM)" if gov_mode == "foundation" else "none (Skipped — Gemini Enterprise Only)"
    print("=" * 80)
    print("GEMINI PRISM — INPUT VARIABLE & CONNECTOR AUDIT")
    print("=" * 80)
    print(f"Stage              : {stage}")
    print(f"Planned Connectors : {', '.join(planned_connectors)}")
    print(f"GEAP Governance    : {gov_label}")
    status_str = "OK — All required variables are configured!" if audit_data["status"] == "ok" else f"MISSING VARIABLES ({len(audit_data['missing_variables'])} missing / placeholder)"
    print(f"Audit Status       : {status_str}")
    print()

    cfg = audit_data["configured_variables"]
    if cfg:
        print(f"Configured Variables ({len(cfg)}):")
        for k in sorted(cfg.keys()):
            val = str(cfg[k])
            if len(val) > 40:
                val = val[:37] + "..."
            print(f"  • {k:30} = {val}")
        print()

    warnings = audit_data.get("warnings") or []
    if warnings:
        print(f"Warnings ({len(warnings)}):")
        for w in warnings:
            print(f"  [!] {w}")
        print()

    missing = audit_data["missing_variables"]
    if missing:
        print(f"Missing / Placeholder Variables ({len(missing)}):")
        print("-" * 80)
        for i, item in enumerate(missing, 1):
            print(f"{i}. {item['name']} ({item['connector']})")
            print(f"   Description : {item['description']}")
            print(f"   Where to get: {item['where_to_get']}")
            print(f"   Admin URL   : {item['admin_url']}")
            print(f"   Lookup CMD  : {item['lookup_command']}")
            print(f"   IAM Roles   : {', '.join(item['required_roles'])}")
            print(f"   Help Center : {item['help_center_url']}")
            print("-" * 80)
        print()
        print("[ACTION REQUIRED] Complete the missing variables above.")
        print("Run 'python3 scripts/configure.py' for interactive setup,")
        print("or apply via 'python3 scripts/configure.py --apply-json <json>'.")
    else:
        print("[SUCCESS] All required variables for planned connectors are configured.")


def enable_connectors(workdir=".", state_path=None, tfvars_path=None, json_output=False):
    """
    Stage 2 Enablement Helper:
    Verifies that all prerequisites and credentials for planned_connectors are satisfied,
    then flips enable_* = true in terraform.tfvars.
    """
    actual_tfvars = _prism_config.resolve_config_path(workdir, tfvars_path)
    if not os.path.exists(actual_tfvars):
        msg = f"Configuration file not found: {actual_tfvars}. Run 'python3 scripts/configure.py' first."
        if json_output:
            print(json.dumps({"status": "error", "message": msg}, indent=2))
        else:
            print(f"[ERROR] {msg}", file=sys.stderr)
        sys.exit(1)

    tfvars = _prism_config.read_config(actual_tfvars, workdir=workdir) or {}
    planned = tfvars.get("planned_connectors", ["workspace"])

    stage = _determine_status(
        workdir=workdir,
        state_path=state_path,
        tfvars_path=actual_tfvars,
        skip_auth_check=True,
        skip_tools_check=True,
    )["phase"]
    if stage < 2:
        msg = "Stage 1 Foundation must be applied before enabling connectors. Run 'make plan-foundation && make apply-foundation'."
        if json_output:
            print(json.dumps({"status": "error", "message": msg, "stage": stage}, indent=2))
        else:
            print(f"[ERROR] Refusing enablement: {msg}", file=sys.stderr)
        sys.exit(1)

    errors = []
    if "workspace" in planned:
        if is_placeholder(tfvars.get("company_domain")):
            errors.append("Workspace prerequisite missing: 'company_domain' is not configured.")
        if is_placeholder(tfvars.get("workspace_customer_id")):
            errors.append("Workspace prerequisite missing: 'workspace_customer_id' is not configured.")

    if "jira" in planned:
        jira_cfg = tfvars.get("jira_config", {})
        uri = str(jira_cfg.get("instance_uri") or tfvars.get("jira_instance_uri") or "").strip()
        if not uri or is_placeholder(uri) or "example.atlassian.net" in uri:
            errors.append("Jira prerequisite missing: 'jira_config.instance_uri' is not configured or placeholder.")
        modes = jira_cfg.get("connector_modes", ["FEDERATED"])
        if "DATA_INGESTION" in modes or "FEDERATED" not in modes:
            errors.append("Jira prerequisite invalid: Jira connector must use FEDERATED mode (connector_modes = [\"FEDERATED\"]).")
        auth_type = str(tfvars.get("jira_auth_type", "OAUTH")).strip().upper()
        if ".atlassian.net" in uri.lower() and auth_type in ("BASIC_AUTH", "API_TOKEN"):
            errors.append("Jira prerequisite invalid: Atlassian Jira Cloud (*.atlassian.net) requires OAuth 2.0 (jira_auth_type = \"OAUTH\").")

        has_jira_cred = credentials.has_connector_credentials(workdir, "jira", tfvars=tfvars)
        if not has_jira_cred:
            errors.append("Jira prerequisite missing: Credentials not found in TF_VAR_jira_auth, .env.jira, or terraform.tfvars.")

    if "people_directory" in planned:
        if is_placeholder(tfvars.get("company_domain")) or is_placeholder(tfvars.get("workspace_customer_id")):
            errors.append("People Directory prerequisite missing: Workspace domain and customer ID must be configured.")
        if not is_valid_workspace_admin_email(tfvars.get("workspace_admin_email")):
            errors.append("People Directory prerequisite missing: 'workspace_admin_email' must be set to a valid Workspace admin email.")

    if "confluence" in planned:
        confluence_cfg = tfvars.get("confluence_config", {})
        confluence_uri = str(confluence_cfg.get("instance_uri", "")).strip()
        jira_cfg = tfvars.get("jira_config", {})
        jira_uri = str(jira_cfg.get("instance_uri", "")).strip()
        effective_uri = confluence_uri or jira_uri
        if not effective_uri or is_placeholder(effective_uri):
            errors.append("Confluence prerequisite missing: confluence_config.instance_uri (or fallback jira_config.instance_uri) must be configured.")

    if "slack" in planned:
        slack_cfg = tfvars.get("slack_config", {})
        slack_uri = str(slack_cfg.get("instance_uri") or tfvars.get("slack_instance_uri") or "").strip()
        slack_tid = str(slack_cfg.get("team_id") or tfvars.get("slack_team_id") or "").strip()
        uri_invalid = (not slack_uri or is_placeholder(slack_uri) or "example.slack.com" in slack_uri.lower())
        tid_invalid = (not slack_tid or slack_tid.upper() in ("T00000000", "E00000000"))
        if (uri_invalid and tid_invalid) or "example.slack.com" in slack_uri.lower() or slack_tid.upper() in ("T00000000", "E00000000"):
            errors.append("Slack prerequisite missing: 'slack_config.instance_uri' (and/or non-placeholder 'team_id') must be configured.")
        slack_modes = slack_cfg.get("connector_modes", ["FEDERATED"])
        if "DATA_INGESTION" in slack_modes or "FEDERATED" not in slack_modes:
            errors.append("Slack prerequisite invalid: Slack connector must use FEDERATED mode (connector_modes = [\"FEDERATED\"]).")

    if "hubspot" in planned:
        hubspot_cfg = tfvars.get("hubspot_config", {})
        hubspot_modes = hubspot_cfg.get("connector_modes", ["FEDERATED"])
        if "DATA_INGESTION" in hubspot_modes or "FEDERATED" not in hubspot_modes:
            errors.append("HubSpot prerequisite invalid: HubSpot connector must use FEDERATED mode (connector_modes = [\"FEDERATED\"]).")
        hs_auth_type = str(tfvars.get("hubspot_auth_type", "SERVICE_KEY")).strip().upper()
        has_hubspot_cred = credentials.has_connector_credentials(workdir, "hubspot", tfvars=tfvars)
        if not has_hubspot_cred and hs_auth_type not in ("OAUTH", "OAUTH2"):
            errors.append("HubSpot prerequisite missing: Service key / token credentials not found in TF_VAR_hubspot_auth, .env.hubspot, or terraform.tfvars (or set hubspot_auth_type = \"OAUTH\" for Google-Managed OAuth).")

    if errors:
        if json_output:
            print(json.dumps({"status": "prerequisites_failed", "errors": errors}, indent=2))
        else:
            print("[ERROR] Cannot enable connectors — prerequisites missing or invalid:", file=sys.stderr)
            for err in errors:
                print(f"  • {err}", file=sys.stderr)
            print("\nSee RUNBOOK.md §Stage 2 for authorization checklists.", file=sys.stderr)
        sys.exit(1)

    updates = {
        "enable_connectors": ("workspace" in planned),
        "enable_jira_connector": ("jira" in planned),
        "enable_confluence_connector": ("confluence" in planned),
        "enable_slack_connector": ("slack" in planned),
        "enable_people_directory_connector": ("people_directory" in planned),
        "enable_hubspot_connector": ("hubspot" in planned),
    }
    _prism_config.save_config_updates(actual_tfvars, updates, stage=stage, allow_enable=True, workdir=workdir)

    if json_output:
        print(json.dumps({
            "status": "enabled",
            "planned_connectors": planned,
            "enabled_flags": updates
        }, indent=2))
    else:
        print("=" * 80)
        print(f"[SUCCESS] Planned connectors enabled in {os.path.basename(actual_tfvars)}:")
        print(f"  • enable_connectors                 = {str(updates['enable_connectors']).lower()}")
        print(f"  • enable_jira_connector             = {str(updates['enable_jira_connector']).lower()}")
        print(f"  • enable_confluence_connector       = {str(updates['enable_confluence_connector']).lower()}")
        print(f"  • enable_slack_connector            = {str(updates['enable_slack_connector']).lower()}")
        print(f"  • enable_people_directory_connector = {str(updates['enable_people_directory_connector']).lower()}")
        print(f"  • enable_hubspot_connector          = {str(updates['enable_hubspot_connector']).lower()}")
        print("=" * 80)
        print("Next step: Run 'make plan-connectors && make apply-connectors' to provision resources.")
    sys.exit(0)


def resolve_workspace_oauth(tfvars=None, workdir="."):
    """Resolve Workspace 3LO OAuth client_id and client_secret from environment, .env.workspace, or tfvars."""
    for parsed in credentials.iter_connector_credentials(workdir, "workspace", tfvars=tfvars):
        if parsed.get("client_id"):
            return str(parsed.get("client_id", "")).strip(), str(parsed.get("client_secret", "")).strip()
    return "", ""


def resolve_hubspot_auth(tfvars=None, workdir="."):
    """Resolve HubSpot BYO OAuth action credentials (if any) from environment, .env.hubspot, or tfvars.
    Note: oauth_access_token belongs only in top-level connector params, never in actionConfig.actionParams."""
    base_params = {"schema": "HubSpotV3"}

    for parsed in credentials.iter_connector_credentials(workdir, "hubspot", tfvars=tfvars):
        cid = str(parsed.get("client_id", "")).strip()
        csec = str(parsed.get("client_secret", "")).strip()
        if cid:
            out = dict(base_params)
            out["auth_type"] = "OAUTH"
            out["auth_key"] = "ByoOAuth"
            out["client_id"] = cid
            if csec:
                out["client_secret"] = csec
            return out

    return base_params


def sync_workspace_actions(workdir=".", state_path=None, tfvars_path=None):
    """
    Persist actionConfig.isActionConfigured = true in Spanner for enabled Workspace and HubSpot action connectors.
    Because ActionConfig.is_action_configured is marked OUTPUT_ONLY in data_connector.proto,
    Terraform's google_discovery_engine_data_connector omits it on create/update.
    Returns (synced_count, failed_count).
    """
    actual_tfvars = _prism_config.resolve_config_path(workdir, tfvars_path)
    actual_state = state_path or os.path.join(workdir, "terraform.tfstate")
    tfvars = _prism_config.read_config(actual_tfvars, workdir=workdir) or {}

    ws_enabled = is_workspace_actions_enabled(tfvars)
    hubspot_cfg = tfvars.get("hubspot_config") if isinstance(tfvars.get("hubspot_config"), dict) else {}
    hs_enabled = bool(tfvars.get("enable_hubspot_connector")) and bool(hubspot_cfg.get("enable_actions"))

    if not ws_enabled and not hs_enabled:
        return 0, 0

    client_id, client_secret = resolve_workspace_oauth(tfvars, workdir=workdir) if ws_enabled else ("", "")
    if ws_enabled and not client_id:
        print("[WARN] Workspace Actions enabled, but OAuth client_id not found; skipping Workspace actionConfig sync.", file=sys.stderr)
        if not hs_enabled:
            return 0, 0

    hs_action_params = resolve_hubspot_auth(tfvars, workdir=workdir) if hs_enabled else {}

    if not os.path.exists(actual_state):
        return 0, 0

    try:
        with open(actual_state, "r", encoding="utf-8") as f:
            state = json.load(f)
    except Exception as e:
        print(f"[ERROR] Could not read state file {actual_state}: {e}", file=sys.stderr)
        return 0, 1

    ws_sources = {"google_calendar", "google_mail", "google_drive", "google_chat"}
    targets = []
    for resource in state.get("resources", []):
        if resource.get("type") != "google_discovery_engine_data_connector":
            continue
        for inst in resource.get("instances", []):
            if inst.get("deposed"):
                continue
            attrs = inst.get("attributes", {})
            data_source = attrs.get("data_source", "")
            modes = attrs.get("connector_modes") or []
            if "ACTIONS" not in modes:
                continue

            if data_source in ws_sources:
                if not (ws_enabled and client_id):
                    continue
                action_params = {"auth_type": "OAUTH", "client_id": client_id}
                if client_secret:
                    action_params["client_secret"] = client_secret
            elif data_source == "hubspot":
                if not hs_enabled:
                    continue
                action_params = hs_action_params
            else:
                continue

            project = attrs.get("project", "")
            location = attrs.get("location", "global")
            collection_id = attrs.get("collection_id", "")
            if not (project and collection_id):
                continue

            targets.append((project, location, collection_id, data_source, action_params))

    if not targets:
        return 0, 0

    token = os.environ.get("GOOGLE_OAUTH_ACCESS_TOKEN", "").strip()
    if not token:
        for cmd in (
            ["gcloud", "auth", "print-access-token"],
            ["gcloud", "auth", "application-default", "print-access-token"],
        ):
            try:
                res = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                if res.returncode == 0 and res.stdout.strip():
                    token = res.stdout.strip()
                    break
            except Exception:
                continue

    if not token:
        print("[ERROR] Could not obtain GCP access token for actionConfig sync.", file=sys.stderr)
        return 0, len(targets)

    api_base = os.environ.get("PRISM_DISCOVERYENGINE_BASE_URL", "").strip().rstrip("/")
    if not api_base:
        api_base = "https://discoveryengine.googleapis.com"

    raw_timeout = os.environ.get("PRISM_HTTP_TIMEOUT_SECONDS", "").strip()
    try:
        http_timeout = float(raw_timeout) if raw_timeout else 30.0
        if http_timeout <= 0:
            http_timeout = 30.0
    except ValueError:
        http_timeout = 30.0

    synced = 0
    failed = 0
    for project, location, collection_id, data_source, action_params in targets:
        url = (
            f"{api_base}/v1alpha/projects/{project}"
            f"/locations/{location}/collections/{collection_id}/dataConnector?updateMask=actionConfig"
        )
        action_cfg_payload = {
            "isActionConfigured": True,
            "createBapConnection": True,
        }
        if action_params:
            action_cfg_payload["actionParams"] = action_params

        payload = {
            "name": f"projects/{project}/locations/{location}/collections/{collection_id}/dataConnector",
            "actionConfig": action_cfg_payload,
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "X-Goog-User-Project": project,
            },
            method="PATCH",
        )
        try:
            with urllib.request.urlopen(req, timeout=http_timeout) as resp:
                resp.read()
            print(f"[SYNC] Persisted actionConfig.isActionConfigured=true for {collection_id} ({data_source}) in {project}")
            synced += 1
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")
            print(f"[ERROR] Failed to sync actionConfig for {collection_id} ({data_source}): HTTP {e.code} {err_body}", file=sys.stderr)
            failed += 1
        except Exception as e:
            print(f"[ERROR] Failed to sync actionConfig for {collection_id} ({data_source}): {e}", file=sys.stderr)
            failed += 1

    return synced, failed


def main():
    parser = argparse.ArgumentParser(
        description="Interactive Connector Onboarding Wizard & Input Variable Configuration Engine."
    )
    parser.add_argument("--init", action="store_true", help="Scaffold terraform.tfvars.json from defaults without applying or mutating GCP.")
    parser.add_argument("--check", action="store_true", help="Audit variables against planned connectors.")
    parser.add_argument("--json", action="store_true", help="Output audit or operation result in JSON format.")
    parser.add_argument("--apply-json", help="JSON string containing configuration to apply non-interactively.")
    parser.add_argument("--from-file", help="Path to a JSON file containing configuration updates to apply non-interactively.")
    parser.add_argument("--connectors", help="Comma-separated list of planned connectors (workspace,jira,confluence,slack,people_directory,hubspot).")
    parser.add_argument("--governance-mode", help="Optional GEAP Agent Governance posture: 'none' (skip) or 'foundation' (enable underlying APIs & Admin IAM).")
    parser.add_argument("--workspace-actions", help="Optional Google Workspace Actions toggle: 'true'/'enable' or 'false'/'skip'.")
    parser.add_argument("--sync-workspace-actions", action="store_true", help="Persist actionConfig.isActionConfigured=true for Workspace action connectors after Terraform apply.")
    parser.add_argument("--set", action="append", default=[], help="Set variable key=value (can be used multiple times).")
    parser.add_argument("--enable-connectors", action="store_true", help="Stage 2 helper: Validate prerequisites and flip enable_* = true.")
    parser.add_argument("--workdir", default=".", help="Root directory of Terraform configuration.")
    parser.add_argument("--customer", default=None, help="Customer deployment ID (resolves paths under deployments/<customer>/).")
    parser.add_argument("--tfvars-file", help="Path to terraform.tfvars.json or terraform.tfvars file override.")
    parser.add_argument("--import-hcl", help="Import a legacy HCL terraform.tfvars file into terraform.tfvars.json (preserving a .bak backup).")
    parser.add_argument("--state-file", help="Path to terraform.tfstate file override.")
    parser.add_argument("--non-interactive", action="store_true", help="Force non-interactive mode.")

    args = parser.parse_args()
    abs_workdir = os.path.abspath(args.workdir)
    try:
        workdir = _prism_config.resolve_deployment_dir(abs_workdir, args.customer)
    except ValueError as e:
        if args.json:
            print(json.dumps({"status": "error", "message": str(e)}, indent=2))
        else:
            print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    tfvars_path = os.path.abspath(args.tfvars_file) if args.tfvars_file else _prism_config.resolve_config_path(workdir)
    state_path = os.path.abspath(args.state_file) if args.state_file else os.path.join(workdir, "terraform.tfstate")

    # -2. Ahead-of-Time Config Scaffolding (--init)
    if args.init:
        already_exists = os.path.exists(tfvars_path)
        if not already_exists:
            os.makedirs(os.path.dirname(tfvars_path) or workdir, exist_ok=True)
            _prism_config.save_config_updates(tfvars_path, {}, stage=0, allow_enable=False, workdir=workdir)
        if args.json:
            print(json.dumps({
                "status": "exists" if already_exists else "initialized",
                "config_path": tfvars_path,
            }, indent=2))
        elif already_exists:
            print(f"[INFO] Config already exists at {tfvars_path}.")
        else:
            print(f"[SUCCESS] Initialized config template at {tfvars_path}.")
            print("Edit the file with your customer_id, customer_name, environments, project_id_prefix, folder_id, billing_account, and billing_project, then run 'make check-inputs'.")
        sys.exit(0)

    # -1. One-way Legacy HCL Importer
    if args.import_hcl:
        hcl_src = os.path.abspath(args.import_hcl)
        json_dst = os.path.abspath(args.tfvars_file) if args.tfvars_file else os.path.join(workdir, "terraform.tfvars.json")
        try:
            os.makedirs(os.path.dirname(json_dst) or workdir, exist_ok=True)
            imported = _prism_config.import_hcl_to_json(hcl_src, json_path=json_dst, backup=True)
        except Exception as e:
            if args.json:
                print(json.dumps({"status": "error", "message": str(e)}, indent=2))
            else:
                print(f"[ERROR] Failed to import {hcl_src}: {e}", file=sys.stderr)
            sys.exit(1)
        if args.json:
            print(json.dumps({
                "status": "imported",
                "source": hcl_src,
                "destination": json_dst,
                "keys": sorted(imported.keys()),
            }, indent=2))
        else:
            print(f"[SUCCESS] Imported {hcl_src} -> {json_dst} (backup saved to {hcl_src}.bak).")
        sys.exit(0)

    # 0. Post-Apply Workspace ActionConfig Sync
    if args.sync_workspace_actions:
        _synced, failed = sync_workspace_actions(workdir=workdir, state_path=state_path, tfvars_path=tfvars_path)
        sys.exit(1 if failed else 0)

    # 1. Stage 2 Enablement Helper
    if args.enable_connectors:
        enable_connectors(workdir=workdir, state_path=state_path, tfvars_path=tfvars_path, json_output=args.json)
        return

    # 2. Check / Audit Mode
    if args.check or (args.json and args.apply_json is None and not args.from_file and not args.connectors and not args.governance_mode and args.workspace_actions is None and not args.set):
        tfvars = _prism_config.read_config(tfvars_path, workdir=workdir) or {}
        planned = tfvars.get("planned_connectors", ["workspace"])
        stage = _determine_status(
            workdir=workdir,
            state_path=state_path,
            tfvars_path=tfvars_path,
            skip_auth_check=True,
            skip_tools_check=True,
        )["phase"]
        audit_data = audit_inputs(tfvars, planned, workdir=workdir)

        if args.json:
            result = {
                "status": audit_data["status"],
                "stage": stage,
                "interactive_questions": get_interactive_questions(),
                "configured_variables": audit_data["configured_variables"],
                "missing_variables": audit_data["missing_variables"],
                "warnings": audit_data.get("warnings", []),
                "planned_connectors": planned,
                "geap_governance_mode": audit_data["geap_governance_mode"],
                "enable_workspace_actions": is_workspace_actions_enabled(tfvars),
            }
            print(json.dumps(result, indent=2))
        else:
            print_human_audit(stage, planned, audit_data)

        sys.exit(0 if audit_data["status"] == "ok" else 1)

    # 3. Non-Interactive Apply Mode (--apply-json, --from-file, --connectors, --governance-mode, --workspace-actions, --set)
    updates = {}
    is_apply_mode = (args.apply_json is not None) or bool(args.from_file) or bool(args.connectors) or bool(args.governance_mode) or (args.workspace_actions is not None) or bool(args.set)
    if args.from_file:
        from_path = os.path.abspath(args.from_file)
        try:
            with open(from_path, "r", encoding="utf-8") as f:
                file_payload = json.load(f)
        except Exception as e:
            print(f"Error: Failed to load JSON from --from-file '{from_path}': {e}", file=sys.stderr)
            sys.exit(1)
        if not isinstance(file_payload, dict):
            print(f"Error: --from-file '{from_path}' must contain a JSON object", file=sys.stderr)
            sys.exit(1)
        updates.update(file_payload)
    if args.apply_json is not None:
        try:
            payload = json.loads(args.apply_json)
        except Exception as e:
            print(f"Error: Invalid JSON payload in --apply-json: {e}", file=sys.stderr)
            sys.exit(1)
        if not isinstance(payload, dict):
            print("Error: --apply-json payload must be a JSON object", file=sys.stderr)
            sys.exit(1)
        updates.update(payload)

    if args.connectors:
        selected_connectors = [c.strip() for c in args.connectors.split(",") if c.strip()]
        updates["planned_connectors"] = selected_connectors

    if args.governance_mode is not None:
        updates["geap_governance_mode"] = args.governance_mode.strip().lower()

    if args.workspace_actions is not None:
        raw_wa = args.workspace_actions.strip().lower()
        if raw_wa not in ("true", "false", "yes", "no", "enable", "enabled", "skip", "disabled", "1", "0"):
            print(f"Error: Invalid --workspace-actions '{args.workspace_actions}'. Allowed: 'true', 'false', 'enable', 'skip'", file=sys.stderr)
            sys.exit(1)
        updates["enable_workspace_actions"] = raw_wa in ("true", "yes", "enable", "enabled", "1")

    for item in args.set:
        pairs = item.split(",")
        for pair in pairs:
            if "=" in pair:
                k, v = pair.split("=", 1)
                k = k.strip()
                v = v.strip()
                if v.lower() == "true":
                    updates[k] = True
                elif v.lower() == "false":
                    updates[k] = False
                elif v.lower() == "null":
                    updates[k] = None
                elif v.isdigit():
                    updates[k] = int(v)
                else:
                    updates[k] = v

    if is_apply_mode:
        # Validate environments if specified
        if "environments" in updates:
            envs = updates["environments"]
            if not isinstance(envs, list) or not envs or not all(isinstance(e, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]*", e) for e in envs):
                print("Error: environments must be a non-empty list of lowercase alphanumeric/hyphenated strings (e.g. ['non-prod', 'prod'])", file=sys.stderr)
                sys.exit(1)

        # Validate planned_connectors if specified
        if "planned_connectors" in updates:
            planned = updates["planned_connectors"]
            if not isinstance(planned, list):
                print("Error: planned_connectors must be a list of strings", file=sys.stderr)
                sys.exit(1)
            valid_set = {"workspace", "jira", "confluence", "slack", "people_directory", "hubspot"}
            for c in planned:
                if c not in valid_set:
                    print(f"Error: Invalid connector '{c}'. Allowed: 'workspace', 'jira', 'confluence', 'slack', 'people_directory', 'hubspot'", file=sys.stderr)
                    sys.exit(1)

        if "geap_governance_mode" in updates:
            gov_mode = updates["geap_governance_mode"]
            if not isinstance(gov_mode, str) or gov_mode.strip().lower() not in {"none", "foundation"}:
                print(f"Error: Invalid geap_governance_mode '{gov_mode}'. Allowed: 'none', 'foundation'", file=sys.stderr)
                sys.exit(1)
            updates["geap_governance_mode"] = gov_mode.strip().lower()

        if "admin_feature_profile" in updates:
            prof_mode = updates["admin_feature_profile"]
            if not isinstance(prof_mode, str) or prof_mode.strip().lower() not in {"opinionated", "default"}:
                print(f"Error: Invalid admin_feature_profile '{prof_mode}'. Allowed: 'opinionated', 'default'", file=sys.stderr)
                sys.exit(1)
            updates["admin_feature_profile"] = prof_mode.strip().lower()

        if "assistant_web_grounding_type" in updates:
            wg_type = updates["assistant_web_grounding_type"]
            valid_wg_types = {
                "WEB_GROUNDING_TYPE_GOOGLE_SEARCH",
                "WEB_GROUNDING_TYPE_ENTERPRISE_WEB_SEARCH",
                "WEB_GROUNDING_TYPE_DISABLED",
            }
            if not isinstance(wg_type, str) or wg_type.strip().upper() not in valid_wg_types:
                print(
                    f"Error: Invalid assistant_web_grounding_type '{wg_type}'. Allowed: "
                    "'WEB_GROUNDING_TYPE_GOOGLE_SEARCH', 'WEB_GROUNDING_TYPE_ENTERPRISE_WEB_SEARCH', 'WEB_GROUNDING_TYPE_DISABLED'",
                    file=sys.stderr,
                )
                sys.exit(1)
            updates["assistant_web_grounding_type"] = wg_type.strip().upper()

        stage = _determine_status(
            workdir=workdir,
            state_path=state_path,
            tfvars_path=tfvars_path,
            skip_auth_check=True,
            skip_tools_check=True,
        )["phase"]
        os.makedirs(os.path.dirname(tfvars_path) or workdir, exist_ok=True)
        _prism_config.save_config_updates(tfvars_path, updates, stage=stage, allow_enable=False, workdir=workdir)

        if args.json:
            print(json.dumps({
                "status": "applied",
                "stage": stage,
                "applied_updates": updates
            }, indent=2))
        else:
            print(f"[SUCCESS] Applied configuration updates to {tfvars_path}.")
            if stage == 0:
                print("Stage 0 Safety Guard enforced: enable_* flags set to false.")
        sys.exit(0)

    # 4. Mode B: Interactive Onboarding Wizard
    stage = _determine_status(
        workdir=workdir,
        state_path=state_path,
        tfvars_path=tfvars_path,
        skip_auth_check=True,
        skip_tools_check=True,
    )["phase"]
    tfvars = _prism_config.read_config(tfvars_path, workdir=workdir) or {}
    current_planned = tfvars.get("planned_connectors", ["workspace"])
    current_gov_mode = str(tfvars.get("geap_governance_mode", "none")).strip().lower()
    if current_gov_mode not in ("none", "foundation"):
        current_gov_mode = "none"
    current_feature_profile = str(tfvars.get("admin_feature_profile", "opinionated")).strip().lower()
    if current_feature_profile not in ("opinionated", "default"):
        current_feature_profile = "opinionated"

    prompt_title = "Select planned enterprise connectors for Gemini Enterprise:"
    if args.non_interactive or not sys.stdin.isatty():
        chosen_connectors = fallback_combo_box(prompt_title, CONNECTOR_OPTIONS, current_planned)
    else:
        chosen_connectors = interactive_combo_box(prompt_title, CONNECTOR_OPTIONS, current_planned)

    gov_prompt_title = "Optional GEAP Agent Governance — enable underlying APIs & Admin IAM during onboarding or skip?"
    if args.non_interactive or not sys.stdin.isatty():
        chosen_gov_mode = fallback_single_select(gov_prompt_title, GEAP_GOVERNANCE_OPTIONS, current_gov_mode)
    else:
        chosen_gov_mode = interactive_single_select(gov_prompt_title, GEAP_GOVERNANCE_OPTIONS, current_gov_mode)

    wizard_updates = {
        "planned_connectors": chosen_connectors,
        "geap_governance_mode": chosen_gov_mode,
    }

    if "workspace" in chosen_connectors:
        current_ws_actions = "true" if is_workspace_actions_enabled(tfvars) else "false"
        ws_actions_prompt = "Google Workspace Actions — enable write actions (Gmail, Calendar, Drive & Chat) or federated search only?"
        if args.non_interactive or not sys.stdin.isatty():
            chosen_ws_actions_str = fallback_single_select(ws_actions_prompt, WORKSPACE_ACTIONS_OPTIONS, current_ws_actions)
        else:
            chosen_ws_actions_str = interactive_single_select(ws_actions_prompt, WORKSPACE_ACTIONS_OPTIONS, current_ws_actions)
        wizard_updates["enable_workspace_actions"] = (chosen_ws_actions_str == "true")

    if "hubspot" in chosen_connectors:
        hs_cfg = tfvars.get("hubspot_config") if isinstance(tfvars.get("hubspot_config"), dict) else {}
        current_hs_actions = "true" if bool(hs_cfg.get("enable_actions", False)) else "false"
        hs_actions_prompt = "HubSpot CRM Actions — enable CRM write actions (contacts, companies, deals & tickets) or federated search only?"
        if args.non_interactive or not sys.stdin.isatty():
            chosen_hs_actions_str = fallback_single_select(hs_actions_prompt, HUBSPOT_ACTIONS_OPTIONS, current_hs_actions)
        else:
            chosen_hs_actions_str = interactive_single_select(hs_actions_prompt, HUBSPOT_ACTIONS_OPTIONS, current_hs_actions)
        wizard_updates["hubspot_enable_actions"] = (chosen_hs_actions_str == "true")

    # If Jira is planned, prompt for site URI if missing/placeholder
    if "jira" in chosen_connectors:
        existing_uri = tfvars.get("jira_config", {}).get("instance_uri") or tfvars.get("jira_instance_uri") or ""
        if is_placeholder(existing_uri) and sys.stdin.isatty():
            print("\nJira Cloud Onboarding:")
            print("Enter Atlassian Jira site URL (e.g. https://your-site.atlassian.net), '?' for help, or Enter to skip:")
            sys.stdout.write("Jira site URL: ")
            sys.stdout.flush()
            line = sys.stdin.readline().strip()
            if line == "?":
                print_boxed_help()
                sys.stdout.write("Jira site URL: ")
                sys.stdout.flush()
                line = sys.stdin.readline().strip()
            if line and not is_placeholder(line):
                wizard_updates["jira_instance_uri"] = line

    # If Slack is planned, prompt for workspace URI if missing/placeholder
    if "slack" in chosen_connectors:
        existing_slack_uri = tfvars.get("slack_config", {}).get("instance_uri") or tfvars.get("slack_instance_uri") or ""
        if is_placeholder(existing_slack_uri) and sys.stdin.isatty():
            print("\nSlack Enterprise Onboarding:")
            print("Enter Slack workspace URL (e.g. https://your-workspace.slack.com), '?' for help, or Enter to skip:")
            sys.stdout.write("Slack workspace URL: ")
            sys.stdout.flush()
            line = sys.stdin.readline().strip()
            if line == "?":
                print_boxed_help()
                sys.stdout.write("Slack workspace URL: ")
                sys.stdout.flush()
                line = sys.stdin.readline().strip()
            if line and not is_placeholder(line):
                wizard_updates["slack_instance_uri"] = line

    prof_prompt_title = "Admin Feature Profile — Opinionated Enterprise Setup (Skills, Skill Sharing, Projects, Canvas) or GCP Default?"
    if args.non_interactive or not sys.stdin.isatty():
        chosen_feature_profile = fallback_single_select(prof_prompt_title, ADMIN_FEATURE_PROFILE_OPTIONS, current_feature_profile)
    else:
        chosen_feature_profile = interactive_single_select(prof_prompt_title, ADMIN_FEATURE_PROFILE_OPTIONS, current_feature_profile)
    wizard_updates["admin_feature_profile"] = chosen_feature_profile

    os.makedirs(os.path.dirname(tfvars_path) or workdir, exist_ok=True)
    _prism_config.save_config_updates(tfvars_path, wizard_updates, stage=stage, allow_enable=False, workdir=workdir)

    print()
    print("=" * 80)
    print(f"[SUCCESS] Configuration saved to {tfvars_path}:")
    print(f"  • planned_connectors                = {json.dumps(chosen_connectors)}")
    print(f"  • admin_feature_profile             = \"{chosen_feature_profile}\"")
    print(f"  • geap_governance_mode              = \"{chosen_gov_mode}\"")
    print(f"  • enable_connectors                 = false (Stage 0 safety)")
    print(f"  • enable_jira_connector             = false (Stage 0 safety)")
    print(f"  • enable_confluence_connector       = false (Stage 0 safety)")
    print(f"  • enable_slack_connector            = false (Stage 0 safety)")
    print(f"  • enable_people_directory_connector = false (Stage 0 safety)")
    print(f"  • enable_hubspot_connector          = false (Stage 0 safety)")
    print("=" * 80)

    updated_tfvars = _prism_config.read_config(tfvars_path, workdir=workdir) or {}
    audit_data = audit_inputs(updated_tfvars, chosen_connectors, workdir=workdir)
    print_human_audit(stage, chosen_connectors, audit_data)
    sys.exit(0)


if __name__ == "__main__":
    main()

