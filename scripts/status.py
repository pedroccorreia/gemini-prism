#!/usr/bin/env python3
"""
Deployment Status & Phase Detection Engine.
Derives the current live phase of Gemini Enterprise customer provisioning,
identifies blockers, determines next action, and outputs machine-readable JSON or human tables.

Exit Code Contract:
  0 = Next action is automatable by an agent.
  2 = Human gate reached (e.g. Domain-Wide Delegation, Subscription creation).
  1 = Blocked / Error (missing tools, authentication, missing tfvars, state mismatch).
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys

try:
    from scripts import credentials
except ImportError:
    import credentials


PHASES = {
    0: "preflight_inputs",
    1: "foundation_apply",
    2: "dwd_authorization",
    3: "connectors_and_engines_apply",
    4: "license_distribution",
    5: "verification",
}

PLACEHOLDER_STRINGS = {
    "example-customer",
    "example customer",
    "example.com",
    "c01234567",
    "0x1xxx-xxxxxx-xxxxxx",
    "00000000-0000-0000-0000-000000000000",
}


def _parse_flat_map(raw_map):
    """Parse a flat HCL map body into a Python dict."""
    inner = {}
    for mk, raw_items in re.findall(r'"?([a-zA-Z0-9_-]+)"?\s*=\s*\[(.*?)\]', raw_map, re.DOTALL):
        inner[mk] = re.findall(r'["\']([^"\']*)["\']', raw_items)
    raw_map_clean = re.sub(r'"?([a-zA-Z0-9_-]+)"?\s*=\s*\[.*?\]', '', raw_map, flags=re.DOTALL)
    for mk, mv in re.findall(r'"?([a-zA-Z0-9_-]+)"?\s*=\s*"([^"]*)"', raw_map_clean):
        if mk not in inner:
            inner[mk] = mv
    for mk, mv in re.findall(r'"?([a-zA-Z0-9_-]+)"?\s*=\s*([a-zA-Z0-9_./:-]+)\b', raw_map_clean):
        if mk not in inner:
            if mv.lower() == "true":
                inner[mk] = True
            elif mv.lower() == "false":
                inner[mk] = False
            elif mv.lower() == "null":
                inner[mk] = None
            elif mv.isdigit():
                inner[mk] = int(mv)
            else:
                inner[mk] = mv
    return inner


def _extract_balanced_blocks(text):
    """Extract top-level `key = { ... }` blocks using balanced brace counting."""
    blocks = []
    spans = []
    pattern = re.compile(r'^[ \t]*([a-zA-Z0-9_-]+)[ \t]*=[ \t]*\{', re.MULTILINE)
    pos = 0
    while pos < len(text):
        m = pattern.search(text, pos)
        if not m:
            break
        key = m.group(1)
        brace_start = m.end() - 1
        depth = 0
        i = brace_start
        in_str = False
        while i < len(text):
            ch = text[i]
            if ch == '"' and (i == 0 or text[i - 1] != '\\'):
                in_str = not in_str
            elif not in_str:
                if ch == '{':
                    depth += 1
                elif ch == '}':
                    depth -= 1
                    if depth == 0:
                        break
            i += 1
        if depth == 0 and i < len(text):
            blocks.append((key, text[brace_start + 1:i]))
            spans.append((m.start(), i + 1))
            pos = i + 1
        else:
            pos = m.end()

    # Build text without the extracted blocks
    if not spans:
        return blocks, text
    parts = []
    last = 0
    for s, e in spans:
        parts.append(text[last:s])
        last = e
    parts.append(text[last:])
    return blocks, "".join(parts)


def parse_tfvars(tfvars_path):
    """
    Lightweight, robust parser for terraform.tfvars without external dependencies.
    Extracts string, boolean, list, and map (including nested map-of-objects) values.
    """
    if not os.path.exists(tfvars_path):
        return None

    data = {}
    with open(tfvars_path, "r", encoding="utf-8") as f:
        content = f.read()

    # Remove single-line comments (# or //)
    lines = []
    for line in content.splitlines():
        line = re.sub(r'(?<!:)\/\/.*$', '', line)
        line = re.sub(r'#.*$', '', line)
        lines.append(line)
    clean_text = "\n".join(lines)

    # Extract top-level maps using balanced brace matching
    map_blocks, text_without_maps = _extract_balanced_blocks(clean_text)
    for k, raw_map in map_blocks:
        # Strip inline empty maps (e.g. extra_params = {}) before checking for nested sub-maps
        raw_map_no_empty = re.sub(r'([a-zA-Z0-9_-]+)\s*=\s*\{\s*\}', '', raw_map)
        sub_blocks, remainder = _extract_balanced_blocks(raw_map_no_empty)
        if sub_blocks:
            nested = _parse_flat_map(remainder)
            for sk, sraw in sub_blocks:
                nested[sk] = _parse_flat_map(sraw)
            data[k] = nested
        else:
            data[k] = _parse_flat_map(raw_map_no_empty)

    # Match simple key = "value"
    str_matches = re.findall(r'^\s*([a-zA-Z0-9_-]+)\s*=\s*"([^"]*)"', text_without_maps, re.MULTILINE)
    for k, v in str_matches:
        data[k] = v

    # Match booleans
    bool_matches = re.findall(r'^\s*([a-zA-Z0-9_-]+)\s*=\s*(true|false)\b', text_without_maps, re.MULTILINE)
    for k, v in bool_matches:
        data[k] = (v.lower() == "true")

    # Match simple lists of strings: key = ["a", "b"]
    list_matches = re.findall(r'^\s*([a-zA-Z0-9_-]+)\s*=\s*\[(.*?)\]', text_without_maps, re.MULTILINE | re.DOTALL)
    for k, raw_items in list_matches:
        items = re.findall(r'"([^"]*)"', raw_items)
        data[k] = items

    return data


def parse_state(state_path):
    """Parse local terraform.tfstate if it exists."""
    if not os.path.exists(state_path):
        return None
    try:
        with open(state_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            if not isinstance(data, dict):
                return {"_error": f"expected JSON object, got {type(data).__name__}"}
            return data
    except Exception as e:
        return {"_error": str(e)}


def check_cli_tools():
    """Verify required CLI tools are installed."""
    tools = ["terraform", "gcloud", "python3"]
    missing = [tool for tool in tools if shutil.which(tool) is None]
    return missing


def check_identity(skip_auth_check=False):
    """Verify active Google Cloud identity / ADC exists."""
    if skip_auth_check:
        return True, "auth_skipped"

    # Check ADC
    adc_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if not adc_path:
        default_adc = os.path.expanduser("~/.config/gcloud/application_default_credentials.json")
        if os.path.exists(default_adc):
            adc_path = default_adc

    # Attempt gcloud auth print-access-token with short timeout
    try:
        proc = subprocess.run(
            ["gcloud", "auth", "print-access-token"],
            capture_output=True,
            text=True,
            timeout=5
        )
        if proc.returncode == 0 and proc.stdout.strip():
            account = subprocess.run(
                ["gcloud", "config", "get-value", "account"],
                capture_output=True,
                text=True,
                timeout=5
            ).stdout.strip()
            return True, account or "active_token"
    except Exception:
        pass

    if adc_path and os.path.exists(adc_path):
        return True, "application_default_credentials"

    return False, None


def _enrich_stage0_interactive(status_dict):
    """Include interactive_questions in Stage 0 status payload."""
    if status_dict.get("phase") == 0 and "interactive_questions" not in status_dict:
        try:
            from scripts.configure import get_interactive_questions
            status_dict["interactive_questions"] = get_interactive_questions()
        except ImportError:
            try:
                from configure import get_interactive_questions
                status_dict["interactive_questions"] = get_interactive_questions()
            except ImportError:
                pass
    return status_dict


def determine_status(workdir, state_path=None, tfvars_path=None, skip_auth_check=False, skip_tools_check=False):
    """
    Core phase detection and health assessment logic.
    """
    blockers = []

    # 1. Tools check
    if not skip_tools_check:
        missing_tools = check_cli_tools()
        if missing_tools:
            return _enrich_stage0_interactive({
                "phase": 0,
                "phase_name": PHASES[0],
                "owner": "human",
                "blockers": [f"Missing required tools in PATH: {', '.join(missing_tools)}"],
                "next_action": f"Install required CLI tools: {', '.join(missing_tools)}",
                "handoff_template": "tools",
                "exit_code": 1
            })

    # 2. Identity check
    has_identity, identity_info = check_identity(skip_auth_check)
    if not has_identity:
        return _enrich_stage0_interactive({
            "phase": 0,
            "phase_name": PHASES[0],
            "owner": "human",
            "blockers": ["No active Google Cloud credentials or ADC found"],
            "next_action": "Run 'gcloud auth application-default login' and 'gcloud auth login'",
            "handoff_template": "identity",
            "exit_code": 1
        })

    # 3. Inputs / tfvars check
    actual_tfvars_path = tfvars_path or os.path.join(workdir, "terraform.tfvars")
    tfvars = parse_tfvars(actual_tfvars_path)

    if tfvars is None:
        return _enrich_stage0_interactive({
            "phase": 0,
            "phase_name": PHASES[0],
            "owner": "human",
            "blockers": [f"Configuration file not found: {actual_tfvars_path}"],
            "next_action": "Run 'make configure' to launch interactive setup wizard, or 'make check-inputs' to audit variables",
            "handoff_template": "inputs",
            "exit_code": 1
        })

    required_keys = ["customer_id", "customer_name", "company_domain", "workspace_customer_id", "billing_account"]
    missing_keys = [k for k in required_keys if not tfvars.get(k)]
    if missing_keys:
        return _enrich_stage0_interactive({
            "phase": 0,
            "phase_name": PHASES[0],
            "owner": "human",
            "blockers": [f"Missing required keys in terraform.tfvars: {', '.join(missing_keys)}"],
            "next_action": f"Run 'make configure' or configure {', '.join(missing_keys)} in terraform.tfvars (run 'make check-inputs' for lookup guides)",
            "handoff_template": "inputs",
            "exit_code": 1
        })

    # Placeholder detection
    placeholder_keys = []
    for k in required_keys:
        val = str(tfvars.get(k, "")).strip().lower()
        if val in PLACEHOLDER_STRINGS or any(p in val for p in ["0x1xxx", "example-customer", "example.com"]):
            placeholder_keys.append(k)

    if placeholder_keys:
        return _enrich_stage0_interactive({
            "phase": 0,
            "phase_name": PHASES[0],
            "owner": "human",
            "blockers": [f"Unresolved placeholder values in terraform.tfvars: {', '.join(placeholder_keys)}"],
            "next_action": f"Run 'make configure' to replace example placeholders ({', '.join(placeholder_keys)}) with customer parameters, or run 'make check-inputs'",
            "handoff_template": "inputs",
            "exit_code": 1
        })

    # Validate optional geap_governance_mode if specified
    raw_gov_mode = tfvars.get("geap_governance_mode", "none")
    geap_governance_mode = str(raw_gov_mode).strip().lower() if isinstance(raw_gov_mode, str) else "__invalid__"
    if geap_governance_mode == "":
        geap_governance_mode = "none"
    if geap_governance_mode not in ("none", "foundation"):
        return _enrich_stage0_interactive({
            "phase": 0,
            "phase_name": PHASES[0],
            "owner": "human",
            "blockers": [f"Invalid geap_governance_mode '{raw_gov_mode}' in terraform.tfvars. Allowed: 'none', 'foundation'"],
            "next_action": "Run 'make configure' or set geap_governance_mode = \"none\" or \"foundation\" in terraform.tfvars",
            "handoff_template": "inputs",
            "exit_code": 1
        })

    customer_id = tfvars["customer_id"]
    prefix = tfvars.get("project_id_prefix", "")
    environments = tfvars.get("environments") or ["non-prod", "prod"]
    expected_project_ids = {f"{prefix}{customer_id}-{env}" for env in environments}

    # 4. State Mismatch Guard
    actual_state_path = state_path or os.path.join(workdir, "terraform.tfstate")
    state = parse_state(actual_state_path)

    if isinstance(state, dict) and "_error" in state:
        return {
            "phase": 0,
            "phase_name": PHASES[0],
            "owner": "human",
            "blockers": [f"CRITICAL STATE CORRUPTION: Unable to parse {actual_state_path}: {state['_error']}"],
            "next_action": "Do NOT apply. Repair or restore terraform.tfstate from backup before proceeding (see RUNBOOK.md §State Safety)",
            "handoff_template": "state_mismatch",
            "exit_code": 1
        }

    if state:
        state_project_ids = set()
        for res in state.get("resources", []):
            if res.get("type") == "google_project":
                for inst in res.get("instances", []):
                    pid = inst.get("attributes", {}).get("project_id")
                    if pid:
                        state_project_ids.add(pid)

        # If projects exist in state that do not match current customer expected projects
        foreign_projects = state_project_ids - expected_project_ids
        if state_project_ids and foreign_projects:
            return {
                "phase": 0,
                "phase_name": PHASES[0],
                "owner": "human",
                "blockers": [
                    f"CRITICAL STATE MISMATCH: Local state contains foreign projects: {sorted(list(foreign_projects))}. "
                    f"Expected projects for customer '{customer_id}': {sorted(list(expected_project_ids))}."
                ],
                "next_action": "Do NOT apply. Reconcile or isolate state before proceeding (see RUNBOOK.md §State Safety)",
                "handoff_template": "state_mismatch",
                "exit_code": 1
            }

    # 5. Stage 1 Foundation outputs check
    state_outputs = state.get("outputs", {}) if state else {}
    project_ids_output = state_outputs.get("project_ids", {}).get("value", {})

    stage1_complete = (
        bool(project_ids_output) and
        all(env in project_ids_output for env in environments)
    )

    if not stage1_complete:
        return {
            "phase": 1,
            "phase_name": PHASES[1],
            "owner": "agent",
            "blockers": [],
            "next_action": "make plan-foundation && make apply-foundation",
            "handoff_template": None,
            "exit_code": 0
        }

    # 6. Stage 2 DWD / Jira / Confluence / Slack / HubSpot Human Gate check
    enable_connectors = tfvars.get("enable_connectors", False)
    enable_jira_connector = tfvars.get("enable_jira_connector", False)
    enable_confluence_connector = tfvars.get("enable_confluence_connector", False)
    enable_slack_connector = tfvars.get("enable_slack_connector", False)
    enable_people_directory_connector = tfvars.get("enable_people_directory_connector", False)
    enable_hubspot_connector = tfvars.get("enable_hubspot_connector", False)

    # Validate planned_connectors
    has_explicit_planned = "planned_connectors" in tfvars
    planned_connectors = tfvars.get("planned_connectors")
    if planned_connectors is not None:
        if not isinstance(planned_connectors, list):
            return {
                "phase": 2,
                "phase_name": PHASES[2],
                "owner": "human",
                "blockers": ["planned_connectors in terraform.tfvars must be a list of strings"],
                "next_action": "Run 'make configure' to configure planned_connectors",
                "handoff_template": "inputs",
                "exit_code": 1
            }
        invalid = [c for c in planned_connectors if c not in ("workspace", "jira", "confluence", "slack", "people_directory", "hubspot")]
        if invalid:
            return {
                "phase": 2,
                "phase_name": PHASES[2],
                "owner": "human",
                "blockers": [f"Invalid connector(s) in planned_connectors: {', '.join(invalid)}. Allowed: workspace, jira, confluence, slack, people_directory, hubspot"],
                "next_action": "Run 'make configure' to select valid connectors",
                "handoff_template": "inputs",
                "exit_code": 1
            }
    else:
        if enable_jira_connector and not enable_connectors and not enable_confluence_connector and not enable_slack_connector and not enable_people_directory_connector and not enable_hubspot_connector:
            planned_connectors = ["jira"]
        elif enable_confluence_connector and not enable_connectors and not enable_jira_connector and not enable_slack_connector and not enable_people_directory_connector and not enable_hubspot_connector:
            planned_connectors = ["confluence"]
        elif enable_slack_connector and not enable_connectors and not enable_jira_connector and not enable_confluence_connector and not enable_people_directory_connector and not enable_hubspot_connector:
            planned_connectors = ["slack"]
        elif enable_hubspot_connector and not enable_connectors and not enable_jira_connector and not enable_confluence_connector and not enable_slack_connector and not enable_people_directory_connector:
            planned_connectors = ["hubspot"]
        else:
            planned_connectors = ["workspace"]

    # If no connector is enabled, block on human authorization gate and guide to make enable-connectors
    if not enable_connectors and not enable_jira_connector and not enable_confluence_connector and not enable_slack_connector and not enable_people_directory_connector and not enable_hubspot_connector:
        if "workspace" in planned_connectors or ("jira" not in planned_connectors and "confluence" not in planned_connectors and "slack" not in planned_connectors and "people_directory" not in planned_connectors and "hubspot" not in planned_connectors):
            return {
                "phase": 2,
                "phase_name": PHASES[2],
                "owner": "human",
                "blockers": ["Domain-Wide Delegation authorization pending in Workspace Admin Console"],
                "next_action": "Complete authorizations (run 'make dwd-checklist'), then run 'make enable-connectors'",
                "handoff_template": "dwd",
                "exit_code": 2
            }
        elif "jira" in planned_connectors:
            return {
                "phase": 2,
                "phase_name": "jira_authorization",
                "owner": "human",
                "blockers": ["Atlassian Jira authorization pending in Atlassian Developer Console"],
                "next_action": "Complete authorizations (run 'make jira-checklist'), then run 'make enable-connectors'",
                "handoff_template": "jira",
                "exit_code": 2
            }
        elif "confluence" in planned_connectors:
            return {
                "phase": 2,
                "phase_name": "confluence_authorization",
                "owner": "human",
                "blockers": ["Atlassian Confluence authorization pending in Atlassian Developer Console"],
                "next_action": "Complete authorizations (run 'make confluence-checklist'), then run 'make enable-connectors'",
                "handoff_template": "confluence",
                "exit_code": 2
            }
        elif "slack" in planned_connectors:
            return {
                "phase": 2,
                "phase_name": "slack_authorization",
                "owner": "human",
                "blockers": ["Slack Enterprise authorization pending"],
                "next_action": "Complete authorizations (run 'make slack-checklist'), then run 'make enable-connectors'",
                "handoff_template": "slack",
                "exit_code": 2
            }
        elif "hubspot" in planned_connectors:
            return {
                "phase": 2,
                "phase_name": "hubspot_authorization",
                "owner": "human",
                "blockers": ["HubSpot CRM authorization pending"],
                "next_action": "Complete authorizations (run 'make hubspot-checklist'), then run 'make enable-connectors'",
                "handoff_template": "hubspot",
                "exit_code": 2
            }
        else:
            return {
                "phase": 2,
                "phase_name": PHASES[2],
                "owner": "human",
                "blockers": ["People Directory authorization pending in Workspace Admin Console"],
                "next_action": "Complete authorizations (run 'make people-checklist'), then run 'make enable-connectors'",
                "handoff_template": "dwd",
                "exit_code": 2
            }

    # If planned_connectors is explicitly declared, verify all planned connectors are enabled
    if has_explicit_planned:
        if "jira" in planned_connectors and not enable_jira_connector:
            return {
                "phase": 2,
                "phase_name": "jira_authorization",
                "owner": "human",
                "blockers": ["Planned Jira connector pending authorization / enablement"],
                "next_action": "Complete authorizations (run 'make jira-checklist'), then run 'make enable-connectors'",
                "handoff_template": "jira",
                "exit_code": 2
            }
        if "confluence" in planned_connectors and not enable_confluence_connector:
            return {
                "phase": 2,
                "phase_name": "confluence_authorization",
                "owner": "human",
                "blockers": ["Planned Confluence connector pending authorization / enablement"],
                "next_action": "Complete authorizations (run 'make confluence-checklist'), then run 'make enable-connectors'",
                "handoff_template": "confluence",
                "exit_code": 2
            }
        if "slack" in planned_connectors and not enable_slack_connector:
            return {
                "phase": 2,
                "phase_name": "slack_authorization",
                "owner": "human",
                "blockers": ["Planned Slack connector pending authorization / enablement"],
                "next_action": "Complete authorizations (run 'make slack-checklist'), then run 'make enable-connectors'",
                "handoff_template": "slack",
                "exit_code": 2
            }
        if "hubspot" in planned_connectors and not enable_hubspot_connector:
            return {
                "phase": 2,
                "phase_name": "hubspot_authorization",
                "owner": "human",
                "blockers": ["Planned HubSpot connector pending authorization / enablement"],
                "next_action": "Complete authorizations (run 'make hubspot-checklist'), then run 'make enable-connectors'",
                "handoff_template": "hubspot",
                "exit_code": 2
            }
        if "workspace" in planned_connectors and not enable_connectors:
            return {
                "phase": 2,
                "phase_name": PHASES[2],
                "owner": "human",
                "blockers": ["Domain-Wide Delegation authorization pending in Workspace Admin Console"],
                "next_action": "Complete authorizations (run 'make dwd-checklist'), then run 'make enable-connectors'",
                "handoff_template": "dwd",
                "exit_code": 2
            }
        if "people_directory" in planned_connectors and not enable_people_directory_connector:
            return {
                "phase": 2,
                "phase_name": PHASES[2],
                "owner": "human",
                "blockers": ["Planned People Directory connector pending enablement"],
                "next_action": "Run 'make people-checklist', then run 'make enable-connectors'",
                "handoff_template": "dwd",
                "exit_code": 2
            }

    # Workspace actions credentials check if actions enabled
    enable_workspace_actions = bool(tfvars.get("enable_workspace_actions", False))
    ws_actions_cfg = tfvars.get("workspace_actions_config") or {}
    any_ws_actions = enable_workspace_actions or (any(
        isinstance(cfg, dict) and bool(cfg.get("enable_actions", False))
        for cfg in ws_actions_cfg.values()
    ) if isinstance(ws_actions_cfg, dict) else False)

    if enable_connectors and any_ws_actions:
        has_ws_oauth = credentials.has_connector_credentials(workdir, "workspace", tfvars=tfvars)
        if not has_ws_oauth:
            return {
                "phase": 2,
                "phase_name": "workspace_actions_authorization",
                "owner": "human",
                "blockers": ["Workspace Actions enabled but TF_VAR_workspace_oauth (Web OAuth 2.0 client_id & client_secret) is missing"],
                "next_action": "make workspace-actions-checklist",
                "handoff_template": "workspace_actions",
                "exit_code": 2
            }

    # Jira connector onboarding validation if enabled
    if enable_jira_connector:
        jira_cfg = tfvars.get("jira_config", {})
        instance_uri = str(jira_cfg.get("instance_uri", "")).strip()
        if not instance_uri or "example.atlassian.net" in instance_uri:
            return {
                "phase": 2,
                "phase_name": "jira_authorization",
                "owner": "human",
                "blockers": ["Atlassian Jira instance URI not configured or placeholder in terraform.tfvars"],
                "next_action": "make jira-checklist",
                "handoff_template": "jira",
                "exit_code": 2
            }
        connector_modes = jira_cfg.get("connector_modes")
        if isinstance(connector_modes, list) and ("DATA_INGESTION" in connector_modes or "FEDERATED" not in connector_modes):
            return {
                "phase": 2,
                "phase_name": "jira_authorization",
                "owner": "human",
                "blockers": ["Jira connector must use FEDERATED mode (connector_modes = [\"FEDERATED\"]) in terraform.tfvars"],
                "next_action": "make jira-checklist",
                "handoff_template": "jira",
                "exit_code": 2
            }
        jira_auth_type = str(tfvars.get("jira_auth_type", "OAUTH")).strip().upper()
        data_source = str(jira_cfg.get("data_source", "jira")).strip()
        if ".atlassian.net" in instance_uri.lower() and (jira_auth_type in ("BASIC_AUTH", "API_TOKEN") or data_source == "jira_server"):
            return {
                "phase": 2,
                "phase_name": "jira_authorization",
                "owner": "human",
                "blockers": ["Atlassian Jira Cloud (*.atlassian.net) requires OAuth 2.0 (jira_auth_type = \"OAUTH\" and data_source = \"jira\"), not BASIC_AUTH/API_TOKEN"],
                "next_action": "make jira-checklist",
                "handoff_template": "jira",
                "exit_code": 2
            }

    # Confluence connector onboarding validation if enabled
    if enable_confluence_connector:
        confluence_cfg = tfvars.get("confluence_config", {})
        jira_cfg = tfvars.get("jira_config", {})
        # Fall back to jira instance_uri if not explicitly configured in confluence_cfg
        instance_uri = str(confluence_cfg.get("instance_uri", "")).strip() or str(jira_cfg.get("instance_uri", "")).strip()
        if not instance_uri or "example.atlassian.net" in instance_uri:
            return {
                "phase": 2,
                "phase_name": "confluence_authorization",
                "owner": "human",
                "blockers": ["Atlassian Confluence instance URI not configured or placeholder in terraform.tfvars"],
                "next_action": "make confluence-checklist",
                "handoff_template": "confluence",
                "exit_code": 2
            }
        connector_modes = confluence_cfg.get("connector_modes")
        if isinstance(connector_modes, list) and ("DATA_INGESTION" in connector_modes or "FEDERATED" not in connector_modes):
            return {
                "phase": 2,
                "phase_name": "confluence_authorization",
                "owner": "human",
                "blockers": ["Confluence connector must use FEDERATED mode (connector_modes = [\"FEDERATED\"]) in terraform.tfvars"],
                "next_action": "make confluence-checklist",
                "handoff_template": "confluence",
                "exit_code": 2
            }
        confluence_auth_type = str(tfvars.get("confluence_auth_type", "OAUTH")).strip().upper()
        data_source = str(confluence_cfg.get("data_source", "confluence")).strip()
        if ".atlassian.net" in instance_uri.lower() and (confluence_auth_type in ("BASIC_AUTH", "API_TOKEN") or data_source == "confluence_server"):
            return {
                "phase": 2,
                "phase_name": "confluence_authorization",
                "owner": "human",
                "blockers": ["Atlassian Confluence Cloud (*.atlassian.net) requires OAuth 2.0 (confluence_auth_type = \"OAUTH\" and data_source = \"confluence\"), not BASIC_AUTH/API_TOKEN"],
                "next_action": "make confluence-checklist",
                "handoff_template": "confluence",
                "exit_code": 2
            }

    # Slack connector onboarding validation if enabled
    if enable_slack_connector:
        slack_cfg = tfvars.get("slack_config", {})
        instance_uri = str(slack_cfg.get("instance_uri", "")).strip()
        team_id = str(slack_cfg.get("team_id", "")).strip()
        uri_invalid = (not instance_uri or "example.slack.com" in instance_uri.lower())
        team_invalid = (not team_id or team_id.upper() in ("T00000000", "E00000000"))
        if (uri_invalid and team_invalid) or "example.slack.com" in instance_uri.lower() or team_id.upper() in ("T00000000", "E00000000"):
            return {
                "phase": 2,
                "phase_name": "slack_authorization",
                "owner": "human",
                "blockers": ["Slack Enterprise workspace URI / team_id not configured or placeholder in terraform.tfvars"],
                "next_action": "make slack-checklist",
                "handoff_template": "slack",
                "exit_code": 2
            }
        connector_modes = slack_cfg.get("connector_modes")
        if isinstance(connector_modes, list) and ("DATA_INGESTION" in connector_modes or "FEDERATED" not in connector_modes):
            return {
                "phase": 2,
                "phase_name": "slack_authorization",
                "owner": "human",
                "blockers": ["Slack connector must use FEDERATED mode (connector_modes = [\"FEDERATED\"]) in terraform.tfvars"],
                "next_action": "make slack-checklist",
                "handoff_template": "slack",
                "exit_code": 2
            }

    # HubSpot connector onboarding validation if enabled
    if enable_hubspot_connector:
        hubspot_cfg = tfvars.get("hubspot_config", {})
        instance_uri = str(hubspot_cfg.get("instance_uri", "https://api.hubapi.com")).strip()
        if not instance_uri or "example." in instance_uri.lower():
            return {
                "phase": 2,
                "phase_name": "hubspot_authorization",
                "owner": "human",
                "blockers": ["HubSpot CRM instance URI not configured or placeholder in terraform.tfvars"],
                "next_action": "make hubspot-checklist",
                "handoff_template": "hubspot",
                "exit_code": 2
            }
        connector_modes = hubspot_cfg.get("connector_modes")
        if isinstance(connector_modes, list) and ("DATA_INGESTION" in connector_modes or "FEDERATED" not in connector_modes):
            return {
                "phase": 2,
                "phase_name": "hubspot_authorization",
                "owner": "human",
                "blockers": ["HubSpot connector must use FEDERATED mode (connector_modes = [\"FEDERATED\"]) in terraform.tfvars"],
                "next_action": "make hubspot-checklist",
                "handoff_template": "hubspot",
                "exit_code": 2
            }

    # 7. Stage 3 Connectors & Engines check
    search_engines_output = state_outputs.get("search_engine_names", {}).get("value", {})
    assistants_output = state_outputs.get("assistant_names", {}).get("value", {})

    # Collect provisioned connector keys from state if any connector is enabled
    connector_keys = set()
    if (
        enable_connectors
        or enable_jira_connector
        or enable_confluence_connector
        or enable_slack_connector
        or enable_people_directory_connector
        or enable_hubspot_connector
    ) and state:
        for res in state.get("resources", []):
            if res.get("type") == "google_discovery_engine_data_connector":
                for inst in res.get("instances", []):
                    if not inst.get("deposed") and inst.get("index_key"):
                        connector_keys.add(inst.get("index_key"))
        data_connectors_output = state_outputs.get("data_connector_names", {}).get("value", {})
        if isinstance(data_connectors_output, dict):
            connector_keys.update(data_connectors_output.keys())

    # Check Workspace connector existence in state if enabled
    workspace_connectors_present = True
    if enable_connectors:
        ws_connectors = tfvars.get("workspace_connectors") or [
            "google_mail",
            "google_calendar",
            "google_drive",
            "google_chat",
        ]
        for env in environments:
            for conn in ws_connectors:
                if f"{env}-{conn}" not in connector_keys:
                    workspace_connectors_present = False
                    break
            if not workspace_connectors_present:
                break

    # Check Jira connector existence in state if enabled
    jira_connectors_present = True
    if enable_jira_connector:
        for env in environments:
            if f"{env}-jira" not in connector_keys:
                jira_connectors_present = False
                break

    # Check Confluence connector existence in state if enabled
    confluence_connectors_present = True
    if enable_confluence_connector:
        for env in environments:
            if f"{env}-confluence" not in connector_keys:
                confluence_connectors_present = False
                break

    # Check Slack connector existence in state if enabled
    slack_connectors_present = True
    if enable_slack_connector:
        for env in environments:
            if f"{env}-slack" not in connector_keys:
                slack_connectors_present = False
                break

    # Check People Directory connector existence in state if enabled
    people_directory_connectors_present = True
    if enable_people_directory_connector:
        for env in environments:
            if f"{env}-people-directory" not in connector_keys:
                people_directory_connectors_present = False
                break

    # Check HubSpot connector existence in state if enabled
    hubspot_connectors_present = True
    if enable_hubspot_connector:
        for env in environments:
            if f"{env}-hubspot" not in connector_keys:
                hubspot_connectors_present = False
                break

    engines_present = (
        bool(search_engines_output) and
        all(env in search_engines_output for env in environments)
    )
    assistants_present = (
        bool(assistants_output) and
        all(env in assistants_output for env in environments)
    )
    all_connectors_present = (
        workspace_connectors_present and
        jira_connectors_present and
        confluence_connectors_present and
        slack_connectors_present and
        people_directory_connectors_present and
        hubspot_connectors_present
    )

    if engines_present and all_connectors_present and not assistants_present:
        return {
            "phase": 3,
            "phase_name": "assistant_adoption",
            "owner": "agent",
            "blockers": [
                "Search engine present in state, default_assistant missing — run 'make plan-connectors && make apply-connectors' to adopt default_assistant"
            ],
            "next_action": "make plan-connectors && make apply-connectors",
            "handoff_template": None,
            "exit_code": 0
        }

    stage3_complete = (
        engines_present and
        assistants_present and
        all_connectors_present
    )

    if not stage3_complete:
        return {
            "phase": 3,
            "phase_name": PHASES[3],
            "owner": "agent",
            "blockers": [],
            "next_action": "make plan-connectors && make apply-connectors",
            "handoff_template": None,
            "exit_code": 0
        }

    # 8. Stage 4 License Allocation check
    lic_config_id = tfvars.get("license_config_id", "")
    sub_id = tfvars.get("subscription_id", "")

    # Check if subscription details are provided
    if not lic_config_id or not sub_id or lic_config_id in PLACEHOLDER_STRINGS or sub_id in PLACEHOLDER_STRINGS:
        return {
            "phase": 4,
            "phase_name": "subscription_setup",
            "owner": "human",
            "blockers": ["Billing Account subscription ID / license config ID missing or placeholder in terraform.tfvars"],
            "next_action": "Set license_config_id and subscription_id in terraform.tfvars",
            "handoff_template": "subscription",
            "exit_code": 2
        }

    # Check if license_config_names is configured in tfvars (loop closed)
    lic_config_names = tfvars.get("license_config_names", {})
    licenses_distributed = (
        bool(lic_config_names) and
        all(env in lic_config_names for env in environments)
    )

    if not licenses_distributed:
        return {
            "phase": 4,
            "phase_name": PHASES[4],
            "owner": "agent",
            "blockers": [],
            "next_action": "make licenses",
            "handoff_template": None,
            "exit_code": 0
        }

    # 9. Stage 5 Verification
    return {
        "phase": 5,
        "phase_name": PHASES[5],
        "owner": "agent",
        "blockers": [],
        "next_action": "make verify",
        "handoff_template": None,
        "geap_governance_mode": geap_governance_mode,
        "exit_code": 0
    }


def print_human_table(status_data, workdir="."):
    """Render a clean, formatted terminal summary table."""
    phase = status_data["phase"]
    phase_name = status_data["phase_name"]
    owner = status_data["owner"]
    next_action = status_data["next_action"]
    blockers = status_data["blockers"]
    gov_mode = status_data.get("geap_governance_mode")
    if not gov_mode:
        tfvars = parse_tfvars(os.path.join(workdir, "terraform.tfvars")) or {}
        gov_mode = str(tfvars.get("geap_governance_mode", "none")).strip().lower() or "none"
    gov_display = "foundation (Enabled — Registry, Gateway, Model Armor & Topology APIs)" if gov_mode == "foundation" else "none (Skipped — Gemini Enterprise Only)"

    print("\n================================================================================")
    print(" ═══╬─╱╲──✦  PRISM — GEMINI ENTERPRISE PROVISIONING STATUS")
    print("================================================================================")
    print(f" Current Phase   : Stage {phase} — {phase_name.replace('_', ' ').title()}")
    print(f" Phase Owner     : {owner.upper()}")
    print(f" GEAP Governance : {gov_display}")
    print(f" Next Action     : {next_action}")
    if status_data.get("handoff_template"):
        print(f" Gate Template   : {status_data['handoff_template']}")

    if blockers:
        print("\n Blockers / Action Required:")
        for b in blockers:
            print(f"   [!] {b}")
    else:
        print("\n Status          : Ready to proceed.")
    print("================================================================================\n")


def print_dwd_checklist():
    """Fetch terraform dwd_checklist output and enrich with the 21-digit numeric OAuth2 Client ID (uniqueId)."""
    import urllib.request
    raw = subprocess.check_output(["terraform", "output", "-json", "dwd_checklist"], text=True)
    data = json.loads(raw)
    tfvars = parse_tfvars(os.path.join(os.getcwd(), "terraform.tfvars")) or {}
    quota_proj = tfvars.get("billing_project")

    tok = ""
    for cmd in (
        ["gcloud", "auth", "application-default", "print-access-token"],
        ["gcloud", "auth", "print-access-token"],
    ):
        try:
            tok = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL).strip()
            if tok:
                break
        except Exception:
            continue

    for _env, info in data.items():
        pnum = info.get("project_number")
        pid = info.get("project_id")
        info.setdefault("workspace_admin_settings_url", "https://admin.google.com")
        info.setdefault(
            "workspace_admin_checks",
            [
                "https://admin.google.com/ac/owl/domainwidedelegation -> Add API Client using 21-digit client_id (uniqueId) with oauth_scopes_csv",
                "https://admin.google.com -> Generative AI > Gemini Enterprise -> Ensure Workspace data access is enabled for target OUs/groups",
                "https://admin.google.com -> Security > Access and data control > API controls > Google Cloud Core Services -> Ensure GCP projects are permitted",
            ],
        )
        if tok and pnum:
            try:
                url = f"https://serviceusage.googleapis.com/v1beta1/projects/{pnum}/services/discoveryengine.googleapis.com:generateServiceIdentity"
                req = urllib.request.Request(
                    url,
                    data=b"{}",
                    method="POST",
                    headers={
                        "Authorization": f"Bearer {tok}",
                        "x-goog-user-project": quota_proj or pid or pnum,
                        "Content-Type": "application/json",
                    },
                )
                timeout = float(os.environ.get("PRISM_HTTP_TIMEOUT_SECONDS", "30"))
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    resp = json.loads(r.read().decode())
                uid = resp.get("response", {}).get("uniqueId")
                if uid:
                    info["client_id"] = uid
            except Exception:
                pass

    print(json.dumps(data, indent=2))


def print_jira_checklist():
    """Fetch terraform jira_checklist output, resolve Atlassian cloudId from tenant_info if accessible, and output JSON."""
    import urllib.request
    try:
        raw = subprocess.check_output(["terraform", "output", "-json", "jira_checklist"], text=True, stderr=subprocess.DEVNULL)
        data = json.loads(raw)
    except Exception:
        # Fallback to reading terraform.tfvars directly
        tfvars = parse_tfvars(os.path.join(os.getcwd(), "terraform.tfvars")) or {}
        jira_cfg = tfvars.get("jira_config", {})
        envs = tfvars.get("environments", ["non-prod", "prod"])
        uri = jira_cfg.get("instance_uri", "")
        auth_type = tfvars.get("jira_auth_type", "OAUTH")
        data = {
            env: {
                "project_id": f"{tfvars.get('project_id_prefix', '')}{tfvars.get('customer_id', 'customer')}-{env}",
                "instance_uri": uri,
                "auth_type": auth_type,
                "oauth_ingestion_callback_url": "https://vertexaisearch.cloud.google.com/console/oauth/jira_oauth.html",
                "oauth_actions_callback_url": "https://vertexaisearch.cloud.google.com/oauth-redirect",
                "developer_console_url": "https://developer.atlassian.com/console/myapps/",
                "admin_console_url": "https://admin.atlassian.com",
                "instance_id_help": "Retrieve your Atlassian Cloud ID UUID via: curl -s https://<site>.atlassian.net/_edge/tenant_info | jq -r .cloudId",
                "entities": jira_cfg.get("entities", ["project", "issue", "attachment", "comment", "worklog"])
            }
            for env in envs
        }

    # Attempt to resolve Atlassian cloudId if instance_uri is valid
    for _env, info in data.items():
        uri = info.get("instance_uri", "").rstrip("/")
        if uri and "example.atlassian.net" not in uri and uri.startswith("http"):
            try:
                tenant_url = f"{uri}/_edge/tenant_info"
                req = urllib.request.Request(tenant_url, headers={"User-Agent": "Prism-GE-Provisioning/1.0"})
                with urllib.request.urlopen(req, timeout=3) as resp:
                    t_data = json.loads(resp.read().decode("utf-8"))
                    cloud_id = t_data.get("cloudId")
                    if cloud_id:
                        info["resolved_cloud_id"] = cloud_id
                        info["instance_id"] = cloud_id
            except Exception:
                pass

    print(json.dumps(data, indent=2))


def print_confluence_checklist():
    """Fetch terraform confluence_checklist output, resolve Atlassian cloudId from tenant_info if accessible, and output JSON."""
    import urllib.request
    try:
        raw = subprocess.check_output(["terraform", "output", "-json", "confluence_checklist"], text=True, stderr=subprocess.DEVNULL)
        data = json.loads(raw)
    except Exception:
        # Fallback to reading terraform.tfvars directly
        tfvars = parse_tfvars(os.path.join(os.getcwd(), "terraform.tfvars")) or {}
        confluence_cfg = tfvars.get("confluence_config", {})
        jira_cfg = tfvars.get("jira_config", {})
        envs = tfvars.get("environments", ["non-prod", "prod"])
        uri = confluence_cfg.get("instance_uri", "") or jira_cfg.get("instance_uri", "")
        auth_type = tfvars.get("confluence_auth_type", "OAUTH")
        data = {
            env: {
                "project_id": f"{tfvars.get('project_id_prefix', '')}{tfvars.get('customer_id', 'customer')}-{env}",
                "instance_uri": uri,
                "auth_type": auth_type,
                "oauth_ingestion_callback_url": "https://vertexaisearch.cloud.google.com/console/oauth/confluence_oauth.html",
                "oauth_actions_callback_url": "https://vertexaisearch.cloud.google.com/oauth-redirect",
                "developer_console_url": "https://developer.atlassian.com/console/myapps/",
                "admin_console_url": "https://admin.atlassian.com",
                "instance_id_help": "Retrieve your Atlassian Cloud ID UUID via: curl -s https://<site>.atlassian.net/_edge/tenant_info | jq -r .cloudId",
                "entities": confluence_cfg.get("entities", ["space", "page", "blog", "attachment", "comment"])
            }
            for env in envs
        }

    # Attempt to resolve Atlassian cloudId if instance_uri is valid
    for _env, info in data.items():
        uri = info.get("instance_uri", "").rstrip("/")
        if uri and "example.atlassian.net" not in uri and uri.startswith("http"):
            try:
                tenant_url = f"{uri}/_edge/tenant_info"
                req = urllib.request.Request(tenant_url, headers={"User-Agent": "Prism-GE-Provisioning/1.0"})
                with urllib.request.urlopen(req, timeout=3) as resp:
                    t_data = json.loads(resp.read().decode("utf-8"))
                    cloud_id = t_data.get("cloudId")
                    if cloud_id:
                        info["resolved_cloud_id"] = cloud_id
                        info["instance_id"] = cloud_id
            except Exception:
                pass

    print(json.dumps(data, indent=2))


def print_slack_checklist():
    """Fetch terraform slack_checklist output (or fallback to terraform.tfvars) and output JSON."""
    try:
        raw = subprocess.check_output(["terraform", "output", "-json", "slack_checklist"], text=True, stderr=subprocess.DEVNULL)
        data = json.loads(raw)
    except Exception:
        # Fallback to reading terraform.tfvars directly
        tfvars = parse_tfvars(os.path.join(os.getcwd(), "terraform.tfvars")) or {}
        slack_cfg = tfvars.get("slack_config", {})
        envs = tfvars.get("environments", ["non-prod", "prod"])
        uri = slack_cfg.get("instance_uri", "")
        team_id = slack_cfg.get("team_id", "")
        auth_type = tfvars.get("slack_auth_type", "OAUTH")
        data = {
            env: {
                "project_id": f"{tfvars.get('project_id_prefix', '')}{tfvars.get('customer_id', 'customer')}-{env}",
                "instance_uri": uri,
                "team_id": team_id,
                "auth_type": auth_type,
                "data_source_version": slack_cfg.get("data_source_version") or 3,
                "oauth_callback_url": "https://vertexaisearch.cloud.google.com/oauth-redirect",
                "slack_api_console_url": "https://api.slack.com/apps",
                "slack_admin_console_url": "https://app.slack.com/manage",
                "oauth_scopes": [
                    "channels:read",
                    "channels:history",
                    "groups:read",
                    "groups:history",
                    "files:read",
                    "users:read",
                    "users:read.email"
                ],
                "entities": slack_cfg.get("entities", ["conversation", "message", "file"])
            }
            for env in envs
        }

    print(json.dumps(data, indent=2))


def print_people_directory_checklist():
    """Fetch terraform people_directory_checklist output and output JSON."""
    try:
        raw = subprocess.check_output(["terraform", "output", "-json", "people_directory_checklist"], text=True, stderr=subprocess.DEVNULL)
        data = json.loads(raw)
    except Exception:
        tfvars = parse_tfvars(os.path.join(os.getcwd(), "terraform.tfvars")) or {}
        people_cfg = tfvars.get("people_directory_config", {})
        envs = tfvars.get("environments", ["non-prod", "prod"])
        data = {
            env: {
                "project_id": f"{tfvars.get('project_id_prefix', '')}{tfvars.get('customer_id', 'customer')}-{env}",
                "collection_id": people_cfg.get("collection_id", "people-directory-collection"),
                "data_source": people_cfg.get("data_source") or "native_cloud_identity",
                "sync_mode": people_cfg.get("sync_mode", "INCREMENTAL"),
                "refresh_interval": people_cfg.get("refresh_interval", "86400s"),
                "entities": people_cfg.get("entities", ["user_profile", "job_architecture", "reporting_hierarchy", "location_contact", "custom_attributes"]),
                "admin_console_url": "https://admin.google.com/ac/owl/domainwidedelegation",
                "required_scopes": [
                    "https://www.googleapis.com/auth/admin.directory.user.readonly",
                    "https://www.googleapis.com/auth/admin.directory.orgunit.readonly",
                    "https://www.googleapis.com/auth/admin.directory.userschema.readonly"
                ],
                "action_instructions": "Ensure Domain-Wide Delegation in Google Workspace Admin Console includes the required Directory API scopes for the service agent email."
            }
            for env in envs
        }
    print(json.dumps(data, indent=2))


def print_hubspot_checklist():
    """Fetch terraform hubspot_checklist output (or fallback to terraform.tfvars) and output JSON."""
    default_hubspot_actions = [
        "manage_crm_objects",
    ]
    tfvars = parse_tfvars(os.path.join(os.getcwd(), "terraform.tfvars")) or {}
    hubspot_cfg = tfvars.get("hubspot_config", {}) if isinstance(tfvars.get("hubspot_config"), dict) else {}
    enable_actions = bool(hubspot_cfg.get("enable_actions", False))
    base_modes = list(hubspot_cfg.get("connector_modes", ["FEDERATED"]))
    if enable_actions and "ACTIONS" not in base_modes:
        base_modes.append("ACTIONS")
    configured_actions = hubspot_cfg.get("enabled_actions") or []
    effective_actions = (configured_actions if len(configured_actions) > 0 else default_hubspot_actions) if enable_actions else []
    required_scopes = [
        "crm.objects.contacts.read",
        "crm.objects.companies.read",
        "crm.objects.deals.read",
        "crm.objects.owners.read",
        "crm.objects.tickets.read",
        *(
            [
                "crm.objects.contacts.write",
                "crm.objects.companies.write",
                "crm.objects.deals.write",
                "crm.objects.tickets.write",
            ]
            if enable_actions
            else []
        )
    ]
    hs_auth_type = str(tfvars.get("hubspot_auth_type", "SERVICE_KEY")).strip().upper()
    if hs_auth_type in ("OAUTH", "OAUTH2"):
        action_instructions = (
            "Google-Managed OAuth (hubspot_auth_type = \"OAUTH\") requires no TF_VAR_hubspot_auth secrets—"
            "apply Stage 3, have the HubSpot administrator click Authorize on the HubSpot data store in the Google Cloud Console "
            "(Gemini Enterprise > Data Stores), and have end users click Connect next to HubSpot in the Gemini Enterprise Web App Sources panel."
        )
    else:
        action_instructions = (
            "Create a HubSpot Service Key at https://app.hubspot.com (Development > Keys > Service Keys) with CRM read and write scopes "
            "(crm.objects.contacts.read/write, crm.objects.companies.read/write, crm.objects.deals.read/write, crm.objects.owners.read, crm.objects.tickets.read/write), "
            "and supply your service key (pat-ap1-...) via TF_VAR_hubspot_auth='{\"oauth_access_token\":\"pat-ap1-...\"}' (or \"service_key\")."
            if enable_actions
            else "Create a HubSpot Service Key at https://app.hubspot.com (Development > Keys > Service Keys) with CRM read scopes "
            "(crm.objects.contacts.read, crm.objects.companies.read, crm.objects.deals.read, crm.objects.owners.read, crm.objects.tickets.read), "
            "and supply your service key (pat-ap1-...) via TF_VAR_hubspot_auth='{\"oauth_access_token\":\"pat-ap1-...\"}' (or \"service_key\")."
        )
    try:
        raw = subprocess.check_output(["terraform", "output", "-json", "hubspot_checklist"], text=True, stderr=subprocess.DEVNULL)
        data = json.loads(raw)
        if isinstance(data, dict) and hubspot_cfg:
            for _env, info in data.items():
                if isinstance(info, dict):
                    info["connector_modes"] = base_modes
                    info["enable_actions"] = enable_actions
                    info["enabled_actions"] = effective_actions
                    info["oauth_callback_url"] = "https://vertexaisearch.cloud.google.com/oauth-redirect"
                    info["required_scopes"] = required_scopes
                    info["action_instructions"] = action_instructions
    except Exception:
        envs = tfvars.get("environments", ["non-prod", "prod"])
        uri = hubspot_cfg.get("instance_uri", "https://api.hubapi.com")
        portal_id = hubspot_cfg.get("portal_id", "")
        auth_type = tfvars.get("hubspot_auth_type", "SERVICE_KEY")
        data = {
            env: {
                "project_id": f"{tfvars.get('project_id_prefix', '')}{tfvars.get('customer_id', 'customer')}-{env}",
                "instance_uri": uri,
                "portal_id": portal_id,
                "auth_type": auth_type,
                "collection_id": hubspot_cfg.get("collection_id", "hubspot-federated-collection"),
                "data_source": hubspot_cfg.get("data_source", "hubspot"),
                "connector_modes": base_modes,
                "enable_actions": enable_actions,
                "enabled_actions": effective_actions,
                "entities": hubspot_cfg.get("entities", ["contacts", "companies", "deals", "tickets"]),
                "oauth_callback_url": "https://vertexaisearch.cloud.google.com/oauth-redirect",
                "hubspot_console_url": "https://app.hubspot.com",
                "required_scopes": required_scopes,
                "action_instructions": action_instructions,
            }
            for env in envs
        }
    print(json.dumps(data, indent=2))


def print_geap_checklist():
    """Fetch terraform geap_governance_checklist output (or fallback to terraform.tfvars) and output JSON."""
    geap_apis = [
        "serviceusage.googleapis.com",
        "agentregistry.googleapis.com",
        "agentidentity.googleapis.com",
        "aiplatform.googleapis.com",
        "networkservices.googleapis.com",
        "networksecurity.googleapis.com",
        "iap.googleapis.com",
        "modelarmor.googleapis.com",
        "logging.googleapis.com",
        "monitoring.googleapis.com",
        "cloudtrace.googleapis.com",
        "telemetry.googleapis.com",
        "observability.googleapis.com",
        "apphub.googleapis.com",
        "cloudasset.googleapis.com",
        "apptopology.googleapis.com",
    ]
    geap_roles = [
        "roles/agentregistry.admin",
        "roles/modelarmor.admin",
        "roles/apptopology.viewer",
        "roles/cloudtrace.user",
        "roles/observability.viewAccessor",
        "roles/iam.accessPolicyViewer",
    ]
    try:
        raw = subprocess.check_output(["terraform", "output", "-json", "geap_governance_checklist"], text=True, stderr=subprocess.DEVNULL)
        data = json.loads(raw)
    except Exception:
        tfvars = parse_tfvars(os.path.join(os.getcwd(), "terraform.tfvars")) or {}
        envs = tfvars.get("environments", ["non-prod", "prod"])
        gov_mode = str(tfvars.get("geap_governance_mode", "none")).strip().lower() or "none"
        org_id = str(tfvars.get("org_id") or "").strip()
        domain = tfvars.get("company_domain", "example.com")
        cust_id = tfvars.get("customer_id", "customer")
        prefix = tfvars.get("project_id_prefix", "")
        enabled = (gov_mode == "foundation")
        data = {
            env: {
                "project_id": f"{prefix}{cust_id}-{env}",
                "location": tfvars.get("location", "global"),
                "governance_mode": gov_mode,
                "enabled": enabled,
                "enabled_apis": geap_apis if enabled else [],
                "admin_roles": geap_roles if enabled else [],
                "admin_group": f"{cust_id}-{env}-admins@{domain}",
                "user_group": f"{cust_id}-{env}-users@{domain}",
                "spiffe_trust_domain_hint": f"spiffe://{org_id}.org.id.goog/agents/..." if org_id and org_id != "null" else "spiffe://<ORG_ID>.org.id.goog/agents/...",
                "console_urls": {
                    "agent_registry": f"https://console.cloud.google.com/agent-registry?project={prefix}{cust_id}-{env}",
                    "model_armor": f"https://console.cloud.google.com/security/model-armor?project={prefix}{cust_id}-{env}",
                    "topology": f"https://console.cloud.google.com/net-intelligence/topology?project={prefix}{cust_id}-{env}",
                    "vertex_agents": f"https://console.cloud.google.com/vertex-ai/agents?project={prefix}{cust_id}-{env}",
                },
            }
            for env in envs
        }
    print(json.dumps(data, indent=2))


def print_workspace_actions_checklist():
    """Fetch terraform workspace_actions_checklist output (or fallback to terraform.tfvars) and output JSON."""
    try:
        raw = subprocess.check_output(["terraform", "output", "-json", "workspace_actions_checklist"], text=True, stderr=subprocess.DEVNULL)
        data = json.loads(raw)
    except Exception:
        tfvars = parse_tfvars(os.path.join(os.getcwd(), "terraform.tfvars")) or {}
        envs = tfvars.get("environments", ["non-prod", "prod"])
        cust_id = tfvars.get("customer_id", "customer")
        prefix = tfvars.get("project_id_prefix", "")
        data = {
            env: {
                "project_id": f"{prefix}{cust_id}-{env}",
                "authorized_redirect_uris": [
                    "https://vertexaisearch.cloud.google.com/console/oauth/default_oauth.html",
                    "https://vertexaisearch.cloud.google.com/oauth-redirect"
                ],
                "action_instructions": "Create a Web Application OAuth 2.0 Client in https://console.cloud.google.com/apis/credentials with authorized redirect URIs https://vertexaisearch.cloud.google.com/console/oauth/default_oauth.html and https://vertexaisearch.cloud.google.com/oauth-redirect, and export TF_VAR_workspace_oauth='{\"client_id\":\"...\",\"client_secret\":\"...\"}'."
            }
            for env in envs
        }
    print(json.dumps(data, indent=2))


def main():
    parser = argparse.ArgumentParser(description="Check deployment status and determine next automated/human step.")
    parser.add_argument("--json", action="store_true", help="Output status in JSON format for agent consumption.")
    parser.add_argument("--dwd-checklist", action="store_true", help="Print DWD checklist enriched with 21-digit numeric Client ID.")
    parser.add_argument("--workspace-actions-checklist", action="store_true", help="Print Google Workspace Actions (3LO OAuth + BAP) checklist.")
    parser.add_argument("--jira-checklist", action="store_true", help="Print Jira checklist enriched with discovered Atlassian cloudId.")
    parser.add_argument("--confluence-checklist", action="store_true", help="Print Confluence checklist enriched with discovered Atlassian cloudId.")
    parser.add_argument("--slack-checklist", action="store_true", help="Print Slack Enterprise onboarding checklist.")
    parser.add_argument("--people-directory-checklist", action="store_true", help="Print Google People Directory connector onboarding checklist.")
    parser.add_argument("--hubspot-checklist", action="store_true", help="Print HubSpot CRM connector onboarding checklist.")
    parser.add_argument("--geap-checklist", action="store_true", help="Print GEAP Agent Governance Foundation readiness & Day-2 handoff manifest.")
    parser.add_argument("--workdir", default=".", help="Root directory of the Terraform repository.")
    parser.add_argument("--state-file", help="Path to terraform.tfstate override (for test fixtures).")
    parser.add_argument("--tfvars-file", help="Path to terraform.tfvars override (for test fixtures).")
    parser.add_argument("--skip-auth-check", action="store_true", help="Skip active cloud credential validation (for testing).")
    parser.add_argument("--skip-tools-check", action="store_true", help="Skip CLI tools validation (for testing).")

    args = parser.parse_args()

    if args.dwd_checklist:
        print_dwd_checklist()
        sys.exit(0)

    if args.workspace_actions_checklist:
        print_workspace_actions_checklist()
        sys.exit(0)

    if args.jira_checklist:
        print_jira_checklist()
        sys.exit(0)

    if args.confluence_checklist:
        print_confluence_checklist()
        sys.exit(0)

    if args.slack_checklist:
        print_slack_checklist()
        sys.exit(0)

    if args.people_directory_checklist:
        print_people_directory_checklist()
        sys.exit(0)

    if args.hubspot_checklist:
        print_hubspot_checklist()
        sys.exit(0)

    if args.geap_checklist:
        print_geap_checklist()
        sys.exit(0)

    abs_workdir = os.path.abspath(args.workdir)
    status_data = determine_status(
        workdir=abs_workdir,
        state_path=args.state_file,
        tfvars_path=args.tfvars_file,
        skip_auth_check=args.skip_auth_check,
        skip_tools_check=args.skip_tools_check
    )

    if "geap_governance_mode" not in status_data:
        tfvars_f = args.tfvars_file or os.path.join(abs_workdir, "terraform.tfvars")
        parsed_tfv = parse_tfvars(tfvars_f) or {}
        gm = str(parsed_tfv.get("geap_governance_mode", "none")).strip().lower()
        status_data["geap_governance_mode"] = gm if gm in ("none", "foundation") else "none"

    if args.json:
        # Output clean JSON without exit_code in the payload (or with it)
        output_payload = {
            "phase": status_data["phase"],
            "phase_name": status_data["phase_name"],
            "owner": status_data["owner"],
            "geap_governance_mode": status_data["geap_governance_mode"],
            "blockers": status_data["blockers"],
            "next_action": status_data["next_action"],
            "handoff_template": status_data["handoff_template"]
        }
        if "interactive_questions" in status_data:
            output_payload["interactive_questions"] = status_data["interactive_questions"]
        elif status_data["phase"] == 0:
            try:
                from scripts.configure import get_interactive_questions
                output_payload["interactive_questions"] = get_interactive_questions()
            except ImportError:
                try:
                    from configure import get_interactive_questions
                    output_payload["interactive_questions"] = get_interactive_questions()
                except ImportError:
                    pass
        print(json.dumps(output_payload, indent=2))
    else:
        print_human_table(status_data, workdir=abs_workdir)

    sys.exit(status_data["exit_code"])


if __name__ == "__main__":
    main()

