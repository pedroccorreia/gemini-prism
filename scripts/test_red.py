#!/usr/bin/env python3
"""
Red Team Adversarial / Negative & Contract Testing Harness.

Systematically verifies:
1. allocate_licenses.py failure on missing config file, malformed JSON, and missing fields.
2. allocate_licenses.py preflight assertions on project number mismatch & pool capacity.
3. allocate_licenses.py safety: --dry-run guarantees zero write mutations.
4. verify.py handling of invalid project IDs and missing config files.
5. plan_guard.py rejection of delete/replace plans and override via ALLOW_DESTROY=1.
6. status.py state-driven phase detection, exit code contract, and state mismatch protection.
7. RUNBOOK.md parseable stage template contracts.
8. AGENTS.md line count constraint (<= 150 lines) and hand-off template completeness.
9. Link integrity across all repo markdown files.
10. Data Scrubbing: 0 leaked customer identifiers, domains, or real IDs in git tracked files.
11. configure.py Mode A CLI, JSON schema validation, idempotency, and stage 0 safety guard.
12. configure.py Mode B interactive terminal UI, non-TTY fallback, and contextual help.
13. status.py configuration engine integration (Stage 0 interactive questions & Stage 2 planned connectors).
14. Git branch contract and GitHub issue 05 specification & publication script contract.
"""

import http.server
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

# Ensure repo root is on sys.path
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import scripts._prism_config as prism_config_module
import scripts.allocate_licenses as alloc_module
import scripts.configure as configure_module
import scripts.deploy_marketing_assets as deploy_marketing_module
import scripts.package_marketing_assets as marketing_module
import scripts.plan_guard as plan_guard_module
import scripts.status as status_module
import scripts.verify as verify_module


class TestAllocateLicensesNegative(unittest.TestCase):
    """Negative and adversarial test cases for allocate_licenses.py."""

    def test_missing_config_file_fails_loudly(self):
        """Test failure when the specified config file does not exist."""
        non_existent_file = os.path.join(tempfile.gettempdir(), "non_existent_license_config_9999.json")
        if os.path.exists(non_existent_file):
            os.remove(non_existent_file)

        with self.assertRaises(FileNotFoundError) as ctx:
            alloc_module.load_config(non_existent_file)
        self.assertIn("Configuration file not found", str(ctx.exception))

    def test_malformed_config_json_fails_loudly(self):
        """Test failure when the configuration file contains corrupted JSON."""
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write("{\n  \"billing_account\": \"000000-111111-222222\",\n  BROKEN_JSON: true\n")
            temp_path = f.name

        try:
            with self.assertRaises(ValueError) as ctx:
                alloc_module.load_config(temp_path)
            self.assertIn("Invalid JSON format", str(ctx.exception))
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)

    @patch("scripts.allocate_licenses.get_project_metadata")
    def test_preflight_failure_on_project_number_mismatch(self, mock_get_metadata):
        """Test that preflight assertion aborts if actual GCP project number does not match expected."""
        mock_get_metadata.return_value = {
            "projectNumber": "999999999999",
            "lifecycleState": "ACTIVE"
        }

        allocations = [
            {
                "project_id": "sample-customer-prod",
                "project_number": "123456789012",
                "seat_count": 5
            }
        ]

        with self.assertRaises(ValueError) as ctx:
            alloc_module.run_preflight_assertions(
                allocations=allocations,
                billing_account="012345-6789AB-CDEF01",
                license_config_id="lic-cfg-001",
                central_project="billing-project",
                location="global",
                token="dummy-token",
                dry_run=False
            )
        err_msg = str(ctx.exception)
        self.assertIn("Preflight assertion failed for project 'sample-customer-prod'", err_msg)
        self.assertIn("Expected Project Number: 123456789012", err_msg)
        self.assertIn("Actual GCP Project Number: 999999999999", err_msg)

    @patch("scripts.allocate_licenses.get_license_configs", return_value=[])
    @patch("scripts.allocate_licenses.get_project_metadata")
    @patch("scripts.allocate_licenses.get_billing_account_license_config")
    def test_preflight_failure_on_insufficient_pool_seats(self, mock_get_billing_cfg, mock_get_metadata, _mock_get_lic):
        """Test that preflight assertion aborts if requested seats exceed available billing pool capacity."""
        mock_get_metadata.return_value = {
            "projectNumber": "123456789012",
            "lifecycleState": "ACTIVE"
        }
        mock_get_billing_cfg.return_value = {
            "licenseCount": "10",
            "availableLicenseCount": "2"
        }

        allocations = [
            {
                "project_id": "sample-customer-prod",
                "project_number": "123456789012",
                "seat_count": 5
            }
        ]

        with self.assertRaises(ValueError) as ctx:
            alloc_module.run_preflight_assertions(
                allocations=allocations,
                billing_account="012345-6789AB-CDEF01",
                license_config_id="lic-cfg-001",
                central_project="billing-project",
                location="global",
                token="dummy-token",
                dry_run=False
            )
        err_msg = str(ctx.exception)
        self.assertIn("Insufficient license seats in billing pool", err_msg)
        self.assertIn("Requested: 5", err_msg)
        self.assertIn("Available: 2", err_msg)

    @patch("scripts.allocate_licenses.get_license_configs")
    @patch("scripts.allocate_licenses.get_project_metadata")
    @patch("scripts.allocate_licenses.get_billing_account_license_config")
    def test_preflight_passes_when_net_delta_fits_available_pool(
        self, mock_get_billing_cfg, mock_get_metadata, mock_get_lic_cfgs
    ):
        """Re-running preflight when 4 of 5 seats are already distributed only requires 1 net seat."""
        mock_get_metadata.return_value = {
            "projectNumber": "123456789012",
            "lifecycleState": "ACTIVE",
        }
        mock_get_billing_cfg.return_value = {
            "licenseCount": "5",
            "availableLicenseCount": "1",
        }
        mock_get_lic_cfgs.return_value = [
            {
                "name": "projects/123456789012/locations/global/licenseConfigs/lic-1",
                "state": "ACTIVE",
                "freeTrial": False,
                "licenseCount": "4",
            }
        ]
        allocations = [
            {
                "project_id": "sample-customer-prod",
                "project_number": "123456789012",
                "seat_count": 5,
            }
        ]
        alloc_module.run_preflight_assertions(
            allocations=allocations,
            billing_account="012345-6789AB-CDEF01",
            license_config_id="lic-cfg-001",
            central_project="billing-project",
            location="global",
            token="dummy-token",
            dry_run=False,
        )

    @patch("scripts.allocate_licenses.make_request")
    def test_dry_run_does_not_execute_destructive_writes(self, mock_make_request):
        """Test that --dry-run guarantees zero write/mutation API calls."""
        dist_res = alloc_module.distribute_license_config(
            billing_account="012345-6789AB-CDEF01",
            license_config_id="lic-cfg-001",
            project_number="123456789012",
            seat_count=5,
            token="dummy-token",
            central_project="billing-project",
            dry_run=True
        )
        self.assertEqual(dist_res, {})
        mock_make_request.assert_not_called()


class TestPlanGuard(unittest.TestCase):
    """Test cases for scripts/plan_guard.py."""

    def test_plan_guard_rejects_delete_action(self):
        """Plan with delete action must be rejected with exit code 1."""
        plan_data = {
            "resource_changes": [
                {
                    "address": "google_project.projects[\"prod\"]",
                    "type": "google_project",
                    "change": {"actions": ["delete"]}
                }
            ]
        }
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(plan_data, f)
            plan_file = f.name

        try:
            exit_code = plan_guard_module.guard_plan(json_file=plan_file, allow_destroy=False)
            self.assertEqual(exit_code, 1, "Expected plan_guard to return 1 on delete")
        finally:
            if os.path.exists(plan_file):
                os.remove(plan_file)

    def test_plan_guard_rejects_replace_action(self):
        """Plan with delete+create replacement must be rejected with exit code 1."""
        plan_data = {
            "resource_changes": [
                {
                    "address": "google_discovery_engine_search_engine.engines[\"prod\"]",
                    "type": "google_discovery_engine_search_engine",
                    "change": {"actions": ["delete", "create"]}
                }
            ]
        }
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(plan_data, f)
            plan_file = f.name

        try:
            exit_code = plan_guard_module.guard_plan(json_file=plan_file, allow_destroy=False)
            self.assertEqual(exit_code, 1, "Expected plan_guard to return 1 on replace")
        finally:
            if os.path.exists(plan_file):
                os.remove(plan_file)

    def test_plan_guard_allows_destructive_with_override(self):
        """Destructive changes must be permitted when allow_destroy=True."""
        plan_data = {
            "resource_changes": [
                {
                    "address": "google_project.projects[\"prod\"]",
                    "type": "google_project",
                    "change": {"actions": ["delete"]}
                }
            ]
        }
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(plan_data, f)
            plan_file = f.name

        try:
            exit_code = plan_guard_module.guard_plan(json_file=plan_file, allow_destroy=True)
            self.assertEqual(exit_code, 0, "Expected plan_guard to return 0 when allow_destroy=True")
        finally:
            if os.path.exists(plan_file):
                os.remove(plan_file)

    def test_plan_guard_allows_pure_create_update(self):
        """Plan with only create and update actions must pass cleanly."""
        plan_data = {
            "resource_changes": [
                {
                    "address": "google_project.projects[\"prod\"]",
                    "type": "google_project",
                    "change": {"actions": ["create"]}
                },
                {
                    "address": "google_discovery_engine_acl_config.idp[\"prod\"]",
                    "type": "google_discovery_engine_acl_config",
                    "change": {"actions": ["update"]}
                }
            ]
        }
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(plan_data, f)
            plan_file = f.name

        try:
            exit_code = plan_guard_module.guard_plan(json_file=plan_file, allow_destroy=False)
            self.assertEqual(exit_code, 0, "Expected plan_guard to return 0 for create/update")
        finally:
            if os.path.exists(plan_file):
                os.remove(plan_file)

    def test_plan_guard_allows_no_op(self):
        """Plan with only no-op actions must pass cleanly with exit code 0."""
        plan_data = {
            "resource_changes": [
                {
                    "address": "google_project.projects[\"prod\"]",
                    "type": "google_project",
                    "change": {"actions": ["no-op"]}
                }
            ]
        }
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(plan_data, f)
            plan_file = f.name

        try:
            exit_code = plan_guard_module.guard_plan(json_file=plan_file, allow_destroy=False)
            self.assertEqual(exit_code, 0, "Expected plan_guard to return 0 for no-op")
        finally:
            if os.path.exists(plan_file):
                os.remove(plan_file)

    def test_plan_guard_rejects_replace_create_delete(self):
        """Plan with create+delete replacement order must be rejected with exit code 1."""
        plan_data = {
            "resource_changes": [
                {
                    "address": "google_discovery_engine_search_engine.engines[\"prod\"]",
                    "type": "google_discovery_engine_search_engine",
                    "change": {"actions": ["create", "delete"]}
                }
            ]
        }
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(plan_data, f)
            plan_file = f.name

        try:
            exit_code = plan_guard_module.guard_plan(json_file=plan_file, allow_destroy=False)
            self.assertEqual(exit_code, 1, "Expected plan_guard to return 1 on replace (create, delete)")
        finally:
            if os.path.exists(plan_file):
                os.remove(plan_file)


class TestStatusPhaseDetection(unittest.TestCase):
    """Test cases for status.py phase detection and exit codes."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.tools_patcher = patch("scripts.status.check_cli_tools", return_value=[])
        self.tools_patcher.start()

    def tearDown(self):
        self.tools_patcher.stop()
        self.temp_dir.cleanup()

    def _create_tfvars(self, data):
        tfvars_path = os.path.join(self.temp_dir.name, "terraform.tfvars")
        with open(tfvars_path, "w", encoding="utf-8") as f:
            for k, v in data.items():
                if isinstance(v, bool):
                    f.write(f'{k} = {"true" if v else "false"}\n')
                elif isinstance(v, list):
                    items = ", ".join(f'"{i}"' for i in v)
                    f.write(f'{k} = [{items}]\n')
                elif isinstance(v, dict):
                    entries = []
                    for mk, mv in v.items():
                        if isinstance(mv, list):
                            items_str = ", ".join(f'"{i}"' for i in mv)
                            entries.append(f'{mk} = [{items_str}]')
                        elif isinstance(mv, str):
                            entries.append(f'{mk} = "{mv}"')
                        elif isinstance(mv, bool):
                            entries.append(f'{mk} = {"true" if mv else "false"}')
                        elif mv is None:
                            entries.append(f'{mk} = null')
                        else:
                            entries.append(f'{mk} = {mv}')
                    f.write(f'{k} = {{\n  {",\n  ".join(entries)}\n}}\n')
                elif v is None:
                    f.write(f'{k} = null\n')
                else:
                    f.write(f'{k} = "{v}"\n')
        return tfvars_path

    def _create_state(self, project_ids=None, search_engines=None, assistants=None, foreign_projects=None, connectors=None):
        state_path = os.path.join(self.temp_dir.name, "terraform.tfstate")
        state_data = {
            "version": 4,
            "terraform_version": "1.14.8",
            "resources": [],
            "outputs": {}
        }

        # Add resources
        if foreign_projects:
            for fpid in foreign_projects:
                state_data["resources"].append({
                    "type": "google_project",
                    "name": "projects",
                    "instances": [{"attributes": {"project_id": fpid}}]
                })

        if connectors:
            instances = []
            for c_key in connectors:
                instances.append({
                    "index_key": c_key,
                    "attributes": {"data_source": c_key.split("-")[-1]}
                })
            state_data["resources"].append({
                "type": "google_discovery_engine_data_connector",
                "name": "connectors",
                "instances": instances
            })

        # Add outputs
        if project_ids:
            state_data["outputs"]["project_ids"] = {"value": project_ids}
        if search_engines:
            state_data["outputs"]["search_engine_names"] = {"value": search_engines}
        if assistants:
            state_data["outputs"]["assistant_names"] = {"value": assistants}

        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(state_data, f)
        return state_path

    def test_status_missing_tfvars_fails(self):
        """Missing terraform.tfvars must report Phase 0 and exit code 1."""
        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=os.path.join(self.temp_dir.name, "non_existent.tfvars"),
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 1)
        self.assertEqual(status["phase"], 0)
        self.assertEqual(status["handoff_template"], "inputs")

    @patch("scripts.status.check_identity")
    def test_status_missing_identity_fails(self, mock_check_id):
        """Unauthenticated environment must report Phase 0, identity blocker, and exit code 1."""
        mock_check_id.return_value = (False, None)
        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            skip_auth_check=False
        )
        self.assertEqual(status["exit_code"], 1)
        self.assertEqual(status["phase"], 0)
        self.assertEqual(status["handoff_template"], "identity")
        self.assertIn("No active Google Cloud credentials", status["blockers"][0])

    def test_status_legacy_workspace_state_triggers_mismatch(self):
        """Legacy state fixture with foreign projects must trigger state mismatch against fresh tfvars."""
        legacy_state_path = self._create_state(
            foreign_projects=["legacy-workspace-non-prod", "legacy-workspace-prod"]
        )

        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod", "prod"]
        })

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=legacy_state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 1)
        self.assertEqual(status["handoff_template"], "state_mismatch")
        self.assertIn("CRITICAL STATE MISMATCH", status["blockers"][0])

    def test_status_state_mismatch_fails_loudly(self):
        """Foreign project IDs in state must trigger state mismatch blocker with exit code 1."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod", "prod"]
        })
        state_path = self._create_state(foreign_projects=["foreign-old-affiliate-1", "foreign-old-affiliate-2"])

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 1)
        self.assertEqual(status["handoff_template"], "state_mismatch")
        self.assertIn("CRITICAL STATE MISMATCH", status["blockers"][0])

    def test_status_phase_1_ready(self):
        """Valid tfvars and no state outputs must indicate Stage 1 foundation ready with exit code 0."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod", "prod"],
            "enable_connectors": False
        })
        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=os.path.join(self.temp_dir.name, "non_existent.tfstate"),
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 0)
        self.assertEqual(status["phase"], 1)
        self.assertEqual(status["phase_name"], "foundation_apply")

    def test_status_phase_2_dwd_human_gate(self):
        """Foundation outputs present but enable_connectors=false must trigger Stage 2 human gate (exit 2)."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod", "prod"],
            "enable_connectors": False
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod", "prod": "testcust-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 2)
        self.assertEqual(status["phase"], 2)
        self.assertEqual(status["handoff_template"], "dwd")

    def test_status_phase_3_ready(self):
        """enable_connectors=true and engines missing must indicate Stage 3 ready with exit code 0."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod", "prod"],
            "enable_connectors": True
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod", "prod": "testcust-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 0)
        self.assertEqual(status["phase"], 3)
        self.assertEqual(status["phase_name"], "connectors_and_engines_apply")

    def test_status_phase_4_subscription_gate(self):
        """Engines complete but subscription IDs missing must trigger Stage 4 subscription gate (exit 2)."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod", "prod"],
            "enable_connectors": True,
            "license_config_id": "",
            "subscription_id": ""
        })
        state_path = self._create_state(
            project_ids={"non-prod": "testcust-non-prod", "prod": "testcust-prod"},
            search_engines={"non-prod": "eng-1", "prod": "eng-2"},
            assistants={"non-prod": "asst-1", "prod": "asst-2"},
            connectors=[
                "non-prod-google_mail", "non-prod-google_calendar", "non-prod-google_drive", "non-prod-google_chat",
                "prod-google_mail", "prod-google_calendar", "prod-google_drive", "prod-google_chat",
            ],
        )

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 2)
        self.assertEqual(status["phase"], 4)
        self.assertEqual(status["handoff_template"], "subscription")

    def test_status_phase_2_jira_human_gate_when_instance_uri_placeholder(self):
        """enable_jira_connector=true with missing or placeholder instance_uri must trigger Stage 2 jira gate (exit 2)."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod", "prod"],
            "enable_connectors": True,
            "enable_jira_connector": True,
            "jira_config": {
                "instance_uri": "https://example.atlassian.net",
                "data_source": "jira"
            }
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod", "prod": "testcust-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 2)
        self.assertEqual(status["phase"], 2)
        self.assertEqual(status["handoff_template"], "jira")
        self.assertIn("jira", status["blockers"][0].lower())

    def test_status_phase_2_jira_only_gate_when_workspace_connectors_disabled(self):
        """Jira-only deployment (enable_connectors=false, enable_jira_connector=true) with placeholder URI must trigger jira gate, NOT DWD gate."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod", "prod"],
            "enable_connectors": False,
            "enable_jira_connector": True,
            "jira_config": {
                "instance_uri": "https://example.atlassian.net",
                "data_source": "jira"
            }
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod", "prod": "testcust-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 2)
        self.assertEqual(status["phase"], 2)
        self.assertEqual(status["handoff_template"], "jira")
        self.assertIn("jira", status["blockers"][0].lower())

    def test_status_phase_3_ready_jira_only_with_valid_uri(self):
        """Jira-only deployment (enable_connectors=false, enable_jira_connector=true) with valid URI must advance to Phase 3 (exit 0)."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod", "prod"],
            "enable_connectors": False,
            "enable_jira_connector": True,
            "jira_config": {
                "instance_uri": "https://custom-team.atlassian.net",
                "data_source": "jira"
            }
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod", "prod": "testcust-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 0)
        self.assertEqual(status["phase"], 3)
        self.assertEqual(status["phase_name"], "connectors_and_engines_apply")

    def test_status_phase_3_ready_with_valid_jira(self):
        """enable_jira_connector=true and enable_connectors=true with valid instance_uri must indicate Stage 3 ready (exit 0)."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod", "prod"],
            "enable_connectors": True,
            "enable_jira_connector": True,
            "jira_config": {
                "instance_uri": "https://custom-team.atlassian.net",
                "data_source": "jira"
            }
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod", "prod": "testcust-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 0)
        self.assertEqual(status["phase"], 3)
        self.assertEqual(status["phase_name"], "connectors_and_engines_apply")

    def test_status_phase_3_stays_when_jira_connector_missing_from_state(self):
        """When workspace connectors exist in state but jira connector is missing, status must stay in Phase 3."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["prod"],
            "enable_connectors": True,
            "enable_jira_connector": True,
            "jira_config": {
                "instance_uri": "https://custom-team.atlassian.net",
                "data_source": "jira"
            }
        })
        # State has project_ids, search_engines, assistants, and workspace data_connector_names, but no prod-jira
        state_path = self._create_state(
            project_ids={"prod": "testcust-prod"},
            search_engines={"prod": "projects/123/locations/global/collections/default_collection/engines/engine-1"},
            assistants={"prod": "projects/123/locations/global/collections/default_collection/engines/engine-1/assistants/default_assistant"}
        )
        # Add data_connector_names output with only prod-google_mail
        with open(state_path, "r", encoding="utf-8") as f:
            st = json.load(f)
        st["outputs"]["data_connector_names"] = {
            "value": {
                "prod-google_mail": "projects/123/locations/global/collections/mail-col/dataConnector"
            }
        }
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(st, f)

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 0)
        self.assertEqual(status["phase"], 3)
        self.assertEqual(status["phase_name"], "connectors_and_engines_apply")

    def test_parse_tfvars_preserves_nested_jira_config_types(self):
        """parse_tfvars must parse booleans, lists, and strings inside jira_config without clobbering."""
        raw_tfvars = {
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "enable_jira_connector": True,
            "jira_auth_type": "OAUTH",
            "jira_config": {
                "instance_uri": "https://custom.atlassian.net",
                "instance_id": "11111111-2222-3333-4444-555555555555",
                "static_ip_enabled": False,
                "enable_actions": True,
                "entities": ["project", "issue", "comment"]
            }
        }
        tfvars_path = self._create_tfvars(raw_tfvars)
        parsed = prism_config_module.read_config(tfvars_path)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.get("jira_auth_type"), "OAUTH")
        cfg = parsed.get("jira_config", {})
        self.assertEqual(cfg.get("instance_uri"), "https://custom.atlassian.net")
        self.assertEqual(cfg.get("instance_id"), "11111111-2222-3333-4444-555555555555")
        self.assertIs(cfg.get("static_ip_enabled"), False)
        self.assertIs(cfg.get("enable_actions"), True)
        self.assertEqual(cfg.get("entities"), ["project", "issue", "comment"])

    def test_status_phase_2_jira_rejects_data_ingestion_mode(self):
        """enable_jira_connector=true with DATA_INGESTION mode must trigger Stage 2 jira gate (exit 2)."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod"],
            "enable_connectors": True,
            "enable_jira_connector": True,
            "jira_config": {
                "instance_uri": "https://custom-team.atlassian.net",
                "connector_modes": ["DATA_INGESTION"]
            }
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 2)
        self.assertEqual(status["phase"], 2)
        self.assertEqual(status["handoff_template"], "jira")
        self.assertIn("FEDERATED", status["blockers"][0])

    def test_status_phase_2_jira_rejects_basic_auth_on_atlassian_cloud(self):
        """enable_jira_connector=true with BASIC_AUTH/API_TOKEN against *.atlassian.net must trigger Stage 2 jira gate (exit 2)."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod"],
            "enable_connectors": True,
            "enable_jira_connector": True,
            "jira_auth_type": "API_TOKEN",
            "jira_config": {
                "instance_uri": "https://custom-team.atlassian.net",
                "connector_modes": ["FEDERATED"]
            }
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 2)
        self.assertEqual(status["phase"], 2)
        self.assertEqual(status["handoff_template"], "jira")
        self.assertIn("OAuth 2.0", status["blockers"][0])

    def test_status_phase_2_confluence_human_gate_when_instance_uri_placeholder(self):
        """enable_confluence_connector=true with missing or placeholder instance_uri must trigger Stage 2 confluence gate (exit 2)."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod", "prod"],
            "enable_connectors": True,
            "enable_confluence_connector": True,
            "confluence_config": {
                "instance_uri": "https://example.atlassian.net",
                "data_source": "confluence"
            }
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod", "prod": "testcust-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 2)
        self.assertEqual(status["phase"], 2)
        self.assertEqual(status["handoff_template"], "confluence")
        self.assertIn("confluence", status["blockers"][0].lower())

    def test_status_phase_2_confluence_only_gate_when_workspace_connectors_disabled(self):
        """Confluence-only deployment (enable_connectors=false, enable_confluence_connector=true) with placeholder URI must trigger confluence gate, NOT DWD gate."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod", "prod"],
            "enable_connectors": False,
            "enable_confluence_connector": True,
            "confluence_config": {
                "instance_uri": "https://example.atlassian.net",
                "data_source": "confluence"
            }
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod", "prod": "testcust-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 2)
        self.assertEqual(status["phase"], 2)
        self.assertEqual(status["handoff_template"], "confluence")
        self.assertIn("confluence", status["blockers"][0].lower())

    def test_status_phase_3_ready_confluence_only_with_valid_uri(self):
        """Confluence-only deployment (enable_connectors=false, enable_confluence_connector=true) with valid URI must advance to Phase 3 (exit 0)."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod", "prod"],
            "enable_connectors": False,
            "enable_confluence_connector": True,
            "confluence_config": {
                "instance_uri": "https://custom-team.atlassian.net",
                "data_source": "confluence"
            }
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod", "prod": "testcust-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 0)
        self.assertEqual(status["phase"], 3)
        self.assertEqual(status["phase_name"], "connectors_and_engines_apply")

    def test_status_phase_3_ready_confluence_inherits_jira_instance_uri(self):
        """Confluence must inherit Jira's instance_uri when confluence_config.instance_uri is omitted and advance to Phase 3 (exit 0)."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod", "prod"],
            "enable_connectors": True,
            "enable_jira_connector": True,
            "enable_confluence_connector": True,
            "jira_config": {
                "instance_uri": "https://custom-team.atlassian.net",
                "data_source": "jira"
            },
            "confluence_config": {}
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod", "prod": "testcust-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 0)
        self.assertEqual(status["phase"], 3)
        self.assertEqual(status["phase_name"], "connectors_and_engines_apply")

    def test_status_phase_3_stays_when_confluence_connector_missing_from_state(self):
        """When workspace connectors exist in state but confluence connector is missing, status must stay in Phase 3."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["prod"],
            "enable_connectors": True,
            "enable_confluence_connector": True,
            "confluence_config": {
                "instance_uri": "https://custom-team.atlassian.net",
                "data_source": "confluence"
            }
        })
        state_path = self._create_state(
            project_ids={"prod": "testcust-prod"},
            search_engines={"prod": "projects/123/locations/global/collections/default_collection/engines/engine-1"},
            assistants={"prod": "projects/123/locations/global/collections/default_collection/engines/engine-1/assistants/default_assistant"}
        )
        with open(state_path, "r", encoding="utf-8") as f:
            st = json.load(f)
        st["outputs"]["data_connector_names"] = {
            "value": {
                "prod-google_mail": "projects/123/locations/global/collections/mail-col/dataConnector"
            }
        }
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(st, f)

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 0)
        self.assertEqual(status["phase"], 3)
        self.assertEqual(status["phase_name"], "connectors_and_engines_apply")

    def test_parse_tfvars_preserves_nested_confluence_config_types(self):
        """parse_tfvars must parse booleans, lists, and strings inside confluence_config without clobbering."""
        raw_tfvars = {
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "enable_confluence_connector": True,
            "confluence_auth_type": "OAUTH",
            "confluence_config": {
                "instance_uri": "https://custom.atlassian.net",
                "connector_modes": ["FEDERATED"],
                "entities": ["space", "page", "blog", "attachment", "comment"],
                "space_keys_include": ["ENG", "PROD"]
            }
        }
        tfvars_path = self._create_tfvars(raw_tfvars)
        parsed = prism_config_module.read_config(tfvars_path)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.get("confluence_auth_type"), "OAUTH")
        cfg = parsed.get("confluence_config", {})
        self.assertEqual(cfg.get("instance_uri"), "https://custom.atlassian.net")
        self.assertEqual(cfg.get("connector_modes"), ["FEDERATED"])
        self.assertEqual(cfg.get("entities"), ["space", "page", "blog", "attachment", "comment"])
        self.assertEqual(cfg.get("space_keys_include"), ["ENG", "PROD"])

    def test_status_phase_2_confluence_rejects_data_ingestion_mode(self):
        """enable_confluence_connector=true with DATA_INGESTION mode must trigger Stage 2 confluence gate (exit 2)."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod"],
            "enable_connectors": True,
            "enable_confluence_connector": True,
            "confluence_config": {
                "instance_uri": "https://custom-team.atlassian.net",
                "connector_modes": ["DATA_INGESTION"]
            }
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 2)
        self.assertEqual(status["phase"], 2)
        self.assertEqual(status["handoff_template"], "confluence")
        self.assertIn("FEDERATED", status["blockers"][0])

    def test_status_phase_2_confluence_rejects_basic_auth_on_atlassian_cloud(self):
        """enable_confluence_connector=true with BASIC_AUTH/API_TOKEN against *.atlassian.net must trigger Stage 2 confluence gate (exit 2)."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod"],
            "enable_connectors": True,
            "enable_confluence_connector": True,
            "confluence_auth_type": "API_TOKEN",
            "confluence_config": {
                "instance_uri": "https://custom-team.atlassian.net",
                "connector_modes": ["FEDERATED"]
            }
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 2)
        self.assertEqual(status["phase"], 2)
        self.assertEqual(status["handoff_template"], "confluence")
        self.assertIn("OAuth 2.0", status["blockers"][0])

    def test_status_phase_3_ready_people_directory_only(self):
        """People Directory deployment (enable_connectors=false, enable_jira_connector=false, enable_people_directory_connector=true) must advance to Phase 3 (exit 0)."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod", "prod"],
            "enable_connectors": False,
            "enable_jira_connector": False,
            "enable_people_directory_connector": True
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod", "prod": "testcust-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 0)
        self.assertEqual(status["phase"], 3)
        self.assertEqual(status["phase_name"], "connectors_and_engines_apply")

    def test_status_phase_3_stays_when_people_directory_connector_missing_from_state(self):
        """When search engines exist in state but people-directory connector is missing, status must stay in Phase 3."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["prod"],
            "enable_connectors": False,
            "enable_jira_connector": False,
            "enable_people_directory_connector": True
        })
        state_path = self._create_state(
            project_ids={"prod": "testcust-prod"},
            search_engines={"prod": "projects/123/locations/global/collections/default_collection/engines/engine-1"},
            assistants={"prod": "projects/123/locations/global/collections/default_collection/engines/engine-1/assistants/default_assistant"}
        )
        with open(state_path, "r", encoding="utf-8") as f:
            st = json.load(f)
        st["outputs"]["data_connector_names"] = {
            "value": {
                "prod-google_mail": "projects/123/locations/global/collections/mail-col/dataConnector"
            }
        }
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(st, f)

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 0)
        self.assertEqual(status["phase"], 3)
        self.assertEqual(status["phase_name"], "connectors_and_engines_apply")

    def test_parse_tfvars_preserves_nested_people_directory_config_types(self):
        """parse_tfvars must parse booleans, lists, and strings inside people_directory_config without clobbering."""
        raw_tfvars = {
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "enable_people_directory_connector": True,
            "people_directory_config": {
                "data_source": "google_people_directory",
                "collection_id": "people-directory-collection",
                "include_suspended_users": False,
                "org_units_include": ["/Employees", "/Contractors"],
                "custom_schemas_include": ["Skills"],
                "refresh_interval": "86400s",
                "sync_mode": "INCREMENTAL",
                "entities": ["user_profile", "reporting_hierarchy"]
            }
        }
        tfvars_path = self._create_tfvars(raw_tfvars)
        parsed = prism_config_module.read_config(tfvars_path)
        self.assertIsNotNone(parsed)
        self.assertIs(parsed.get("enable_people_directory_connector"), True)
        cfg = parsed.get("people_directory_config", {})
        self.assertEqual(cfg.get("data_source"), "google_people_directory")
        self.assertEqual(cfg.get("collection_id"), "people-directory-collection")
        self.assertIs(cfg.get("include_suspended_users"), False)
        self.assertEqual(cfg.get("org_units_include"), ["/Employees", "/Contractors"])
        self.assertEqual(cfg.get("custom_schemas_include"), ["Skills"])
        self.assertEqual(cfg.get("sync_mode"), "INCREMENTAL")
        self.assertEqual(cfg.get("entities"), ["user_profile", "reporting_hierarchy"])

    def test_status_phase_2_slack_human_gate_when_config_placeholder(self):
        """enable_slack_connector=true with missing or placeholder instance_uri/team_id must trigger Stage 2 slack gate (exit 2)."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod", "prod"],
            "enable_connectors": True,
            "enable_slack_connector": True,
            "slack_config": {
                "instance_uri": "https://example.slack.com",
                "team_id": "T00000000",
                "data_source": "slack"
            }
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod", "prod": "testcust-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 2)
        self.assertEqual(status["phase"], 2)
        self.assertEqual(status["handoff_template"], "slack")
        self.assertIn("slack", status["blockers"][0].lower())

    def test_status_phase_2_slack_rejects_data_ingestion_mode(self):
        """enable_slack_connector=true with DATA_INGESTION mode must trigger Stage 2 slack gate (exit 2)."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod"],
            "enable_connectors": True,
            "enable_slack_connector": True,
            "slack_config": {
                "instance_uri": "https://custom-team.slack.com",
                "connector_modes": ["DATA_INGESTION"]
            }
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 2)
        self.assertEqual(status["phase"], 2)
        self.assertEqual(status["handoff_template"], "slack")
        self.assertIn("FEDERATED", status["blockers"][0])

    def test_status_phase_2_slack_only_gate_when_workspace_connectors_disabled(self):
        """Slack-only deployment (enable_connectors=false, enable_slack_connector=true) with placeholder URI must trigger slack gate, NOT DWD gate."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod", "prod"],
            "enable_connectors": False,
            "enable_slack_connector": True,
            "slack_config": {
                "instance_uri": "https://example.slack.com",
                "team_id": "T00000000",
                "data_source": "slack"
            }
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod", "prod": "testcust-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 2)
        self.assertEqual(status["phase"], 2)
        self.assertEqual(status["handoff_template"], "slack")
        self.assertIn("slack", status["blockers"][0].lower())

    def test_status_phase_3_ready_slack_only_with_valid_config(self):
        """Slack-only deployment (enable_connectors=false, enable_slack_connector=true) with valid URI/team_id must advance to Phase 3 (exit 0)."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod", "prod"],
            "enable_connectors": False,
            "enable_slack_connector": True,
            "slack_config": {
                "instance_uri": "https://custom-team.slack.com",
                "team_id": "T01234567",
                "data_source": "slack"
            }
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod", "prod": "testcust-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 0)
        self.assertEqual(status["phase"], 3)
        self.assertEqual(status["phase_name"], "connectors_and_engines_apply")

    def test_status_phase_3_stays_when_slack_connector_missing_from_state(self):
        """When workspace connectors exist in state but slack connector is missing, status must stay in Phase 3."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["prod"],
            "enable_connectors": True,
            "enable_slack_connector": True,
            "slack_config": {
                "instance_uri": "https://custom-team.slack.com",
                "team_id": "T01234567",
                "data_source": "slack"
            }
        })
        state_path = self._create_state(
            project_ids={"prod": "testcust-prod"},
            search_engines={"prod": "projects/123/locations/global/collections/default_collection/engines/engine-1"},
            assistants={"prod": "projects/123/locations/global/collections/default_collection/engines/engine-1/assistants/default_assistant"}
        )
        with open(state_path, "r", encoding="utf-8") as f:
            st = json.load(f)
        st["outputs"]["data_connector_names"] = {
            "value": {
                "prod-google_mail": "projects/123/locations/global/collections/mail-col/dataConnector"
            }
        }
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(st, f)

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 0)
        self.assertEqual(status["phase"], 3)
        self.assertEqual(status["phase_name"], "connectors_and_engines_apply")

    def test_parse_tfvars_preserves_nested_slack_config_types(self):
        """parse_tfvars must parse booleans, lists, and strings inside slack_config without clobbering."""
        raw_tfvars = {
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "enable_slack_connector": True,
            "slack_auth_type": "OAUTH",
            "slack_config": {
                "instance_uri": "https://custom.slack.com",
                "team_id": "T01234567",
                "include_private_channels": False,
                "enable_actions": True,
                "channels_include": ["C01111111", "C02222222"],
                "entities": ["conversation", "message", "file"]
            }
        }
        tfvars_path = self._create_tfvars(raw_tfvars)
        parsed = prism_config_module.read_config(tfvars_path)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.get("slack_auth_type"), "OAUTH")
        cfg = parsed.get("slack_config", {})
        self.assertEqual(cfg.get("instance_uri"), "https://custom.slack.com")
        self.assertEqual(cfg.get("team_id"), "T01234567")
        self.assertIs(cfg.get("include_private_channels"), False)
        self.assertIs(cfg.get("enable_actions"), True)
        self.assertEqual(cfg.get("channels_include"), ["C01111111", "C02222222"])
        self.assertEqual(cfg.get("entities"), ["conversation", "message", "file"])

    @patch("subprocess.check_output", side_effect=subprocess.CalledProcessError(1, "terraform"))
    def test_print_slack_checklist_fallback_defaults(self, _mock_tf):
        """print_slack_checklist fallback must emit v3 OAUTH and conversation/message/file entities."""
        import io
        from contextlib import redirect_stdout

        prev_cwd = os.getcwd()
        os.chdir(self.temp_dir.name)
        try:
            self._create_tfvars({
                "customer_id": "testcust",
                "environments": ["prod"],
                "slack_config": {
                    "instance_uri": "https://custom.slack.com",
                    "team_id": "T01234567"
                }
            })
            from contextlib import redirect_stdout
            buf = io.StringIO()
            with redirect_stdout(buf):
                status_module.print_slack_checklist()
            out = json.loads(buf.getvalue())
            self.assertIn("prod", out)
            self.assertEqual(out["prod"]["auth_type"], "OAUTH")
            self.assertEqual(out["prod"]["data_source_version"], 3)
            self.assertEqual(out["prod"]["entities"], ["conversation", "message", "file"])
        finally:
            os.chdir(prev_cwd)

    def test_status_phase_2_hubspot_rejects_data_ingestion_mode(self):
        """enable_hubspot_connector=true with DATA_INGESTION mode must trigger Stage 2 hubspot gate (exit 2)."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod"],
            "enable_connectors": True,
            "enable_hubspot_connector": True,
            "hubspot_config": {
                "instance_uri": "https://api.hubapi.com",
                "connector_modes": ["DATA_INGESTION"]
            }
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 2)
        self.assertEqual(status["phase"], 2)
        self.assertEqual(status["handoff_template"], "hubspot")
        self.assertIn("FEDERATED", status["blockers"][0])

    def test_status_phase_2_hubspot_only_gate_when_disabled(self):
        """Planned hubspot connector when enable_hubspot_connector=false must trigger hubspot gate (exit 2)."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod", "prod"],
            "planned_connectors": ["hubspot"],
            "enable_connectors": False,
            "enable_hubspot_connector": False
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod", "prod": "testcust-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 2)
        self.assertEqual(status["phase"], 2)
        self.assertEqual(status["handoff_template"], "hubspot")
        self.assertIn("hubspot", status["blockers"][0].lower())

    def test_status_phase_3_ready_hubspot_only(self):
        """HubSpot-only deployment (enable_connectors=false, enable_hubspot_connector=true) must advance to Phase 3 (exit 0)."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["non-prod", "prod"],
            "enable_connectors": False,
            "enable_hubspot_connector": True,
            "hubspot_config": {
                "instance_uri": "https://api.hubapi.com",
                "data_source": "hubspot",
                "connector_modes": ["FEDERATED"]
            }
        })
        state_path = self._create_state(project_ids={"non-prod": "testcust-non-prod", "prod": "testcust-prod"})

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 0)
        self.assertEqual(status["phase"], 3)
        self.assertEqual(status["phase_name"], "connectors_and_engines_apply")

    def test_status_phase_3_stays_when_hubspot_connector_missing_from_state(self):
        """When workspace connectors exist in state but hubspot connector is missing, status must stay in Phase 3."""
        tfvars_path = self._create_tfvars({
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "environments": ["prod"],
            "enable_connectors": True,
            "enable_hubspot_connector": True,
            "hubspot_config": {
                "instance_uri": "https://api.hubapi.com",
                "data_source": "hubspot"
            }
        })
        state_path = self._create_state(
            project_ids={"prod": "testcust-prod"},
            search_engines={"prod": "projects/123/locations/global/collections/default_collection/engines/engine-1"},
            assistants={"prod": "projects/123/locations/global/collections/default_collection/engines/engine-1/assistants/default_assistant"}
        )
        with open(state_path, "r", encoding="utf-8") as f:
            st = json.load(f)
        st["outputs"]["data_connector_names"] = {
            "value": {
                "prod-google_mail": "projects/123/locations/global/collections/mail-col/dataConnector"
            }
        }
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(st, f)

        status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            state_path=state_path,
            skip_auth_check=True
        )
        self.assertEqual(status["exit_code"], 0)
        self.assertEqual(status["phase"], 3)
        self.assertEqual(status["phase_name"], "connectors_and_engines_apply")

    def test_parse_tfvars_preserves_nested_hubspot_config_types(self):
        """parse_tfvars must parse booleans, lists, and strings inside hubspot_config without clobbering."""
        raw_tfvars = {
            "customer_id": "testcust",
            "customer_name": "Test Customer",
            "company_domain": "testcust.org",
            "workspace_customer_id": "C09999999",
            "billing_account": "012345-6789AB-CDEF01",
            "enable_hubspot_connector": True,
            "hubspot_auth_type": "SERVICE_KEY",
            "hubspot_config": {
                "instance_uri": "https://api.hubapi.com",
                "portal_id": "12345678",
                "collection_id": "hubspot-federated-collection",
                "connector_modes": ["FEDERATED"],
                "static_ip_enabled": False,
                "entities": ["contacts", "companies", "deals", "tickets"]
            }
        }
        tfvars_path = self._create_tfvars(raw_tfvars)
        parsed = prism_config_module.read_config(tfvars_path)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.get("hubspot_auth_type"), "SERVICE_KEY")
        cfg = parsed.get("hubspot_config", {})
        self.assertEqual(cfg.get("instance_uri"), "https://api.hubapi.com")
        self.assertEqual(cfg.get("portal_id"), "12345678")
        self.assertEqual(cfg.get("collection_id"), "hubspot-federated-collection")
        self.assertEqual(cfg.get("connector_modes"), ["FEDERATED"])
        self.assertIs(cfg.get("static_ip_enabled"), False)
        self.assertEqual(cfg.get("entities"), ["contacts", "companies", "deals", "tickets"])

    @patch("subprocess.check_output", side_effect=subprocess.CalledProcessError(1, "terraform"))
    def test_print_hubspot_checklist_fallback_defaults(self, _mock_tf):
        """print_hubspot_checklist fallback must emit SERVICE_KEY auth_type, FEDERATED mode, and CRM entities."""
        import io
        from contextlib import redirect_stdout

        prev_cwd = os.getcwd()
        os.chdir(self.temp_dir.name)
        try:
            self._create_tfvars({
                "customer_id": "testcust",
                "environments": ["prod"],
                "hubspot_config": {
                    "instance_uri": "https://api.hubapi.com",
                    "portal_id": "12345678"
                }
            })
            buf = io.StringIO()
            with redirect_stdout(buf):
                status_module.print_hubspot_checklist()
            out = json.loads(buf.getvalue())
            self.assertIn("prod", out)
            self.assertEqual(out["prod"]["auth_type"], "SERVICE_KEY")
            self.assertEqual(out["prod"]["data_source"], "hubspot")
            self.assertEqual(out["prod"]["connector_modes"], ["FEDERATED"])
            self.assertEqual(out["prod"]["entities"], ["contacts", "companies", "deals", "tickets"])
            self.assertFalse(out["prod"]["enable_actions"])
            self.assertEqual(out["prod"]["enabled_actions"], [])

            self._create_tfvars({
                "customer_id": "testcust",
                "environments": ["prod"],
                "hubspot_config": {
                    "instance_uri": "https://api.hubapi.com",
                    "portal_id": "12345678",
                    "enable_actions": True,
                }
            })
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                status_module.print_hubspot_checklist()
            out_actions = json.loads(buf2.getvalue())
            self.assertEqual(out_actions["prod"]["connector_modes"], ["FEDERATED", "ACTIONS"])
            self.assertTrue(out_actions["prod"]["enable_actions"])
            self.assertEqual(out_actions["prod"]["enabled_actions"], ["manage_crm_objects"])
            self.assertIn("crm.objects.contacts.write", out_actions["prod"]["required_scopes"])
            self.assertIn("crm.objects.deals.write", out_actions["prod"]["required_scopes"])

            self._create_tfvars({
                "customer_id": "testcust",
                "environments": ["prod"],
                "hubspot_auth_type": "OAUTH",
                "hubspot_config": {
                    "instance_uri": "https://api.hubapi.com",
                    "enable_actions": True,
                }
            })
            buf3 = io.StringIO()
            with redirect_stdout(buf3):
                status_module.print_hubspot_checklist()
            out_oauth = json.loads(buf3.getvalue())
            self.assertEqual(out_oauth["prod"]["auth_type"], "OAUTH")
            self.assertIn("Google-Managed OAuth", out_oauth["prod"]["action_instructions"])
        finally:
            os.chdir(prev_cwd)


class TestVerifyConnectors(unittest.TestCase):
    """Test cases for verify.py multi-entity and third-party data connector inspection."""

    @patch("scripts.verify.make_request")
    def test_verify_check_data_connectors_multi_entity_jira(self, mock_make_request):
        """check_data_connectors must inspect multi-entity Jira connector and surface entities count and connectorModes."""
        def side_effect(url, **kwargs):
            if url.endswith("/collections"):
                return {
                    "collections": [
                        {"name": "projects/test-proj/locations/global/collections/jira-federated-collection"}
                    ]
                }
            elif url.endswith("/dataConnector"):
                return {
                    "name": "projects/test-proj/locations/global/collections/jira-federated-collection/dataConnector",
                    "dataSource": "jira",
                    "state": "STATE_ACTIVE",
                    "realtimeState": "STATE_ACTIVE",
                    "actionState": "STATE_ACTIVE",
                    "connectorModes": ["FEDERATED"],
                    "entities": [
                        {"entityName": "project"},
                        {"entityName": "issue"},
                        {"entityName": "attachment"},
                        {"entityName": "comment"},
                        {"entityName": "worklog"}
                    ]
                }
            return {}

        mock_make_request.side_effect = side_effect

        results = verify_module.check_data_connectors("test-proj", "global", "mock-token")
        self.assertEqual(len(results), 1)
        component, status, details = results[0]
        self.assertIn("Connector (jira)", component)
        self.assertEqual(status, "STATE_ACTIVE")
        self.assertIn("Modes: FEDERATED", details)
        self.assertIn("Entities: 5", details)
        self.assertIn("Realtime: STATE_ACTIVE", details)
        self.assertIn("ActionState: STATE_ACTIVE", details)

    @patch("scripts.verify.make_request")
    def test_verify_check_data_connectors_multi_entity_confluence(self, mock_make_request):
        """check_data_connectors must inspect Confluence connector and surface entities count and connectorModes."""
        def side_effect(url, **kwargs):
            if url.endswith("/collections"):
                return {
                    "collections": [
                        {"name": "projects/test-proj/locations/global/collections/confluence-federated-collection"}
                    ]
                }
            elif url.endswith("/dataConnector"):
                return {
                    "name": "projects/test-proj/locations/global/collections/confluence-federated-collection/dataConnector",
                    "dataSource": "confluence",
                    "state": "STATE_ACTIVE",
                    "realtimeState": "STATE_ACTIVE",
                    "actionState": "STATE_ACTIVE",
                    "connectorModes": ["FEDERATED"],
                    "entities": [
                        {"entityName": "space"},
                        {"entityName": "page"},
                        {"entityName": "blog"},
                        {"entityName": "attachment"},
                        {"entityName": "comment"}
                    ]
                }
            return {}

        mock_make_request.side_effect = side_effect

        results = verify_module.check_data_connectors("test-proj", "global", "mock-token")
        self.assertEqual(len(results), 1)
        component, status, details = results[0]
        self.assertIn("Connector (confluence)", component)
        self.assertEqual(status, "STATE_ACTIVE")
        self.assertIn("Modes: FEDERATED", details)
        self.assertIn("Entities: 5", details)
        self.assertIn("Realtime: STATE_ACTIVE", details)
        self.assertIn("ActionState: STATE_ACTIVE", details)

    @patch("scripts.verify.make_request")
    def test_verify_check_data_connectors_surfaces_errors_and_blocking(self, mock_make_request):
        """check_data_connectors must report ERROR status when connector errors exist and display blocking reasons."""
        def side_effect(url, **kwargs):
            if url.endswith("/collections"):
                return {
                    "collections": [
                        {"name": "projects/test-proj/locations/global/collections/jira-collection"}
                    ]
                }
            elif url.endswith("/dataConnector"):
                return {
                    "name": "projects/test-proj/locations/global/collections/jira-collection/dataConnector",
                    "dataSource": "jira",
                    "state": "STATE_ACTIVE",
                    "blockingReasons": ["ALLOWLIST_STATIC_IP"],
                    "errors": [{"code": 401, "message": "Unauthorized"}]
                }
            return {}

        mock_make_request.side_effect = side_effect

        results = verify_module.check_data_connectors("test-proj", "global", "mock-token")
        self.assertEqual(len(results), 1)
        component, status, details = results[0]
        self.assertEqual(status, "ERROR")
        self.assertIn("Blocking: ALLOWLIST_STATIC_IP", details)
        self.assertIn("Errors: 1", details)

    @patch("scripts.verify.make_request")
    def test_verify_check_data_connectors_warns_on_blocking_reasons_without_errors(self, mock_make_request):
        """check_data_connectors must report WARN status when connector has blockingReasons (e.g. ALLOWLIST_STATIC_IP) but no errors."""
        def side_effect(url, **kwargs):
            if url.endswith("/collections"):
                return {
                    "collections": [
                        {"name": "projects/test-proj/locations/global/collections/jira-collection"}
                    ]
                }
            elif url.endswith("/dataConnector"):
                return {
                    "name": "projects/test-proj/locations/global/collections/jira-collection/dataConnector",
                    "dataSource": "jira",
                    "state": "STATE_ACTIVE",
                    "blockingReasons": ["ALLOWLIST_STATIC_IP"],
                    "errors": []
                }
            return {}

        mock_make_request.side_effect = side_effect

        results = verify_module.check_data_connectors("test-proj", "global", "mock-token")
        self.assertEqual(len(results), 1)
        component, status, details = results[0]
        self.assertEqual(status, "WARN")
        self.assertIn("Blocking: ALLOWLIST_STATIC_IP", details)

    @patch("scripts.verify.make_request")
    def test_verify_check_data_connectors_initialization_failed_reports_error(self, mock_make_request):
        """check_data_connectors must report ERROR status when connector state is INITIALIZATION_FAILED."""
        def side_effect(url, **kwargs):
            if url.endswith("/collections"):
                return {
                    "collections": [
                        {"name": "projects/test-proj/locations/global/collections/jira-collection"}
                    ]
                }
            elif url.endswith("/dataConnector"):
                return {
                    "name": "projects/test-proj/locations/global/collections/jira-collection/dataConnector",
                    "dataSource": "jira",
                    "state": "INITIALIZATION_FAILED",
                    "errors": []
                }
            return {}

        mock_make_request.side_effect = side_effect

        results = verify_module.check_data_connectors("test-proj", "global", "mock-token")
        self.assertEqual(len(results), 1)
        component, status, details = results[0]
        self.assertEqual(status, "ERROR")

    @patch("scripts.verify.make_request")
    def test_verify_check_data_connectors_multi_entity_slack(self, mock_make_request):
        """check_data_connectors must inspect multi-entity Slack v3 federated connector and surface entities count."""
        def side_effect(url, **kwargs):
            if url.endswith("/collections"):
                return {
                    "collections": [
                        {"name": "projects/test-proj/locations/global/collections/slack-collection"}
                    ]
                }
            elif url.endswith("/dataConnector"):
                return {
                    "name": "projects/test-proj/locations/global/collections/slack-collection/dataConnector",
                    "dataSource": "slack",
                    "state": "ACTIVE",
                    "actionState": "ACTIVE",
                    "connectorModes": ["FEDERATED"],
                    "entities": [
                        {"entityName": "conversation"},
                        {"entityName": "message"},
                        {"entityName": "file"}
                    ]
                }
            return {}

        mock_make_request.side_effect = side_effect

        results = verify_module.check_data_connectors("test-proj", "global", "mock-token")
        self.assertEqual(len(results), 1)
        component, status, details = results[0]
        self.assertIn("Connector (slack)", component)
        self.assertEqual(status, "ACTIVE")
        self.assertIn("Modes: FEDERATED", details)
        self.assertIn("Entities: 3", details)
        self.assertIn("ActionState: ACTIVE", details)

    @patch("scripts.verify.make_request")
    def test_verify_check_data_connectors_multi_entity_hubspot(self, mock_make_request):
        """check_data_connectors must inspect HubSpot CRM federated connector and surface entities count."""
        def side_effect(url, **kwargs):
            if url.endswith("/collections"):
                return {
                    "collections": [
                        {"name": "projects/test-proj/locations/global/collections/hubspot-federated-collection"}
                    ]
                }
            elif url.endswith("/dataConnector"):
                return {
                    "name": "projects/test-proj/locations/global/collections/hubspot-federated-collection/dataConnector",
                    "dataSource": "hubspot",
                    "state": "STATE_ACTIVE",
                    "realtimeState": "STATE_ACTIVE",
                    "connectorModes": ["FEDERATED"],
                    "entities": [
                        {"entityName": "contacts"},
                        {"entityName": "companies"},
                        {"entityName": "deals"},
                        {"entityName": "tickets"}
                    ]
                }
            return {}

        mock_make_request.side_effect = side_effect

        results = verify_module.check_data_connectors("test-proj", "global", "mock-token")
        self.assertEqual(len(results), 1)
        component, status, details = results[0]
        self.assertIn("Connector (hubspot)", component)
        self.assertEqual(status, "STATE_ACTIVE")
        self.assertIn("Modes: FEDERATED", details)
        self.assertIn("Entities: 4", details)
        self.assertIn("Realtime: STATE_ACTIVE", details)

    @patch("scripts.verify.make_request")
    def test_verify_check_data_connectors_people_directory(self, mock_make_request):
        """check_data_connectors must inspect Google People Directory connector and surface entity counts."""
        def side_effect(url, **kwargs):
            if url.endswith("/collections"):
                return {
                    "collections": [
                        {"name": "projects/test-proj/locations/global/collections/people-directory-collection"}
                    ]
                }
            elif url.endswith("/dataConnector"):
                return {
                    "name": "projects/test-proj/locations/global/collections/people-directory-collection/dataConnector",
                    "dataSource": "google_people_directory",
                    "state": "STATE_ACTIVE",
                    "entities": [
                        {"entityName": "user_profile"},
                        {"entityName": "job_architecture"},
                        {"entityName": "reporting_hierarchy"},
                        {"entityName": "location_contact"},
                        {"entityName": "custom_attributes"}
                    ]
                }
            return {}

        mock_make_request.side_effect = side_effect

        results = verify_module.check_data_connectors("test-proj", "global", "mock-token")
        self.assertEqual(len(results), 1)
        component, status, details = results[0]
        self.assertIn("Connector (google_people_directory)", component)
        self.assertEqual(status, "STATE_ACTIVE")
        self.assertIn("Entities: 5", details)
        self.assertIn("Collection: people-directory-collection", details)


class TestDocumentationContracts(unittest.TestCase):
    """Test compliance with documentation and agent protocol contracts."""

    def test_runbook_stages_headings_contract(self):
        """Every ## Stage block in RUNBOOK.md must contain all 5 required subheadings."""
        runbook_path = os.path.join(REPO_ROOT, "RUNBOOK.md")
        self.assertTrue(os.path.exists(runbook_path), "RUNBOOK.md must exist")

        with open(runbook_path, "r", encoding="utf-8") as f:
            content = f.read()

        stage_blocks = re.split(r'\n(?=## Stage \d+ — )', content)[1:]
        self.assertGreaterEqual(len(stage_blocks), 5, "RUNBOOK.md must have at least Stages 0 through 5")

        required_headings = [
            "**Owner:**",
            "**Preconditions (machine-checkable):**",
            "**Do:**",
            "**Done when:**",
            "**If it fails:**"
        ]

        for block in stage_blocks:
            stage_title = block.splitlines()[0]
            for h in required_headings:
                self.assertIn(
                    h, block,
                    f"Stage section '{stage_title}' missing mandatory contract heading '{h}'"
                )

    def test_agents_md_contract(self):
        """AGENTS.md must exist, be <= 150 lines, and contain all 10 hand-off templates."""
        agents_path = os.path.join(REPO_ROOT, "AGENTS.md")
        self.assertTrue(os.path.exists(agents_path), "AGENTS.md must exist")

        with open(agents_path, "r", encoding="utf-8") as f:
            lines = f.readlines()

        self.assertLessEqual(len(lines), 150, f"AGENTS.md must be <= 150 lines, got {len(lines)}")

        content = "".join(lines)
        required_templates = [
            "`inputs`", "`dwd`", "`jira`", "`confluence`", "`slack`", "`hubspot`",
            "`permissions`", "`subscription`", "`state_mismatch`", "`identity`"
        ]
        for tmpl in required_templates:
            self.assertIn(tmpl, content, f"AGENTS.md missing hand-off template: {tmpl}")

    def test_relative_markdown_links(self):
        """Relative file links across documentation must resolve to existing files."""
        doc_files = ["README.md", "RUNBOOK.md", "AGENTS.md", "GEMINI.md", "PRACTITIONERS_GUIDE.md", "docs/CONNECTORS_ROADMAP.md"]
        link_pattern = re.compile(r'\[([^\]]+)\]\(([^)]+)\)')

        for doc in doc_files:
            doc_path = os.path.join(REPO_ROOT, doc)
            if not os.path.exists(doc_path):
                continue

            with open(doc_path, "r", encoding="utf-8") as f:
                content = f.read()

            for text, link in link_pattern.findall(content):
                # Ignore http URLs, mailto, and in-page anchors
                if link.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                # Strip anchor fragment
                clean_target = link.split("#")[0]
                if not clean_target:
                    continue

                if clean_target.startswith("file://"):
                    resolved_path = clean_target.replace("file://", "")
                else:
                    resolved_path = os.path.normpath(os.path.join(os.path.dirname(doc_path), clean_target))

                self.assertTrue(
                    os.path.exists(resolved_path),
                    f"Broken link in {doc}: [{text}]({link}) -> cannot find {resolved_path}"
                )


class TestTerraformDefaultsContract(unittest.TestCase):
    """Test contract for optional folder_id (defaulting to Organization root) and sa_email (defaulting to ADC)."""

    def test_tfvars_example_defaults_folder_and_sa_null(self):
        """terraform.tfvars.example must default folder_id, sa_email, and billing_project to null."""
        tfvars_example_path = os.path.join(REPO_ROOT, "terraform.tfvars.example")
        self.assertTrue(os.path.exists(tfvars_example_path))

        with open(tfvars_example_path, "r", encoding="utf-8") as f:
            content = f.read()

        self.assertTrue(re.search(r'^\s*folder_id\s*=\s*null\b', content, re.MULTILINE), "folder_id must default to null in terraform.tfvars.example")
        self.assertTrue(re.search(r'^\s*sa_email\s*=\s*null\b', content, re.MULTILINE), "sa_email must default to null in terraform.tfvars.example")
        self.assertTrue(re.search(r'^\s*billing_project\s*=\s*null\b', content, re.MULTILINE), "billing_project must default to null in terraform.tfvars.example")

    def test_main_tf_handles_empty_or_null_folder_and_sa(self):
        """main.tf must normalize empty/null folder_id to Organization root and skip custom SA IAM grant."""
        main_tf_path = os.path.join(REPO_ROOT, "main.tf")
        self.assertTrue(os.path.exists(main_tf_path))

        with open(main_tf_path, "r", encoding="utf-8") as f:
            content = f.read()

        self.assertIn("effective_folder_id = trimspace(try(coalesce(var.folder_id), \"\")) != \"\" ? trimspace(var.folder_id) : null", content)
        self.assertIn("effective_org_id    = local.effective_folder_id == null && trimspace(try(coalesce(var.org_id), \"\")) != \"\" ? trimspace(var.org_id) : null", content)
        self.assertIn("effective_sa_email  = trimspace(try(coalesce(var.sa_email), \"\")) != \"\" ? trimspace(var.sa_email) : null", content)
        self.assertIn("folder_id       = local.effective_folder_id", content)
        self.assertIn("org_id          = local.effective_org_id", content)
        self.assertIn("for_each = local.effective_sa_email != null ? local.environments : {}", content)
        self.assertIn("member   = \"serviceAccount:${local.effective_sa_email}\"", content)

    def test_slack_v3_federated_defaults_contract(self):
        """Slack connector defaults must align with Discovery Engine v3 PUBLIC_GA Federated + Actions spec."""
        with open(os.path.join(REPO_ROOT, "variables.tf"), "r", encoding="utf-8") as f:
            vars_content = f.read()
        with open(os.path.join(REPO_ROOT, "terraform.tfvars.example"), "r", encoding="utf-8") as f:
            example_content = f.read()
        with open(os.path.join(REPO_ROOT, "main.tf"), "r", encoding="utf-8") as f:
            main_content = f.read()

        self.assertTrue(re.search(r'^\s*enable_slack_connector\s*=\s*false\b', example_content, re.MULTILINE))
        self.assertTrue(re.search(r'^\s*slack_auth_type\s*=\s*"OAUTH"', example_content, re.MULTILINE))
        self.assertIn('entities                     = optional(list(string), ["conversation", "message", "file"])', vars_content)
        self.assertIn('incremental_refresh_interval = optional(string, "10800s")', vars_content)
        self.assertIn('"unused_auth_param" = "unused"', main_content)
        self.assertIn('https://mcp.slack.com', main_content)
        self.assertIn('"ByoOAuth"', main_content)

    def test_hubspot_federated_defaults_contract(self):
        """HubSpot CRM connector defaults must align with Discovery Engine FEDERATED mode and service key auth."""
        with open(os.path.join(REPO_ROOT, "variables.tf"), "r", encoding="utf-8") as f:
            vars_content = f.read()
        with open(os.path.join(REPO_ROOT, "terraform.tfvars.example"), "r", encoding="utf-8") as f:
            example_content = f.read()
        with open(os.path.join(REPO_ROOT, "main.tf"), "r", encoding="utf-8") as f:
            main_content = f.read()

        self.assertTrue(re.search(r'^\s*enable_hubspot_connector\s*=\s*false\b', example_content, re.MULTILINE))
        self.assertTrue(re.search(r'^\s*hubspot_auth_type\s*=\s*"SERVICE_KEY"', example_content, re.MULTILINE))
        self.assertIn('entities                     = optional(list(string), ["contacts", "companies", "deals", "tickets"])', vars_content)
        self.assertIn('enabled_actions              = optional(list(string), ["manage_crm_objects"])', vars_content)
        self.assertIn('"oauth_access_token" = local.effective_hubspot_token', main_content)
        self.assertIn('"unused_auth_param" = "unused"', main_content)
        self.assertIn('default_hubspot_actions', main_content)
        self.assertIn('https://api.hubapi.com', main_content)

    def test_tfvars_example_defaults_people_directory(self):
        """terraform.tfvars.example must define enable_people_directory_connector defaulting to false."""
        tfvars_example_path = os.path.join(REPO_ROOT, "terraform.tfvars.example")
        self.assertTrue(os.path.exists(tfvars_example_path))

        with open(tfvars_example_path, "r", encoding="utf-8") as f:
            content = f.read()

        self.assertTrue(
            re.search(r'^\s*enable_people_directory_connector\s*=\s*false\b', content, re.MULTILINE),
            "enable_people_directory_connector must default to false in terraform.tfvars.example"
        )
        self.assertIn("people_directory_config", content)
        self.assertIn("google_people_directory", content)
        self.assertIn("people-directory-collection", content)

    def test_tfvars_example_defaults_confluence(self):
        """terraform.tfvars.example must define enable_confluence_connector defaulting to false."""
        tfvars_example_path = os.path.join(REPO_ROOT, "terraform.tfvars.example")
        self.assertTrue(os.path.exists(tfvars_example_path))

        with open(tfvars_example_path, "r", encoding="utf-8") as f:
            content = f.read()

        self.assertTrue(
            re.search(r'^\s*enable_confluence_connector\s*=\s*false\b', content, re.MULTILINE),
            "enable_confluence_connector must default to false in terraform.tfvars.example"
        )
        self.assertIn("confluence_config", content)
        self.assertIn("confluence-federated-collection", content)

    def test_main_tf_dwd_scopes_include_directory_scopes(self):
        """main.tf dwd_scopes must include orgunit and userschema scopes for People Directory."""
        main_tf_path = os.path.join(REPO_ROOT, "main.tf")
        with open(main_tf_path, "r", encoding="utf-8") as f:
            content = f.read()

        required_scopes = [
            "https://www.googleapis.com/auth/admin.directory.user.readonly",
            "https://www.googleapis.com/auth/admin.directory.group.readonly",
            "https://www.googleapis.com/auth/admin.directory.group.member.readonly",
            "https://www.googleapis.com/auth/admin.directory.orgunit.readonly",
            "https://www.googleapis.com/auth/admin.directory.userschema.readonly"
        ]
        for sc in required_scopes:
            self.assertIn(sc, content, f"main.tf dwd_scopes missing required Directory scope: {sc}")

    def test_main_tf_provisions_admin_and_user_groups(self):
        """main.tf and outputs.tf must provision both Admin and User Cloud Identity Groups with IAM bindings."""
        with open(os.path.join(REPO_ROOT, "main.tf"), "r", encoding="utf-8") as f:
            main_content = f.read()
        with open(os.path.join(REPO_ROOT, "outputs.tf"), "r", encoding="utf-8") as f:
            outputs_content = f.read()

        self.assertIn('resource "google_cloud_identity_group" "users"', main_content)
        self.assertIn('resource "google_cloud_identity_group" "admins"', main_content)
        self.assertIn('${var.customer_id}-${each.key}-admins@${var.company_domain}', main_content)
        self.assertIn('resource "google_project_iam_member" "group_admins"', main_content)
        self.assertIn('output "admin_group_emails"', outputs_content)
        self.assertIn('output "user_group_emails"', outputs_content)


class TestVerifyWaitParsing(unittest.TestCase):
    """Test cases for verify.py --wait duration string parsing and negative inputs."""

    def test_verify_wait_valid_durations(self):
        """Valid duration formats must convert accurately to seconds."""
        self.assertEqual(verify_module.parse_duration("0s"), 0)
        self.assertEqual(verify_module.parse_duration("30s"), 30)
        self.assertEqual(verify_module.parse_duration("15m"), 900)
        self.assertEqual(verify_module.parse_duration("1h"), 3600)
        self.assertEqual(verify_module.parse_duration("45"), 45)
        self.assertEqual(verify_module.parse_duration(""), 0)
        self.assertEqual(verify_module.parse_duration(None), 0)

    def test_verify_wait_invalid_durations(self):
        """Invalid, empty prefix, negative, or malformed duration strings must raise ValueError."""
        invalid_inputs = ["s", "m", "h", "-5s", "abc", "15x", "1.5m", "ten_minutes"]
        for inp in invalid_inputs:
            with self.subTest(inp=inp):
                with self.assertRaises(ValueError):
                    verify_module.parse_duration(inp)

    def test_verify_cli_invalid_wait_aborts(self):
        """verify.py CLI must exit with non-zero code on invalid --wait format."""
        proc = subprocess.run(
            [sys.executable, os.path.join(REPO_ROOT, "scripts", "verify.py"), "--wait", "invalid_duration"],
            capture_output=True,
            text=True
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("Invalid duration format", proc.stderr)


class TestConfigureCLI(unittest.TestCase):
    """Hermetic unit and integration tests for configure.py CLI and Mode A schema integration."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.temp_dir.cleanup()

    def _run_configure(self, args, input_text=None):
        cmd = [sys.executable, os.path.join(REPO_ROOT, "scripts", "configure.py")] + args
        return subprocess.run(
            cmd,
            cwd=self.temp_dir.name,
            capture_output=True,
            text=True,
            input=input_text
        )

    def _create_tfvars(self, data, filename="terraform.tfvars"):
        tfvars_path = os.path.join(self.temp_dir.name, filename)
        with open(tfvars_path, "w", encoding="utf-8") as f:
            for k, v in data.items():
                if isinstance(v, bool):
                    f.write(f'{k} = {"true" if v else "false"}\n')
                elif isinstance(v, list):
                    items = ", ".join(f'"{i}"' for i in v)
                    f.write(f'{k} = [{items}]\n')
                elif isinstance(v, dict):
                    entries = []
                    for mk, mv in v.items():
                        if isinstance(mv, list):
                            items_str = ", ".join(f'"{i}"' for i in mv)
                            entries.append(f'{mk} = [{items_str}]')
                        elif isinstance(mv, str):
                            entries.append(f'{mk} = "{mv}"')
                        elif isinstance(mv, bool):
                            entries.append(f'{mk} = {"true" if mv else "false"}')
                        elif mv is None:
                            entries.append(f'{mk} = null')
                        else:
                            entries.append(f'{mk} = {mv}')
                    f.write(f'{k} = {{\n  {",\n  ".join(entries)}\n}}\n')
                elif v is None:
                    f.write(f'{k} = null\n')
                else:
                    f.write(f'{k} = "{v}"\n')
        return tfvars_path

    def _create_state(self, project_ids=None):
        state_path = os.path.join(self.temp_dir.name, "terraform.tfstate")
        project_ids = project_ids or {"non-prod": "custcorp-nonprod", "prod": "custcorp-prod"}
        state_data = {
            "version": 4,
            "terraform_version": "1.14.8",
            "resources": [],
            "outputs": {
                "project_ids": {
                    "value": project_ids,
                    "type": ["map", "string"]
                }
            }
        }
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(state_data, f)
        return state_path

    def test_configure_check_missing_inputs_returns_exit_1(self):
        """configure.py --check must return exit 1 and display missing variables table when inputs unconfigured."""
        proc = self._run_configure(["--check", "--workdir", self.temp_dir.name])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("Missing / Placeholder Variables", proc.stdout)
        self.assertIn("customer_id", proc.stdout)
        self.assertIn("billing_account", proc.stdout)
        self.assertIn("Help Center", proc.stdout)

    def test_configure_check_json_emits_valid_schema(self):
        """configure.py --check --json must emit valid JSON with status, stage, questions, and missing variables."""
        proc = self._run_configure(["--check", "--json", "--workdir", self.temp_dir.name])
        self.assertEqual(proc.returncode, 1)
        data = json.loads(proc.stdout)
        self.assertEqual(data.get("status"), "missing_variables")
        self.assertEqual(data.get("stage"), 0)
        self.assertIn("interactive_questions", data)
        self.assertIn("configured_variables", data)
        self.assertIn("missing_variables", data)
        self.assertIn("planned_connectors", data)

        missing = data["missing_variables"]
        self.assertTrue(isinstance(missing, list))
        self.assertTrue(len(missing) > 0)
        required_fields = ["name", "description", "where_to_get", "admin_url", "lookup_command", "required_roles", "help_center_url"]
        for item in missing:
            for field in required_fields:
                self.assertIn(field, item, f"Missing field '{field}' in missing_variable item")

    def test_configure_interactive_questions_contract(self):
        """interactive_questions contract: planned_connectors, multi-select, and valid Help Center docs_urls."""
        questions = configure_module.get_interactive_questions()
        self.assertTrue(len(questions) >= 1)
        q = next((item for item in questions if item.get("id") == "planned_connectors"), None)
        self.assertIsNotNone(q, "planned_connectors question missing from interactive_questions")
        self.assertTrue(q.get("is_multi_select"))
        self.assertEqual(q.get("default"), ["workspace"])

        options = q.get("options", [])
        values = [opt["value"] for opt in options]
        self.assertIn("workspace", values)
        self.assertIn("jira", values)
        self.assertIn("confluence", values)
        self.assertIn("slack", values)
        self.assertIn("people_directory", values)
        self.assertIn("hubspot", values)

        for opt in options:
            self.assertTrue(len(opt.get("label", "")) > 0)
            self.assertTrue(len(opt.get("description", "")) > 0)
            docs_url = opt.get("docs_url", "")
            self.assertTrue(
                docs_url.startswith("https://docs.cloud.google.com/") or
                docs_url.startswith("https://developers.google.com/"),
                f"docs_url '{docs_url}' for {opt['value']} does not point to Google Help Center / Dev Docs"
            )

    def test_configure_apply_json_valid_updates_tfvars_idempotently(self):
        """configure.py --apply-json applies valid JSON updates to terraform.tfvars idempotently."""
        payload = json.dumps({
            "planned_connectors": ["workspace", "jira"],
            "customer_id": "custcorp",
            "company_domain": "custcorp.com"
        })
        proc = self._run_configure(["--workdir", self.temp_dir.name, "--apply-json", payload])
        self.assertEqual(proc.returncode, 0)

        tfvars_path = prism_config_module.resolve_config_path(self.temp_dir.name)
        parsed = prism_config_module.read_config(tfvars_path)
        self.assertEqual(parsed.get("planned_connectors"), ["workspace", "jira"])
        self.assertEqual(parsed.get("customer_id"), "custcorp")
        self.assertEqual(parsed.get("company_domain"), "custcorp.com")

        # Second run for idempotency check
        proc2 = self._run_configure(["--workdir", self.temp_dir.name, "--apply-json", payload])
        self.assertEqual(proc2.returncode, 0)

        with open(tfvars_path, "r", encoding="utf-8") as f:
            content = f.read()
        if tfvars_path.endswith(".json"):
            self.assertEqual(content.count('"customer_id"'), 1, "Duplicate customer_id entries generated in terraform.tfvars.json")
            self.assertEqual(json.loads(content).get("customer_id"), "custcorp")
        else:
            customer_matches = re.findall(r'^\s*customer_id\s*=', content, re.MULTILINE)
            self.assertEqual(len(customer_matches), 1, "Duplicate customer_id entries generated in terraform.tfvars")

    def test_configure_apply_json_malformed_json_exits_1(self):
        """configure.py --apply-json with malformed JSON exits code 1."""
        proc = self._run_configure(["--workdir", self.temp_dir.name, "--apply-json", "{bad"])
        self.assertEqual(proc.returncode, 1)
        combined_output = proc.stdout + proc.stderr
        self.assertIn("Invalid JSON payload", combined_output)

    def test_configure_apply_json_invalid_connector_exits_1(self):
        """configure.py --apply-json with invalid planned_connectors exits code 1."""
        payload = json.dumps({"planned_connectors": ["unknown_connector"]})
        proc = self._run_configure(["--workdir", self.temp_dir.name, "--apply-json", payload])
        self.assertEqual(proc.returncode, 1)
        combined_output = proc.stdout + proc.stderr
        self.assertIn("Invalid connector", combined_output)

    def test_configure_cli_flags_connectors_and_set(self):
        """configure.py CLI flags --connectors and --set correctly update terraform.tfvars."""
        proc = self._run_configure([
            "--workdir", self.temp_dir.name,
            "--connectors", "workspace,jira,hubspot",
            "--set", "customer_id=mycorp",
            "--set", "company_domain=mycorp.com"
        ])
        self.assertEqual(proc.returncode, 0)
        parsed = prism_config_module.read_config(workdir=self.temp_dir.name)
        self.assertEqual(parsed.get("planned_connectors"), ["workspace", "jira", "hubspot"])
        self.assertEqual(parsed.get("customer_id"), "mycorp")
        self.assertEqual(parsed.get("company_domain"), "mycorp.com")

    def test_configure_stage_0_safety_guard_forces_enable_false(self):
        """In Stage 0, --apply-json strictly forces enable_* = false regardless of input."""
        payload = json.dumps({
            "planned_connectors": ["workspace", "jira", "confluence", "slack", "people_directory", "hubspot"],
            "enable_connectors": True,
            "enable_jira_connector": True,
            "enable_confluence_connector": True,
            "enable_slack_connector": True,
            "enable_people_directory_connector": True,
            "enable_hubspot_connector": True
        })
        proc = self._run_configure(["--workdir", self.temp_dir.name, "--apply-json", payload])
        self.assertEqual(proc.returncode, 0)

        parsed = prism_config_module.read_config(workdir=self.temp_dir.name)
        self.assertEqual(parsed.get("planned_connectors"), ["workspace", "jira", "confluence", "slack", "people_directory", "hubspot"])
        self.assertFalse(parsed.get("enable_connectors"))
        self.assertFalse(parsed.get("enable_jira_connector"))
        self.assertFalse(parsed.get("enable_confluence_connector"))
        self.assertFalse(parsed.get("enable_slack_connector"))
        self.assertFalse(parsed.get("enable_people_directory_connector"))
        self.assertFalse(parsed.get("enable_hubspot_connector"))

    def test_configure_enable_connectors_stage_0_refusal(self):
        """configure.py --enable-connectors in Stage 0 refuses and exits code 1."""
        proc = self._run_configure(["--workdir", self.temp_dir.name, "--enable-connectors"])
        self.assertEqual(proc.returncode, 1)
        combined_output = proc.stdout + proc.stderr
        self.assertTrue(
            "Stage 1 Foundation must be applied before enabling connectors" in combined_output or
            "Configuration file not found" in combined_output
        )

    def test_configure_enable_connectors_stage_2_success(self):
        """configure.py --enable-connectors in Stage 2 with satisfied prerequisites cleanly flips enable_* = true."""
        self._create_state(project_ids={"non-prod": "cust-np", "prod": "cust-p"})
        self._create_tfvars({
            "customer_id": "custcorp",
            "customer_name": "Cust Corp",
            "company_domain": "custcorp.com",
            "workspace_customer_id": "C0998877",
            "billing_account": "012345-678901-234567",
            "planned_connectors": ["workspace", "jira", "slack", "hubspot"],
            "jira_config": {
                "instance_uri": "https://custcorp.atlassian.net",
                "connector_modes": ["FEDERATED"]
            },
            "slack_config": {
                "instance_uri": "https://custcorp.slack.com",
                "connector_modes": ["FEDERATED"]
            },
            "hubspot_config": {
                "instance_uri": "https://api.hubapi.com",
                "connector_modes": ["FEDERATED"]
            },
            "jira_auth": "dummy-token-for-test",
            "hubspot_auth": "pat-ap1-dummy-token",
            "enable_connectors": False,
            "enable_jira_connector": False,
            "enable_slack_connector": False,
            "enable_hubspot_connector": False,
            "enable_people_directory_connector": False
        })

        proc = self._run_configure(["--workdir", self.temp_dir.name, "--enable-connectors"])
        self.assertEqual(proc.returncode, 0)

        parsed = prism_config_module.read_config(workdir=self.temp_dir.name)
        self.assertTrue(parsed.get("enable_connectors"))
        self.assertTrue(parsed.get("enable_jira_connector"))
        self.assertTrue(parsed.get("enable_slack_connector"))
        self.assertTrue(parsed.get("enable_hubspot_connector"))
        self.assertFalse(parsed.get("enable_people_directory_connector"))

    def test_configure_check_success_when_all_variables_configured(self):
        """configure.py --check returns exit code 0 when all required variables are configured."""
        self._create_tfvars({
            "customer_id": "custcorp",
            "customer_name": "Cust Corp",
            "company_domain": "custcorp.com",
            "workspace_customer_id": "C0998877",
            "billing_account": "012345-678901-234567",
            "planned_connectors": ["workspace"]
        })
        proc = self._run_configure(["--check", "--workdir", self.temp_dir.name])
        self.assertEqual(proc.returncode, 0)
        self.assertIn("All required variables for planned connectors are configured", proc.stdout)


class TestConfigureInteractive(unittest.TestCase):
    """Hermetic unit and integration tests for configure.py Mode B interactive & fallback UI."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.temp_dir.cleanup()

    def _run_configure_piped(self, input_text):
        cmd = [sys.executable, os.path.join(REPO_ROOT, "scripts", "configure.py"), "--workdir", self.temp_dir.name]
        return subprocess.run(
            cmd,
            cwd=self.temp_dir.name,
            capture_output=True,
            text=True,
            input=input_text
        )

    def test_mode_b_non_tty_fallback_piped_selection(self):
        """Mode B non-TTY fallback accepts piped stdin ('1,2\\n') and saves planned_connectors to tfvars."""
        proc = self._run_configure_piped("1,2\n")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("[1] Google Workspace", proc.stdout)
        self.assertIn("[2] Jira Cloud", proc.stdout)

        parsed = prism_config_module.read_config(workdir=self.temp_dir.name)
        self.assertEqual(parsed.get("planned_connectors"), ["workspace", "jira"])
        self.assertFalse(parsed.get("enable_connectors"))

    def test_mode_b_inline_help_prompt(self):
        """Mode B inline '?' prompt renders boxed 'Where to find this' guide with Help Center links."""
        proc = self._run_configure_piped("?\n1\n")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("WHERE TO FIND THIS", proc.stdout)
        self.assertIn("connectors/drive", proc.stdout)
        self.assertIn("https://docs.cloud.google.com/gemini/enterprise/docs/", proc.stdout)
        self.assertIn("https://developer.atlassian.com/console/myapps/", proc.stdout)

        parsed = prism_config_module.read_config(workdir=self.temp_dir.name)
        self.assertEqual(parsed.get("planned_connectors"), ["workspace"])

    def test_mode_b_accepts_default_on_empty_newline(self):
        """Mode B fallback accepts default selection when empty newline is sent."""
        proc = self._run_configure_piped("\n")
        self.assertEqual(proc.returncode, 0)

        parsed = prism_config_module.read_config(workdir=self.temp_dir.name)
        self.assertEqual(parsed.get("planned_connectors"), ["workspace"])

    def test_print_boxed_help_output(self):
        """print_boxed_help directly outputs Help Center URLs and credential lookup instructions."""
        captured = io.StringIO()
        with patch("sys.stdout", captured):
            configure_module.print_boxed_help()
        out = captured.getvalue()
        self.assertIn("WHERE TO FIND THIS", out)
        self.assertIn("connectors/drive", out)
        self.assertIn("connectors/jira-cloud", out)
        self.assertIn("connectors/hubspot", out)
        self.assertIn("https://docs.cloud.google.com/gemini/enterprise/docs/", out)
        self.assertIn("https://developers.google.com/admin-sdk/directory/v1/guides", out)


class TestStatusConfigIntegration(unittest.TestCase):
    """Integration test cases for scripts/status.py integration with configure.py."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.tools_patcher = patch("scripts.status.check_cli_tools", return_value=[])
        self.tools_patcher.start()

    def tearDown(self):
        self.tools_patcher.stop()
        self.temp_dir.cleanup()

    def _create_tfvars(self, data):
        tfvars_path = os.path.join(self.temp_dir.name, "terraform.tfvars")
        with open(tfvars_path, "w", encoding="utf-8") as f:
            for k, v in data.items():
                if isinstance(v, bool):
                    f.write(f'{k} = {"true" if v else "false"}\n')
                elif isinstance(v, list):
                    items = ", ".join(f'"{i}"' for i in v)
                    f.write(f'{k} = [{items}]\n')
                elif isinstance(v, dict):
                    entries = []
                    for mk, mv in v.items():
                        if isinstance(mv, list):
                            items_str = ", ".join(f'"{i}"' for i in mv)
                            entries.append(f'{mk} = [{items_str}]')
                        elif isinstance(mv, str):
                            entries.append(f'{mk} = "{mv}"')
                        elif isinstance(mv, bool):
                            entries.append(f'{mk} = {"true" if mv else "false"}')
                        elif mv is None:
                            entries.append(f'{mk} = null')
                        else:
                            entries.append(f'{mk} = {mv}')
                    f.write(f'{k} = {{\n  {",\n  ".join(entries)}\n}}\n')
                elif v is None:
                    f.write(f'{k} = null\n')
                else:
                    f.write(f'{k} = "{v}"\n')
        return tfvars_path

    def _create_state(self, project_ids=None):
        state_path = os.path.join(self.temp_dir.name, "terraform.tfstate")
        project_ids = project_ids or {"non-prod": "mycorp-nonprod", "prod": "mycorp-prod"}
        state_data = {
            "version": 4,
            "terraform_version": "1.14.8",
            "resources": [],
            "outputs": {
                "project_ids": {
                    "value": project_ids,
                    "type": ["map", "string"]
                }
            }
        }
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(state_data, f)
        return state_path

    def test_status_stage_0_next_action_references_configure_and_check_inputs(self):
        """Stage 0 status next_action must guide user to 'make configure' and 'make check-inputs'."""
        with patch("scripts.status.check_identity", return_value=(True, "test@example.com")):
            # Case A: Missing terraform.tfvars
            status_missing = status_module.determine_status(self.temp_dir.name)
            self.assertEqual(status_missing["phase"], 0)
            self.assertEqual(status_missing["exit_code"], 1)
            self.assertIn("make configure", status_missing["next_action"])
            self.assertIn("make check-inputs", status_missing["next_action"])

            # Case B: Placeholder values in terraform.tfvars
            self._create_tfvars({
                "customer_id": "example-customer",
                "customer_name": "Example Corp",
                "company_domain": "example.com",
                "workspace_customer_id": "C01234567",
                "billing_account": "000000-111111-222222"
            })
            status_placeholders = status_module.determine_status(self.temp_dir.name)
            self.assertEqual(status_placeholders["phase"], 0)
            self.assertEqual(status_placeholders["exit_code"], 1)
            self.assertIn("make configure", status_placeholders["next_action"])
            self.assertIn("make check-inputs", status_placeholders["next_action"])

    def test_status_stage_0_json_embeds_interactive_questions(self):
        """Stage 0 status.py --json must embed interactive_questions schema in output."""
        cmd = [
            sys.executable, os.path.join(REPO_ROOT, "scripts", "status.py"),
            "--json", "--skip-auth-check", "--skip-tools-check",
            "--workdir", self.temp_dir.name
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1)
        data = json.loads(proc.stdout)
        self.assertEqual(data.get("phase"), 0)
        self.assertIn("interactive_questions", data)
        questions = data["interactive_questions"]
        self.assertTrue(isinstance(questions, list))
        self.assertTrue(len(questions) > 0)
        self.assertEqual(questions[0].get("id"), "planned_connectors")
        self.assertTrue(questions[0].get("is_multi_select"))

    def test_status_stage_2_planned_connectors_guidance(self):
        """Stage 2 status must validate planned_connectors and guide user to 'make enable-connectors'."""
        self._create_state()
        self._create_tfvars({
            "customer_id": "mycorp",
            "customer_name": "My Corp",
            "company_domain": "mycorp.com",
            "workspace_customer_id": "C012345678",
            "billing_account": "012345-678901-234567",
            "planned_connectors": ["workspace", "jira"],
            "enable_connectors": False,
            "enable_jira_connector": False
        })
        with patch("scripts.status.check_identity", return_value=(True, "test@example.com")):
            status = status_module.determine_status(self.temp_dir.name)
            self.assertEqual(status["phase"], 2)
            self.assertEqual(status["exit_code"], 2)
            self.assertIn("make enable-connectors", status["next_action"])

    def test_status_stage_2_rejects_non_list_planned_connectors(self):
        """Stage 2 status must fail with exit 1 if planned_connectors is not a list."""
        self._create_state()
        tfvars_path = os.path.join(self.temp_dir.name, "terraform.tfvars")
        with open(tfvars_path, "w", encoding="utf-8") as f:
            f.write('customer_id = "mycorp"\n')
            f.write('customer_name = "My Corp"\n')
            f.write('company_domain = "mycorp.com"\n')
            f.write('workspace_customer_id = "C012345678"\n')
            f.write('billing_account = "012345-678901-234567"\n')
            f.write('planned_connectors = "workspace"\n')
            f.write('enable_connectors = false\n')

        with patch("scripts.status.check_identity", return_value=(True, "test@example.com")):
            status = status_module.determine_status(self.temp_dir.name)
            self.assertEqual(status["phase"], 2)
            self.assertEqual(status["exit_code"], 1)
            self.assertIn("must be a list of strings", status["blockers"][0])

    def test_status_stage_2_rejects_invalid_planned_connector(self):
        """Stage 2 status must fail with exit 1 if planned_connectors contains invalid connector."""
        self._create_state()
        self._create_tfvars({
            "customer_id": "mycorp",
            "customer_name": "My Corp",
            "company_domain": "mycorp.com",
            "workspace_customer_id": "C012345678",
            "billing_account": "012345-678901-234567",
            "planned_connectors": ["workspace", "unsupported_connector"],
            "enable_connectors": False
        })
        with patch("scripts.status.check_identity", return_value=(True, "test@example.com")):
            status = status_module.determine_status(self.temp_dir.name)
            self.assertEqual(status["phase"], 2)
            self.assertEqual(status["exit_code"], 1)
            self.assertIn("Invalid connector(s) in planned_connectors", status["blockers"][0])


class TestBranchAndIssueContracts(unittest.TestCase):
    """Contract tests for git feature branch and GitHub issue specification/automation."""

    def test_git_branch_contract(self):
        """Active git branch must be a recognized feature branch, main, or CI detached HEAD."""
        proc = subprocess.run(
            ["git", "branch", "--show-current"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True
        )
        self.assertEqual(proc.returncode, 0)
        branch = proc.stdout.strip()
        self.assertTrue(
            branch in [
                "Slack-Data-Connector",
                "feat/interactive-connector-onboarding",
                "feat/geap-governance-foundation",
                "feat/hubspot-data-connector",
                "feat/engine-assistant-tier-grounding",
                "hubspot-data-connector",
                "bugfix/fix-hubspot-connector",
                "fix/review-hardening-phase1-2",
                "main",
                "",
            ]
            or branch.startswith(("feat/", "fix/", "bugfix/")),
            f"Unrecognized git branch: {branch}",
        )

    def test_issue_05_specification_contract(self):
        """.github/issues/05_interactive_connector_onboarding.md must exist and satisfy schema."""
        issue_path = os.path.join(REPO_ROOT, ".github", "issues", "05_interactive_connector_onboarding.md")
        self.assertTrue(os.path.isfile(issue_path), f"Issue spec not found at {issue_path}")

        with open(issue_path, "r", encoding="utf-8") as f:
            content = f.read()

        # Frontmatter validation
        self.assertIn("title:", content)
        self.assertIn("priority:", content)
        self.assertIn("labels:", content)

        # Standard section headings validation
        required_headings = [
            "### Summary",
            "### Priority",
            "### Architecture & Dual-Mode Mechanics",
            "### Acceptance Criteria"
        ]
        for heading in required_headings:
            self.assertIn(heading, content, f"Heading '{heading}' missing from issue 05 spec")

    def test_create_github_issues_script_registration_and_args(self):
        """create_github_issues.sh must default to dry-run on both gh and curl paths, require --publish, and validate args."""
        script_path = os.path.join(REPO_ROOT, "scripts", "create_github_issues.sh")
        self.assertTrue(os.path.isfile(script_path), f"Script not found at {script_path}")
        self.assertTrue(os.access(script_path, os.X_OK), "create_github_issues.sh must be executable")

        with open(script_path, "r", encoding="utf-8") as f:
            content = f.read()
        self.assertIn('ISSUES["05"]', content, "ISSUES['05'] not registered in create_github_issues.sh")

        with tempfile.TemporaryDirectory() as tmpdir:
            stub_dir = os.path.join(tmpdir, "stubs")
            gh_config_dir = os.path.join(tmpdir, "gh_config")
            os.makedirs(stub_dir, exist_ok=True)
            os.makedirs(gh_config_dir, exist_ok=True)

            gh_log = os.path.join(tmpdir, "gh.log")
            curl_log = os.path.join(tmpdir, "curl.log")

            gh_stub = os.path.join(stub_dir, "gh")
            with open(gh_stub, "w", encoding="utf-8") as f:
                f.write(
                    "#!/usr/bin/env bash\n"
                    'printf "%s\\n" "$*" >> "${STUB_GH_LOG}"\n'
                    'if [ "${1:-}" = "auth" ] && [ "${2:-}" = "status" ]; then\n'
                    '  exit "${STUB_GH_AUTH_EXIT:-0}"\n'
                    "fi\n"
                    "exit 0\n"
                )
            os.chmod(gh_stub, 0o755)

            curl_stub = os.path.join(stub_dir, "curl")
            with open(curl_stub, "w", encoding="utf-8") as f:
                f.write(
                    "#!/usr/bin/env bash\n"
                    'printf "%s\\n" "$*" >> "${STUB_CURL_LOG}"\n'
                    "exit 0\n"
                )
            os.chmod(curl_stub, 0o755)

            def make_env(gh_auth_exit):
                base_path = os.environ.get("PATH", "/usr/bin:/bin")
                env = {
                    "PATH": f"{stub_dir}:{base_path}",
                    "HOME": tmpdir,
                    "GH_CONFIG_DIR": gh_config_dir,
                    "GITHUB_TOKEN": "dummy-non-real-github-token",
                    "GH_TOKEN": "dummy-non-real-gh-token",
                    "STUB_GH_LOG": gh_log,
                    "STUB_CURL_LOG": curl_log,
                    "STUB_GH_AUTH_EXIT": str(gh_auth_exit),
                }
                return env

            def reset_logs():
                for log_file in (gh_log, curl_log):
                    with open(log_file, "w", encoding="utf-8") as f:
                        f.write("")

            def read_log(log_file):
                if not os.path.exists(log_file):
                    return ""
                with open(log_file, "r", encoding="utf-8") as f:
                    return f.read()

            # Verify stubs shadow any real gh/curl binaries on PATH
            env_gh = make_env(gh_auth_exit=0)
            which_proc = subprocess.run(
                ["bash", "-c", "command -v gh && command -v curl"],
                cwd=REPO_ROOT,
                env=env_gh,
                capture_output=True,
                text=True,
                check=True,
            )
            resolved_bins = [line.strip() for line in which_proc.stdout.splitlines() if line.strip()]
            self.assertEqual(resolved_bins, [gh_stub, curl_stub])

            # 1. Dry-run default (no --publish) on BOTH paths: (a) gh auth status=0 and (b) gh auth status=1 (curl fallback)
            for label, auth_exit in (("gh-path", 0), ("curl-path", 1)):
                env = make_env(gh_auth_exit=auth_exit)
                reset_logs()

                # Targeted argument "05"
                proc_05 = subprocess.run(
                    ["bash", script_path, "05"],
                    cwd=REPO_ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(proc_05.returncode, 0, f"{label} '05' failed: {proc_05.stderr}")
                self.assertIn("05_interactive_connector_onboarding.md", proc_05.stdout)
                self.assertIn("feat(onboarding)", proc_05.stdout)
                self.assertNotIn("01_confluence_connector.md", proc_05.stdout)

                # Targeted argument "5" (unpadded numeric)
                proc_5 = subprocess.run(
                    ["bash", script_path, "5"],
                    cwd=REPO_ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(proc_5.returncode, 0, f"{label} '5' failed: {proc_5.stderr}")
                self.assertIn("05_interactive_connector_onboarding.md", proc_5.stdout)
                self.assertNotIn("01_confluence_connector.md", proc_5.stdout)

                # Invalid argument "99"
                proc_99 = subprocess.run(
                    ["bash", script_path, "99"],
                    cwd=REPO_ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(proc_99.returncode, 1)
                self.assertIn("Unknown issue key '99'", proc_99.stderr)

                # Assert zero publish calls on either stub during dry-run
                self.assertNotIn("issue create", read_log(gh_log), f"{label} dry-run must not call gh issue create")
                self.assertNotIn("POST", read_log(curl_log), f"{label} dry-run must not call curl POST")

            # 2. Explicit --publish on path (a): gh auth status=0 -> gh records issue create
            reset_logs()
            proc_pub_gh = subprocess.run(
                ["bash", script_path, "--publish", "05"],
                cwd=REPO_ROOT,
                env=make_env(gh_auth_exit=0),
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc_pub_gh.returncode, 0, f"--publish gh path failed: {proc_pub_gh.stderr}")
            self.assertIn("issue create", read_log(gh_log))
            self.assertNotIn("POST", read_log(curl_log))

            # 3. Explicit --publish on path (b): gh auth status=1 -> curl records POST
            reset_logs()
            proc_pub_curl = subprocess.run(
                ["bash", script_path, "--publish", "05"],
                cwd=REPO_ROOT,
                env=make_env(gh_auth_exit=1),
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc_pub_curl.returncode, 0, f"--publish curl path failed: {proc_pub_curl.stderr}")
            self.assertIn("POST", read_log(curl_log))
            self.assertNotIn("issue create", read_log(gh_log))


class TestDataScrubbing(unittest.TestCase):
    """Red Team Data Scrubbing validation across all git-tracked files."""

    LEAK_PATTERNS = [
        "rwg",
        "Ray White",
        "altostrat",
        "pcorreia",
        "trusty-legend-405710",
        "megaport",
        "582656715922",
        "813136816577",
        "affiliates-bootstrap",
        "0111AA-12FED7-0F6152",
        "ca1a2f23-797f-4cf7-ab6f-74fd5f3ca651",
        "05eab18d-9cd5-4ba6-966f-ff796c7d27a8",
    ]

    def test_no_leaks_in_tracked_files(self):
        """Systematically search all git-tracked files for customer names, domains, or real IDs."""
        tracked_files = subprocess.check_output(
            ["git", "ls-files"],
            cwd=REPO_ROOT,
            text=True
        ).splitlines()

        self.assertTrue(len(tracked_files) > 0, "Expected git tracked files to be non-empty")

        leaks_found = []
        for file_rel in tracked_files:
            file_abs = os.path.join(REPO_ROOT, file_rel)
            if not os.path.isfile(file_abs):
                continue

            try:
                with open(file_abs, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
            except Exception as e:
                self.fail(f"Could not read tracked file {file_rel}: {e}")

            for pattern in self.LEAK_PATTERNS:
                if pattern.lower() in content.lower():
                    if file_rel == "scripts/test_red.py":
                        continue
                    leaks_found.append((file_rel, pattern))

        self.assertEqual(
            len(leaks_found), 0,
            f"Sensitive patterns leaked in git-tracked files: {leaks_found}"
        )


class TestGeapGovernanceFoundation(unittest.TestCase):
    """Contract and unit tests for Optional GEAP Agent Governance Foundation (Mode 2: 'foundation')."""

    EXPECTED_GEAP_APIS = [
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

    EXPECTED_ADMIN_ROLES = [
        "roles/agentregistry.admin",
        "roles/modelarmor.admin",
        "roles/apptopology.viewer",
        "roles/cloudtrace.user",
        "roles/observability.viewAccessor",
        "roles/iam.accessPolicyViewer",
    ]

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_geap_terraform_contracts(self):
        """variables.tf, terraform.tfvars.example, main.tf, and outputs.tf must satisfy Mode 2 GEAP contract."""
        with open(os.path.join(REPO_ROOT, "variables.tf"), "r", encoding="utf-8") as f:
            vars_content = f.read()
        with open(os.path.join(REPO_ROOT, "terraform.tfvars.example"), "r", encoding="utf-8") as f:
            example_content = f.read()
        with open(os.path.join(REPO_ROOT, "main.tf"), "r", encoding="utf-8") as f:
            main_content = f.read()
        with open(os.path.join(REPO_ROOT, "outputs.tf"), "r", encoding="utf-8") as f:
            outputs_content = f.read()

        self.assertIn('variable "geap_governance_mode"', vars_content)
        self.assertIn('contains(["none", "foundation"], var.geap_governance_mode)', vars_content)
        self.assertTrue(
            re.search(r'^\s*geap_governance_mode\s*=\s*"none"', example_content, re.MULTILINE),
            "geap_governance_mode must default to 'none' in terraform.tfvars.example"
        )

        for api in self.EXPECTED_GEAP_APIS:
            self.assertIn(f'"{api}"', main_content, f"Missing GEAP API {api} in main.tf")

        for role in self.EXPECTED_ADMIN_ROLES:
            self.assertIn(f'"{role}"', main_content, f"Missing GEAP Admin IAM role {role} in main.tf")

        self.assertIn('resource "google_project_service_identity" "geap_sa"', main_content)
        self.assertIn('resource "google_project_iam_member" "group_admins_geap"', main_content)
        self.assertIn('output "geap_governance_checklist"', outputs_content)

    def test_configure_mode_a_geap_question_contract(self):
        """get_interactive_questions must expose single-select geap_governance_mode with Help Center docs_url."""
        questions = configure_module.get_interactive_questions()
        q = next((item for item in questions if item.get("id") == "geap_governance_mode"), None)
        self.assertIsNotNone(q, "geap_governance_mode question missing from interactive_questions")
        self.assertFalse(q.get("is_multi_select"))
        self.assertEqual(q.get("default"), "none")

        opts = q.get("options", [])
        vals = [o["value"] for o in opts]
        self.assertEqual(vals, ["none", "foundation"])
        for o in opts:
            self.assertTrue(o.get("docs_url", "").startswith("https://docs.cloud.google.com/"))

    def test_configure_governance_mode_cli_and_validation(self):
        """configure.py supports --governance-mode foundation and rejects invalid values with exit code 1."""
        cmd_base = [sys.executable, os.path.join(REPO_ROOT, "scripts", "configure.py"), "--workdir", self.temp_dir.name]

        proc_ok = subprocess.run(cmd_base + ["--governance-mode", "foundation"], capture_output=True, text=True)
        self.assertEqual(proc_ok.returncode, 0)
        parsed = prism_config_module.read_config(workdir=self.temp_dir.name)
        self.assertEqual(parsed.get("geap_governance_mode"), "foundation")

        proc_bad = subprocess.run(cmd_base + ["--governance-mode", "option3_invalid"], capture_output=True, text=True)
        self.assertEqual(proc_bad.returncode, 1)
        self.assertIn("Invalid geap_governance_mode", proc_bad.stdout + proc_bad.stderr)

    def test_configure_mode_b_interactive_governance_selection(self):
        """Mode B non-TTY onboarding wizard prompts for connectors then GEAP governance mode ('1\\n2\\n' -> foundation)."""
        cmd = [sys.executable, os.path.join(REPO_ROOT, "scripts", "configure.py"), "--workdir", self.temp_dir.name]
        proc = subprocess.run(cmd, cwd=self.temp_dir.name, capture_output=True, text=True, input="1\n2\n")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("Optional GEAP Agent Governance", proc.stdout)

        parsed = prism_config_module.read_config(workdir=self.temp_dir.name)
        self.assertEqual(parsed.get("planned_connectors"), ["workspace"])
        self.assertEqual(parsed.get("geap_governance_mode"), "foundation")

    @patch("subprocess.check_output", side_effect=subprocess.CalledProcessError(1, "terraform"))
    def test_status_geap_validation_and_checklist(self, _mock_tf):
        """status.py validates geap_governance_mode and emits fallback JSON for --geap-checklist."""
        from contextlib import redirect_stdout

        tfvars_path = os.path.join(self.temp_dir.name, "terraform.tfvars")
        with open(tfvars_path, "w", encoding="utf-8") as f:
            f.write('customer_id = "custcorp"\n')
            f.write('customer_name = "Cust Corp"\n')
            f.write('company_domain = "custcorp.com"\n')
            f.write('workspace_customer_id = "C0998877"\n')
            f.write('billing_account = "012345-678901-234567"\n')
            f.write('environments = ["non-prod"]\n')
            f.write('geap_governance_mode = "bad_mode"\n')

        bad_status = status_module.determine_status(
            workdir=self.temp_dir.name,
            tfvars_path=tfvars_path,
            skip_auth_check=True,
            skip_tools_check=True,
        )
        self.assertEqual(bad_status["exit_code"], 1)
        self.assertIn("Invalid geap_governance_mode", bad_status["blockers"][0])

        # Fix to 'foundation' and verify print_geap_checklist fallback
        with open(tfvars_path, "w", encoding="utf-8") as f:
            f.write('customer_id = "custcorp"\n')
            f.write('company_domain = "custcorp.com"\n')
            f.write('environments = ["non-prod"]\n')
            f.write('geap_governance_mode = "foundation"\n')

        prev_cwd = os.getcwd()
        os.chdir(self.temp_dir.name)
        try:
            from contextlib import redirect_stdout
            buf = io.StringIO()
            with redirect_stdout(buf):
                status_module.print_geap_checklist()
            out = json.loads(buf.getvalue())
            self.assertTrue(out["non-prod"]["enabled"])
            self.assertEqual(out["non-prod"]["governance_mode"], "foundation")
            self.assertEqual(len(out["non-prod"]["enabled_apis"]), 16)
            self.assertEqual(len(out["non-prod"]["admin_roles"]), 6)
        finally:
            os.chdir(prev_cwd)

    @patch("scripts.verify.make_request")
    def test_verify_check_geap_governance(self, mock_make_request):
        """verify.py check_geap_governance returns ACTIVE when 16/16 APIs enabled and Registry responds 200."""
        def ok_side_effect(url, **kwargs):
            if "serviceusage.googleapis.com" in url:
                return {"services": [{"config": {"name": api}} for api in self.EXPECTED_GEAP_APIS]}
            if "agentregistry.googleapis.com" in url:
                return {"agents": [{"displayName": "Gemini Enterprise Core Assistant"}]}
            return {}

        mock_make_request.side_effect = ok_side_effect
        res = verify_module.check_geap_governance("test-proj", "global", "mock-token")
        self.assertEqual(len(res), 2)
        self.assertEqual(res[0][0], "GEAP Foundation APIs")
        self.assertEqual(res[0][1], "ACTIVE")
        self.assertIn("16/16 enabled", res[0][2])
        self.assertEqual(res[1][0], "GEAP Agent Registry")
        self.assertEqual(res[1][1], "ACTIVE")
        self.assertIn("Gemini Enterprise Core Assistant", res[1][2])

        # Missing APIs case -> ERROR
        def missing_side_effect(url, **kwargs):
            if "serviceusage.googleapis.com" in url:
                return {"services": [{"config": {"name": "agentregistry.googleapis.com"}}]}
            if "agentregistry.googleapis.com" in url:
                return {"_error": 403, "_message": "API disabled"}
            return {}

        mock_make_request.side_effect = missing_side_effect
        res_err = verify_module.check_geap_governance("test-proj", "global", "mock-token")
        self.assertEqual(res_err[0][1], "ERROR")
        self.assertIn("1/16 enabled", res_err[0][2])
        self.assertEqual(res_err[1][1], "ERROR")


class TestWorkspaceActionsConfig(unittest.TestCase):
    """Contract and unit tests for Google Workspace BAP Actions + Google-managed OAuth architecture."""

    def test_workspace_actions_terraform_contracts(self):
        """variables.tf, main.tf, outputs.tf, and terraform.tfvars.example must enforce BAP actions, Google-managed OAuth, and extra_data_store_ids."""
        with open(os.path.join(REPO_ROOT, "variables.tf"), "r", encoding="utf-8") as f:
            vars_content = f.read()
        with open(os.path.join(REPO_ROOT, "main.tf"), "r", encoding="utf-8") as f:
            main_content = f.read()
        with open(os.path.join(REPO_ROOT, "outputs.tf"), "r", encoding="utf-8") as f:
            outputs_content = f.read()
        with open(os.path.join(REPO_ROOT, "terraform.tfvars.example"), "r", encoding="utf-8") as f:
            example_content = f.read()

        self.assertIn('variable "enable_workspace_actions"', vars_content)
        self.assertIn('variable "workspace_oauth"', vars_content)
        self.assertIn('variable "workspace_actions_config"', vars_content)
        self.assertIn('variable "extra_data_store_ids"', vars_content)

        self.assertIn("default_actions =", main_content)
        self.assertIn("var.enable_workspace_actions", main_content)
        self.assertIn("var.workspace_actions_config", main_content)
        self.assertIn("lookup(var.extra_data_store_ids, each.key, [])", main_content)
        self.assertIn("workspace_connector_action_params", main_content)
        self.assertIn('["FEDERATED", "ACTIONS"]', main_content)

        self.assertIn("workspace_actions =", outputs_content)
        self.assertIn('output "workspace_actions_checklist"', outputs_content)
        self.assertIn("GOOGLE_MANAGED_OAUTH", outputs_content)
        self.assertTrue(
            re.search(r"^\s*enable_workspace_actions\s*=\s*false\b", example_content, re.MULTILINE),
            "enable_workspace_actions must default to false in terraform.tfvars.example",
        )
        self.assertIn("workspace_actions_config =", example_content)
        self.assertIn("extra_data_store_ids =", example_content)

        # Verify default action catalog contains key Discovery Engine v2.0 BAP actions (excluding unsupported google_chat create_space)
        for expected_action in [
            "send_message",
            "reply",
            "create_draft",
            "create_label",
            "label_message",
            "create_event",
            "update_event",
            "respond_to_event",
            "create_file",
            "copy_file",
            "update_file",
            "share_file",
            "send_message_markdown",
            "create_conversation",
            "add_membership",
            "add_reaction",
        ]:
            self.assertIn(f'"{expected_action}"', main_content)
        chat_match = re.search(
            r'"google_chat"\s*=\s*\{.*?default_actions\s*=\s*\[(.*?)\]',
            main_content,
            re.DOTALL,
        )
        self.assertIsNotNone(chat_match, "google_chat default_actions block not found in main.tf")
        chat_actions = re.findall(r'"([^"]+)"', chat_match.group(1))
        self.assertNotIn("create_space", chat_actions)
        for required_chat_action in (
            "send_message",
            "send_message_markdown",
            "create_conversation",
            "add_membership",
            "add_reaction",
        ):
            self.assertIn(required_chat_action, chat_actions)
        # Confluence's create_space default action in variables.tf must remain untouched
        self.assertIn('"create_space"', vars_content)

        for internal_only_action in ["googledocs_update_doc", "googlesheets_update_spreadsheet", "googleslides_update_presentation"]:
            self.assertNotIn(f'"{internal_only_action}"', main_content)

        # Verify people.googleapis.com remains enabled in base_services
        self.assertIn('"people.googleapis.com"', main_content)

    def test_parse_tfvars_nested_workspace_actions_config_and_extra_data_stores(self):
        """parse_tfvars in status.py and configure.py must parse nested workspace_actions_config and extra_data_store_ids cleanly."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tfvars_path = os.path.join(tmpdir, "terraform.tfvars")
            with open(tfvars_path, "w", encoding="utf-8") as f:
                f.write(
                    'customer_id = "testcust"\n'
                    'enable_connectors = true\n'
                    'workspace_actions_config = {\n'
                    '  google_mail = {\n'
                    '    enable_actions = false\n'
                    '  }\n'
                    '  google_calendar = {\n'
                    '    collection_id = "calendar-actions-collection"\n'
                    '    enable_actions = true\n'
                    '    enabled_actions = ["create_event", "update_event"]\n'
                    '  }\n'
                    '}\n'
                    'extra_data_store_ids = {\n'
                    '  non-prod = ["ds-demo-bq", "ds-demo-gcs"]\n'
                    '}\n'
                    'enable_jira_connector = false\n'
                )

            parsed = prism_config_module.read_config(tfvars_path)
            self.assertEqual(parsed.get("customer_id"), "testcust")
            self.assertTrue(parsed.get("enable_connectors"))
            self.assertFalse(parsed.get("enable_jira_connector"))
            wcfg = parsed.get("workspace_actions_config", {})
            self.assertFalse(wcfg.get("google_mail", {}).get("enable_actions"))
            self.assertEqual(wcfg.get("google_calendar", {}).get("collection_id"), "calendar-actions-collection")
            self.assertTrue(wcfg.get("google_calendar", {}).get("enable_actions"))
            self.assertEqual(wcfg.get("google_calendar", {}).get("enabled_actions"), ["create_event", "update_event"])
            extra_ds = parsed.get("extra_data_store_ids", {})
            self.assertEqual(extra_ds.get("non-prod"), ["ds-demo-bq", "ds-demo-gcs"])

    @patch("scripts.verify.make_request")
    def test_verify_workspace_connector_actions_diagnostics(self, mock_make_request):
        """verify.py check_data_connectors must validate Workspace BAP actions, ActionState, and ActionConfigured."""
        connector_payload = {}

        def side_effect(url, **kwargs):
            if url.endswith("/collections"):
                return {
                    "collections": [
                        {"name": "projects/test-proj/locations/global/collections/calendar-collection"}
                    ]
                }
            elif url.endswith("/dataConnector"):
                return connector_payload
            return {}

        mock_make_request.side_effect = side_effect

        # Case 1: Clean FEDERATED-only connector -> ACTIVE
        connector_payload = {
            "name": "projects/test-proj/locations/global/collections/calendar-collection/dataConnector",
            "dataSource": "google_calendar",
            "state": "ACTIVE",
            "connectorModes": ["FEDERATED"],
            "entities": [{"entityName": "google_calendar"}],
        }
        res_fed = verify_module.check_data_connectors("test-proj", "global", "mock-token")
        self.assertEqual(res_fed[0][1], "ACTIVE")
        self.assertIn("Modes: FEDERATED", res_fed[0][2])

        # Case 2: Connector with ACTIONS enabled but isActionConfigured == False -> WARN
        connector_payload = {
            "name": "projects/test-proj/locations/global/collections/calendar-actions-collection/dataConnector",
            "dataSource": "google_calendar",
            "state": "ACTIVE",
            "actionState": "ACTIVE",
            "connectorModes": ["FEDERATED", "ACTIONS"],
            "actionConfig": {"createBapConnection": True, "isActionConfigured": False},
            "bapConfig": {"enabledActions": ["create_event", "update_event"]},
            "entities": [{"entityName": "google_calendar"}],
        }
        res_pending = verify_module.check_data_connectors("test-proj", "global", "mock-token")
        self.assertEqual(res_pending[0][1], "WARN")
        self.assertIn("ActionConfigured: False", res_pending[0][2])
        self.assertIn("ActionsPending:", res_pending[0][2])

        # Case 3: Connector with ACTIONS enabled, BAP actions, ActionState ACTIVE, and isActionConfigured True -> ACTIVE
        connector_payload = {
            "name": "projects/test-proj/locations/global/collections/calendar-actions-collection/dataConnector",
            "dataSource": "google_calendar",
            "state": "ACTIVE",
            "actionState": "ACTIVE",
            "connectorModes": ["FEDERATED", "ACTIONS"],
            "actionConfig": {"isActionConfigured": True, "createBapConnection": True},
            "bapConfig": {
                "supportedConnectorModes": ["ACTIONS"],
                "enabledActions": ["create_event", "update_event"],
            },
            "entities": [{"entityName": "google_calendar"}],
        }
        res_ok = verify_module.check_data_connectors("test-proj", "global", "mock-token")
        self.assertEqual(res_ok[0][1], "ACTIVE")
        self.assertIn("Modes: FEDERATED,ACTIONS", res_ok[0][2])
        self.assertIn("ActionConfigured: True", res_ok[0][2])
        self.assertIn("Actions: 2", res_ok[0][2])

    def test_configure_and_status_workspace_actions_gate(self):
        """Workspace actions under Google-managed OAuth must NOT block Stage 2 or audit_inputs when TF_VAR_workspace_oauth is absent."""
        questions = configure_module.get_interactive_questions()
        q_ws = next((item for item in questions if item.get("id") == "enable_workspace_actions"), None)
        self.assertIsNotNone(q_ws, "enable_workspace_actions question missing from interactive_questions")
        self.assertFalse(q_ws.get("is_multi_select"))

        with tempfile.TemporaryDirectory() as tmpdir:
            tfvars_path = os.path.join(tmpdir, "terraform.tfvars")
            state_path = os.path.join(tmpdir, "terraform.tfstate")
            with open(state_path, "w", encoding="utf-8") as sf:
                json.dump({
                    "version": 4,
                    "resources": [],
                    "outputs": {"project_ids": {"value": {"non-prod": "testcust-non-prod"}}},
                }, sf)

            with open(tfvars_path, "w", encoding="utf-8") as f:
                f.write(
                    'customer_id = "testcust"\n'
                    'customer_name = "Test Cust"\n'
                    'company_domain = "testcust.org"\n'
                    'workspace_customer_id = "C09999999"\n'
                    'billing_account = "012345-6789AB-CDEF01"\n'
                    'environments = ["non-prod"]\n'
                    'planned_connectors = ["workspace"]\n'
                    'enable_connectors = true\n'
                    'enable_workspace_actions = true\n'
                )

            # Under Google-managed OAuth, missing TF_VAR_workspace_oauth must NOT block Stage 2 or audit_inputs
            old_oauth = os.environ.pop("TF_VAR_workspace_oauth", None)
            old_auth = os.environ.pop("TF_VAR_workspace_auth", None)
            try:
                st_ok = status_module.determine_status(
                    workdir=tmpdir,
                    tfvars_path=tfvars_path,
                    state_path=state_path,
                    skip_auth_check=True,
                    skip_tools_check=True,
                )
                self.assertEqual(st_ok["phase"], 3)
                self.assertEqual(st_ok["exit_code"], 0)
                self.assertNotEqual(st_ok.get("phase_name"), "workspace_actions_authorization")
                self.assertNotEqual(st_ok.get("handoff_template"), "workspace_actions")

                parsed = prism_config_module.read_config(tfvars_path, workdir=tmpdir) or {}
                audit = configure_module.audit_inputs(parsed, ["workspace"], workdir=tmpdir)
                missing_names = [m["name"] for m in audit.get("missing_variables", [])]
                self.assertNotIn("workspace_oauth", missing_names)
                self.assertEqual(audit["status"], "ok")
            finally:
                if old_oauth is not None:
                    os.environ["TF_VAR_workspace_oauth"] = old_oauth
                else:
                    os.environ.pop("TF_VAR_workspace_oauth", None)
                if old_auth is not None:
                    os.environ["TF_VAR_workspace_auth"] = old_auth


class TestIssue26WorkspaceActionsManagedOAuth(unittest.TestCase):
    """Issue #26 regressions: Google-managed OAuth for Workspace Actions and valid google_chat default_actions."""

    @staticmethod
    def _extract_hcl_local_block(content, local_name):
        match = re.search(rf"^\s*{re.escape(local_name)}\s*=", content, re.MULTILINE)
        if not match:
            return None
        brace_start = content.find("{", match.end())
        if brace_start == -1:
            return None
        depth = 0
        for idx in range(brace_start, len(content)):
            ch = content[idx]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return content[match.start():idx + 1]
        return None

    def test_workspace_action_params_omit_client_id_and_secret(self):
        """workspace_connector_action_params in main.tf must not inject client_id, client_secret, or auth_type."""
        with open(os.path.join(REPO_ROOT, "main.tf"), "r", encoding="utf-8") as f:
            main_content = f.read()

        block = self._extract_hcl_local_block(main_content, "workspace_connector_action_params")
        self.assertIsNotNone(block, "workspace_connector_action_params local not found in main.tf")
        self.assertIn("sensitive(", block)
        self.assertIn("var.workspace_actions_config", block)
        for forbidden_key in ('"client_id"', '"client_secret"', '"auth_type"'):
            self.assertNotIn(
                forbidden_key,
                block,
                f"workspace_connector_action_params must not inject {forbidden_key} under Google-managed OAuth:\n{block}",
            )

    def test_google_chat_excludes_unsupported_create_space(self):
        """google_chat default_actions in main.tf must exclude create_space and retain valid Chat BAP actions."""
        with open(os.path.join(REPO_ROOT, "main.tf"), "r", encoding="utf-8") as f:
            main_content = f.read()
        with open(os.path.join(REPO_ROOT, "variables.tf"), "r", encoding="utf-8") as f:
            vars_content = f.read()

        chat_match = re.search(
            r'"google_chat"\s*=\s*\{.*?default_actions\s*=\s*\[(.*?)\]',
            main_content,
            re.DOTALL,
        )
        self.assertIsNotNone(chat_match, "google_chat default_actions block not found in main.tf")
        chat_actions = set(re.findall(r'"([^"]+)"', chat_match.group(1)))

        self.assertNotIn("create_space", chat_actions)
        self.assertTrue(
            {
                "send_message",
                "send_message_markdown",
                "create_conversation",
                "add_membership",
                "add_reaction",
            }.issubset(chat_actions),
            f"Expected Chat v2 BAP actions missing from google_chat default_actions: {chat_actions}",
        )
        # Confluence's create_space action in variables.tf must remain untouched
        self.assertIn('"create_space"', vars_content)

    def test_sync_workspace_actions_succeeds_without_oauth_secrets_and_omits_client_params(self):
        """configure.py --sync-workspace-actions must succeed with 0 OAuth secrets and omit client_id/client_secret."""
        recorded = {"patches": []}

        class _WorkspacePatchHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_PATCH(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length) if length > 0 else b""
                body = json.loads(raw.decode("utf-8")) if raw else {}
                recorded["patches"].append({"path": self.path, "body": body})
                resp = json.dumps({"status": "ok"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        with tempfile.TemporaryDirectory() as tmpdir:
            workdir = os.path.join(tmpdir, "work")
            stub_dir = os.path.join(tmpdir, "stubs")
            os.makedirs(workdir, exist_ok=True)
            os.makedirs(stub_dir, exist_ok=True)

            gcloud_stub = os.path.join(stub_dir, "gcloud")
            with open(gcloud_stub, "w", encoding="utf-8") as f:
                f.write('#!/usr/bin/env bash\nprintf "%s\\n" "tok-ws-managed"\nexit 0\n')
            os.chmod(gcloud_stub, 0o755)

            with open(os.path.join(workdir, "terraform.tfvars"), "w", encoding="utf-8") as f:
                f.write(
                    'enable_connectors = true\n'
                    'enable_workspace_actions = true\n'
                )

            state_data = {
                "version": 4,
                "resources": [
                    {
                        "type": "google_discovery_engine_data_connector",
                        "name": "connectors",
                        "instances": [
                            {
                                "index_key": "non-prod-google_calendar",
                                "attributes": {
                                    "data_source": "google_calendar",
                                    "connector_modes": ["FEDERATED", "ACTIONS"],
                                    "project": "test-proj",
                                    "location": "global",
                                    "collection_id": "calendar-collection",
                                },
                            },
                            {
                                "index_key": "non-prod-google_chat",
                                "attributes": {
                                    "data_source": "google_chat",
                                    "connector_modes": ["FEDERATED", "ACTIONS"],
                                    "project": "test-proj",
                                    "location": "global",
                                    "collection_id": "chat-collection",
                                },
                            },
                        ],
                    }
                ],
            }
            with open(os.path.join(workdir, "terraform.tfstate"), "w", encoding="utf-8") as f:
                json.dump(state_data, f)

            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _WorkspacePatchHandler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base_url = f"http://127.0.0.1:{server.server_address[1]}"

            try:
                env = os.environ.copy()
                env["PATH"] = f"{stub_dir}:{env.get('PATH', '')}"
                env["PRISM_DISCOVERYENGINE_BASE_URL"] = base_url
                env["PRISM_HTTP_TIMEOUT_SECONDS"] = "5"
                env.pop("TF_VAR_workspace_oauth", None)
                env.pop("TF_VAR_workspace_auth", None)
                env.pop("GOOGLE_OAUTH_ACCESS_TOKEN", None)

                proc = subprocess.run(
                    [
                        sys.executable,
                        os.path.join(REPO_ROOT, "scripts", "configure.py"),
                        "--sync-workspace-actions",
                        "--workdir",
                        workdir,
                    ],
                    cwd=workdir,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
            finally:
                server.shutdown()
                server.server_close()

            self.assertEqual(
                proc.returncode,
                0,
                f"Expected exit 0 from --sync-workspace-actions without OAuth secrets:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )
            self.assertEqual(
                len(recorded["patches"]),
                2,
                f"Expected 2 PATCH requests for Workspace connectors, got {len(recorded['patches'])}: {recorded['patches']}",
            )
            patched_paths = [p["path"] for p in recorded["patches"]]
            self.assertTrue(
                any("/collections/calendar-collection/dataConnector?updateMask=actionConfig" in p for p in patched_paths),
                f"Missing calendar-collection PATCH: {patched_paths}",
            )
            self.assertTrue(
                any("/collections/chat-collection/dataConnector?updateMask=actionConfig" in p for p in patched_paths),
                f"Missing chat-collection PATCH: {patched_paths}",
            )
            for patch_req in recorded["patches"]:
                action_cfg = patch_req["body"].get("actionConfig", {})
                self.assertTrue(action_cfg.get("isActionConfigured"), f"Missing isActionConfigured=True: {patch_req}")
                self.assertTrue(action_cfg.get("createBapConnection"), f"Missing createBapConnection=True: {patch_req}")
                action_params = action_cfg.get("actionParams") or {}
                self.assertNotIn("client_id", action_params, f"client_id must not be sent: {patch_req}")
                self.assertNotIn("client_secret", action_params, f"client_secret must not be sent: {patch_req}")
                self.assertNotIn("auth_type", action_params, f"auth_type must not be sent: {patch_req}")

    def test_status_does_not_block_workspace_actions_without_oauth_secret(self):
        """status.py --json must advance past Stage 2 when enable_workspace_actions=true and no OAuth secret exists."""
        with tempfile.TemporaryDirectory() as tmpdir:
            with open(os.path.join(tmpdir, "terraform.tfstate"), "w", encoding="utf-8") as sf:
                json.dump(
                    {
                        "version": 4,
                        "resources": [],
                        "outputs": {"project_ids": {"value": {"non-prod": "testcust-non-prod"}}},
                    },
                    sf,
                )
            with open(os.path.join(tmpdir, "terraform.tfvars"), "w", encoding="utf-8") as tf:
                tf.write(
                    'customer_id = "testcust"\n'
                    'customer_name = "Test Cust"\n'
                    'company_domain = "testcust.org"\n'
                    'workspace_customer_id = "C09999999"\n'
                    'billing_account = "012345-6789AB-CDEF01"\n'
                    'environments = ["non-prod"]\n'
                    'planned_connectors = ["workspace"]\n'
                    'enable_connectors = true\n'
                    'enable_workspace_actions = true\n'
                )

            env = os.environ.copy()
            env.pop("TF_VAR_workspace_oauth", None)
            env.pop("TF_VAR_workspace_auth", None)

            proc = subprocess.run(
                [
                    sys.executable,
                    os.path.join(REPO_ROOT, "scripts", "status.py"),
                    "--json",
                    "--workdir",
                    tmpdir,
                    "--skip-auth-check",
                    "--skip-tools-check",
                ],
                cwd=tmpdir,
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )

            self.assertNotEqual(
                proc.returncode,
                2,
                f"status.py --json must NOT block at Stage 2 without workspace OAuth secret:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"Expected exit 0 from status.py --json:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )
            data = json.loads(proc.stdout)
            self.assertGreater(data.get("phase", 0), 2, f"Expected status to advance past Stage 2: {data}")
            self.assertNotEqual(data.get("phase_name"), "workspace_actions_authorization")
            self.assertNotEqual(data.get("handoff_template"), "workspace_actions")


class TestIssue28WorkspaceV2ActionIds(unittest.TestCase):
    """Issue #28 regressions: Discovery Engine v2.0 PUBLIC_GA Workspace default_actions allowlists."""

    V2_PUBLIC_GA_ALLOWLIST = {
        "google_mail": {
            "batch_label_messages",
            "batch_label_threads",
            "batch_unlabel_messages",
            "batch_unlabel_threads",
            "create_draft",
            "create_filter",
            "create_label",
            "delete_filter",
            "delete_label",
            "forward",
            "get_message_attachment",
            "get_thread",
            "label_message",
            "label_thread",
            "list_drafts",
            "list_filters",
            "list_labels",
            "list_threads",
            "reply",
            "search_threads",
            "send_message",
            "unlabel_message",
            "unlabel_thread",
            "update_draft",
            "update_label",
        },
        "google_calendar": {
            "create_event",
            "delete_event",
            "get_event",
            "list_calendars",
            "list_events",
            "respond_to_event",
            "search_events",
            "suggest_time",
            "update_event",
        },
        "google_drive": {
            "copy_file",
            "create_file",
            "download_file_content",
            "get_file_metadata",
            "get_file_permissions",
            "googledocs_read_doc",
            "googledocs_update_doc",
            "googlesheets_get_spreadsheet",
            "googlesheets_get_values",
            "googlesheets_insert_dimension",
            "googlesheets_update_formulas",
            "googlesheets_update_spreadsheet",
            "googlesheets_update_values",
            "googleslides_read_presentation",
            "googleslides_update_presentation",
            "list_recent_files",
            "list_shared_drives",
            "read_file_content",
            "search_files",
            "share_file",
            "trash_file",
            "update_file",
        },
        "google_chat": {
            "add_membership",
            "add_reaction",
            "create_conversation",
            "list_memberships",
            "list_messages",
            "list_messages_markdown",
            "remove_membership",
            "remove_reaction",
            "search_conversations",
            "search_messages",
            "send_message",
            "send_message_markdown",
            "update_membership",
        },
    }

    REJECTED_V1_ACTION_IDS = {
        "create_folder",
        "copy_file_or_folder",
        "upload_file",
        "download_file",
        "reply_to_mail_message",
        "add_label_to_message",
        "download_attachment",
        "reply_to_thread",
        "add_member_to_space",
        "create_space",
        "create_calendar_event",
        "update_calendar_event",
    }

    DEPRECATED_OR_INTERNAL_ACTION_IDS = {
        "get_form",
        "update_form",
        "get_notification_settings",
        "update_notification_settings",
    }

    @classmethod
    def _parse_connector_meta_default_actions(cls, main_content):
        block = TestIssue26WorkspaceActionsManagedOAuth._extract_hcl_local_block(
            main_content, "connector_meta"
        )
        if block is None:
            return None, {}

        actions_by_connector = {}
        entry_pattern = re.compile(
            r'"([^"]+)"\s*=\s*\{(.*?default_actions\s*=\s*\[(.*?)\].*?)\}',
            re.DOTALL,
        )
        for match in entry_pattern.finditer(block):
            connector_key = match.group(1)
            list_body = match.group(3)
            # Strip line comments before extracting quoted action IDs
            cleaned = re.sub(r"(?:#|//).*$", "", list_body, flags=re.MULTILINE)
            actions_by_connector[connector_key] = re.findall(r'"([^"]+)"', cleaned)
        return block, actions_by_connector

    def test_connector_meta_default_actions_are_valid_v2_public_ga_subsets(self):
        """Every connector default_actions list in local.connector_meta must be a non-empty subset of its v2.0 PUBLIC_GA allowlist."""
        with open(os.path.join(REPO_ROOT, "main.tf"), "r", encoding="utf-8") as f:
            main_content = f.read()

        block, parsed = self._parse_connector_meta_default_actions(main_content)
        self.assertIsNotNone(block, "local.connector_meta block not found in main.tf")

        expected_connectors = set(self.V2_PUBLIC_GA_ALLOWLIST.keys())
        self.assertEqual(
            set(parsed.keys()),
            expected_connectors,
            f"Unexpected connectors in local.connector_meta: {sorted(parsed.keys())}",
        )

        for connector, allowlist in self.V2_PUBLIC_GA_ALLOWLIST.items():
            actions = parsed[connector]
            self.assertTrue(
                len(actions) > 0,
                f"default_actions for {connector} in local.connector_meta must be non-empty",
            )
            self.assertEqual(
                len(actions),
                len(set(actions)),
                f"Duplicate action IDs in {connector} default_actions: {actions}",
            )
            invalid = sorted(set(actions) - allowlist)
            self.assertEqual(
                invalid,
                [],
                f"{connector} default_actions contains non-v2.0 PUBLIC_GA action IDs: {invalid}",
            )

    def test_connector_meta_excludes_rejected_v1_and_deprecated_action_ids(self):
        """local.connector_meta must not contain any rejected v1 or deprecated/internal action IDs."""
        with open(os.path.join(REPO_ROOT, "main.tf"), "r", encoding="utf-8") as f:
            main_content = f.read()

        block, parsed = self._parse_connector_meta_default_actions(main_content)
        self.assertIsNotNone(block, "local.connector_meta block not found in main.tf")

        forbidden_ids = self.REJECTED_V1_ACTION_IDS | self.DEPRECATED_OR_INTERNAL_ACTION_IDS
        all_configured_actions = {
            action for actions in parsed.values() for action in actions
        }

        present_in_actions = sorted(all_configured_actions & forbidden_ids)
        self.assertEqual(
            present_in_actions,
            [],
            f"Forbidden v1/deprecated action IDs found in default_actions: {present_in_actions}",
        )

        # Also guard against forbidden action IDs appearing anywhere as string literals in local.connector_meta
        cleaned_block = re.sub(r"(?:#|//).*$", "", block, flags=re.MULTILINE)
        block_literals = set(re.findall(r'"([^"]+)"', cleaned_block))
        present_in_block = sorted(block_literals & forbidden_ids)
        self.assertEqual(
            present_in_block,
            [],
            f"Forbidden v1/deprecated action IDs found in local.connector_meta: {present_in_block}",
        )


class TestMarketingCatalogAndPackager(unittest.TestCase):
    """Contract and adversarial tests for the <= 3 item Low-Code Marketing Asset Pack."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.temp_dir.cleanup()

    def _copy_catalog_to_temp(self):
        import shutil
        dst = os.path.join(self.temp_dir.name, "marketing")
        shutil.copytree(marketing_module.DEFAULT_CATALOG_DIR, dst)
        return dst

    def test_live_marketing_catalog_passes_strict_budget_and_schema(self):
        """Live catalog must contain 2 low-code agents + 1 shared skill (3 <= 3) and pass all checks."""
        report = marketing_module.validate_catalog()
        self.assertTrue(report["valid"], f"Live marketing catalog failed validation: {report['errors']}")
        self.assertEqual(report["total_items"], 3)
        self.assertLessEqual(report["total_items"], 3)
        self.assertEqual(len(report["skills"]), 1)
        self.assertEqual(len(report["agents"]), 2)

        skill_ids = [s["id"] for s in report["skills"]]
        self.assertEqual(skill_ids, ["brand-kit-governance"])

        agent_ids = sorted(a["id"] for a in report["agents"])
        self.assertEqual(agent_ids, ["video-social-motion-agent", "visual-copy-campaign-agent"])

    def test_adversarial_fourth_item_exceeds_budget_and_fails(self):
        """Adding a 4th agent or skill must fail validation with exit code 1."""
        cat_dir = self._copy_catalog_to_temp()
        extra_skill = os.path.join(cat_dir, "skills", "extra-fourth-skill")
        os.makedirs(extra_skill, exist_ok=True)
        with open(os.path.join(extra_skill, "SKILL.md"), "w", encoding="utf-8") as f:
            f.write(
                "---\nname: extra-fourth-skill\ndescription: Extra skill exceeding cap.\n---\n\n"
                + ("Detailed instructions for extra skill. " * 4)
            )

        proc = subprocess.run(
            [
                sys.executable,
                os.path.join(REPO_ROOT, "scripts", "package_marketing_assets.py"),
                "--check",
                "--catalog-dir",
                cat_dir,
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("Catalog budget exceeded: found 4 items", proc.stdout)

    def test_adversarial_broken_skill_reference_and_missing_frontmatter_fails(self):
        """Broken relative reference link or missing YAML frontmatter in SKILL.md must fail."""
        cat_dir = self._copy_catalog_to_temp()
        skill_md = os.path.join(cat_dir, "skills", "brand-kit-governance", "SKILL.md")
        with open(skill_md, "a", encoding="utf-8") as f:
            f.write("\nSee [missing](references/non_existent_guide.md).\n")

        report = marketing_module.validate_catalog(catalog_dir=cat_dir)
        self.assertFalse(report["valid"])
        self.assertTrue(any("non_existent_guide.md" in err for err in report["errors"]))

    def test_adversarial_dangling_attached_skill_in_agent_blueprint_fails(self):
        """Agent blueprint referencing an unknown skill must fail validation."""
        cat_dir = self._copy_catalog_to_temp()
        bp_path = os.path.join(
            cat_dir, "agents", "visual-copy-campaign-agent", "agent_blueprint.json"
        )
        with open(bp_path, "r", encoding="utf-8") as f:
            bp = json.load(f)
        bp["attached_skills"] = ["unknown-skill-id"]
        with open(bp_path, "w", encoding="utf-8") as f:
            json.dump(bp, f)

        report = marketing_module.validate_catalog(catalog_dir=cat_dir)
        self.assertFalse(report["valid"])
        self.assertTrue(any("unknown-skill-id" in err for err in report["errors"]))

    def test_build_packages_creates_deterministic_root_folder_zip_and_manifest(self):
        """--build must emit brand-kit-governance.zip with 'brand-kit-governance/SKILL.md' root layout."""
        import zipfile
        out_dir = os.path.join(self.temp_dir.name, "dist")
        manifest1 = marketing_module.build_packages(output_dir=out_dir)
        self.assertEqual(manifest1["total_items"], 3)
        self.assertEqual(len(manifest1["skills"]), 1)

        zip_path = manifest1["skills"][0]["zip_path"]
        self.assertTrue(os.path.isfile(zip_path))

        with zipfile.ZipFile(zip_path, "r") as zf:
            names = zf.namelist()
            self.assertIn("brand-kit-governance/", names)
            self.assertIn("brand-kit-governance/SKILL.md", names)
            self.assertIn("brand-kit-governance/references/brand_guidelines.template.md", names)
            self.assertIn("brand-kit-governance/references/imagen_prompt_matrix.md", names)
            self.assertIn("brand-kit-governance/references/veo_cinematography_guide.md", names)
            for entry in names:
                self.assertTrue(
                    entry.startswith("brand-kit-governance/"),
                    f"ZIP entry '{entry}' must live under top-level 'brand-kit-governance/' folder",
                )

        # Verify byte-for-byte deterministic SHA-256 across rebuilds
        out_dir_2 = os.path.join(self.temp_dir.name, "dist2")
        manifest2 = marketing_module.build_packages(output_dir=out_dir_2)
        self.assertEqual(manifest1["skills"][0]["sha256"], manifest2["skills"][0]["sha256"])

    def test_marketing_files_contain_zero_leak_patterns(self):
        """All files under catalog/ and marketing scripts must contain zero leak patterns."""
        targets = [
            os.path.join(REPO_ROOT, "scripts", "package_marketing_assets.py"),
            os.path.join(REPO_ROOT, "scripts", "deploy_marketing_assets.py"),
        ]
        for root, _, files in os.walk(os.path.join(REPO_ROOT, "catalog")):
            for fname in files:
                targets.append(os.path.join(root, fname))

        leaks = []
        for path in targets:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                text = f.read().lower()
            for pattern in TestDataScrubbing.LEAK_PATTERNS:
                if pattern.lower() in text:
                    leaks.append((os.path.relpath(path, REPO_ROOT), pattern))
        self.assertEqual(leaks, [], f"Leak patterns detected in marketing files: {leaks}")

    def test_deploy_marketing_skill_display_name_and_workflow_graph_contract(self):
        """Workflow payloads must form valid acyclic trees with skillAgentNames and normalized skill display name."""
        disp = deploy_marketing_module.skill_id_to_display_name("brand-kit-governance")
        self.assertEqual(disp, "Brand Kit Governance")
        self.assertRegex(disp.lower().replace(" ", "-"), r"^[a-z0-9-]+$")

        fake_skill_res = (
            "projects/123456/locations/global/collections/default_collection"
            "/engines/test-engine/assistants/default_assistant/agents/999"
        )
        fake_env = {
            "connectors_by_source": {
                "google_drive": "projects/123456/locations/global/collections/drive-col/dataConnector",
                "confluence": "projects/123456/locations/global/collections/conf-col/dataConnector",
                "slack": "projects/123456/locations/global/collections/slack-col/dataConnector",
            },
            "data_store_specs": [
                {"dataStore": "projects/123456/locations/global/collections/default_collection/dataStores/ds1"}
            ],
        }

        for agent_id in ("visual-copy-campaign-agent", "video-social-motion-agent"):
            ag_dir = os.path.join(marketing_module.DEFAULT_CATALOG_DIR, "agents", agent_id)
            with open(os.path.join(ag_dir, "agent_blueprint.json"), "r", encoding="utf-8") as f:
                bp = json.load(f)
            instr = deploy_marketing_module._extract_system_instruction(
                os.path.join(ag_dir, "AGENT.md")
            )
            payload = deploy_marketing_module.build_workflow_agent_payload(
                blueprint=bp,
                system_instruction=instr,
                skill_resource_name=fake_skill_res,
                env_info=fake_env,
                model="gemini-3.1-pro-preview",
                sharing_scope="ALL_USERS",
            )
            self.assertEqual(payload["sharingConfig"]["scope"], "ALL_USERS")
            self.assertEqual(len(payload["starterPrompts"]), 4)

            wf = payload["workflowAgentDefinition"]
            nodes = wf["agentFlow"]["nodes"]
            edges = wf["agentFlow"]["edges"]
            self.assertEqual(len(nodes), 3)
            self.assertEqual(len(edges), 2)
            self.assertEqual(nodes[0]["id"], wf["triggerNodeId"])
            self.assertEqual(nodes[0]["nodeType"], "CHAT_TRIGGER")

            in_degrees = {}
            for edge in edges:
                tgt = edge["targetNodeId"]
                in_degrees[tgt] = in_degrees.get(tgt, 0) + 1
            for count in in_degrees.values():
                self.assertEqual(count, 1, "Workflow graph must be a strict tree (in-degree <= 1)")

            for node in nodes[1:]:
                self.assertEqual(node["nodeType"], "AGENT_NODE")
                self.assertIn(fake_skill_res, node["agentNode"]["skillAgentNames"])
                self.assertNotIn("${nodes.", node["agentNode"]["instruction"])
                self.assertNotIn(".output.", node["agentNode"]["instruction"])

    @patch("scripts.deploy_marketing_assets.get_access_token", return_value="fake-token")
    @patch("scripts.deploy_marketing_assets.api_request")
    def test_deploy_pack_dry_run_makes_zero_write_requests(self, mock_api, _mock_tok):
        """deploy_pack(dry_run=True) must never issue POST, PATCH, or DELETE requests."""
        def fake_api(method, url, *args, **kwargs):
            self.assertEqual(method, "GET", f"Dry run issued non-GET request: {method} {url}")
            if url.endswith("/engines"):
                return {
                    "engines": [
                        {
                            "name": "projects/123456/locations/global/collections/default_collection/engines/test-engine",
                            "dataStoreIds": ["google-drive-actions-collection_google_drive"],
                        }
                    ]
                }
            if url.endswith("/collections"):
                return {"collections": []}
            return {}

        mock_api.side_effect = fake_api
        out_dir = os.path.join(self.temp_dir.name, "dist_dry")
        res = deploy_marketing_module.deploy_pack(
            project="example-customer-prod",
            engine_id="test-engine",
            output_dir=out_dir,
            dry_run=True,
        )
        self.assertEqual(res["mode"], "DRY_RUN")
        self.assertEqual(res["manifest"]["total_items"], 3)


class TestAdminFeatureProfile(unittest.TestCase):
    """Tests for admin_feature_profile ('opinionated' vs 'default') and engine_features_override."""

    def test_variables_and_main_tf_declare_admin_feature_profile(self):
        with open(os.path.join(REPO_ROOT, "variables.tf"), "r", encoding="utf-8") as f:
            vars_tf = f.read()
        with open(os.path.join(REPO_ROOT, "main.tf"), "r", encoding="utf-8") as f:
            main_tf = f.read()

        self.assertIn('variable "admin_feature_profile"', vars_tf)
        self.assertIn('variable "engine_features_override"', vars_tf)
        self.assertIn("opinionated_engine_features", main_tf)
        self.assertIn('"skills"                               = "FEATURE_STATE_ON"', main_tf)
        self.assertIn('"skill-sharing"                        = "FEATURE_STATE_ON"', main_tf)
        self.assertIn('"skill-sharing-without-admin-approval" = "FEATURE_STATE_ON"', main_tf)
        self.assertIn('"disable-projects"                     = "FEATURE_STATE_OFF"', main_tf)
        self.assertIn('"model-selector"                       = "FEATURE_STATE_ON"', main_tf)
        self.assertIn("features          = length(local.effective_engine_features) > 0 ? local.effective_engine_features : null", main_tf)

    def test_configure_interactive_questions_and_update_tfvars_support_admin_feature_profile(self):
        questions = configure_module.get_interactive_questions()
        q_by_id = {q["id"]: q for q in questions}
        self.assertIn("admin_feature_profile", q_by_id)
        prof_q = q_by_id["admin_feature_profile"]
        self.assertEqual(prof_q["default"], "opinionated")
        opt_values = {o["value"] for o in prof_q["options"]}
        self.assertEqual(opt_values, {"opinionated", "default"})

        with tempfile.TemporaryDirectory() as tmpdir:
            tfvars_path = os.path.join(tmpdir, "terraform.tfvars.json")
            prism_config_module.save_config_updates(
                tfvars_path,
                {"planned_connectors": ["workspace"], "admin_feature_profile": "default"},
                stage=0,
                allow_enable=False,
                workdir=tmpdir,
            )
            parsed = prism_config_module.read_config(tfvars_path)
            self.assertEqual(parsed.get("admin_feature_profile"), "default")

            prism_config_module.save_config_updates(
                tfvars_path,
                {"admin_feature_profile": "opinionated"},
                stage=0,
                allow_enable=False,
                workdir=tmpdir,
            )
            parsed = prism_config_module.read_config(tfvars_path)
            self.assertEqual(parsed.get("admin_feature_profile"), "opinionated")


class TestEngineAssistantTierAndWebGrounding(unittest.TestCase):
    """Contract and unit tests for Search Engine Assistant Tier & Web Grounding split-brain prevention."""

    def test_main_tf_engine_tier_and_assistant_grounding_contracts(self):
        """main.tf, variables.tf, and terraform.tfvars.example must configure SEARCH_TIER_ENTERPRISE, SUBSCRIPTION_TIER_SEARCH_AND_ASSISTANT, and assistant_web_grounding_type."""
        with open(os.path.join(REPO_ROOT, "main.tf"), "r", encoding="utf-8") as f:
            main_tf = f.read()
        with open(os.path.join(REPO_ROOT, "variables.tf"), "r", encoding="utf-8") as f:
            vars_tf = f.read()
        with open(os.path.join(REPO_ROOT, "terraform.tfvars.example"), "r", encoding="utf-8") as f:
            example_tf = f.read()

        self.assertIn('search_tier                = "SEARCH_TIER_ENTERPRISE"', main_tf)
        self.assertIn('required_subscription_tier = "SUBSCRIPTION_TIER_SEARCH_AND_ASSISTANT"', main_tf)
        self.assertIn('search_add_ons             = ["SEARCH_ADD_ON_LLM"]', main_tf)
        self.assertNotIn("SEARCH_TIER_STANDARD", main_tf)
        self.assertNotIn("search_engine_config[0].search_tier", main_tf)
        self.assertIn("web_grounding_type = var.assistant_web_grounding_type", main_tf)

        self.assertIn('variable "assistant_web_grounding_type"', vars_tf)
        self.assertIn('"WEB_GROUNDING_TYPE_GOOGLE_SEARCH"', vars_tf)
        self.assertIn('"WEB_GROUNDING_TYPE_ENTERPRISE_WEB_SEARCH"', vars_tf)
        self.assertIn('"WEB_GROUNDING_TYPE_DISABLED"', vars_tf)
        self.assertIn("Canvas", vars_tf)

        self.assertTrue(
            re.search(
                r'^\s*assistant_web_grounding_type\s*=\s*"WEB_GROUNDING_TYPE_GOOGLE_SEARCH"',
                example_tf,
                re.MULTILINE,
            ),
            "assistant_web_grounding_type must default to WEB_GROUNDING_TYPE_GOOGLE_SEARCH in terraform.tfvars.example",
        )
        self.assertIn("WEB_GROUNDING_TYPE_ENTERPRISE_WEB_SEARCH", example_tf)
        self.assertIn("Canvas", example_tf)

    def test_configure_validates_assistant_web_grounding_type(self):
        """configure.py accepts valid assistant_web_grounding_type values and rejects invalid ones."""
        with tempfile.TemporaryDirectory() as tmpdir:
            cmd_base = [sys.executable, os.path.join(REPO_ROOT, "scripts", "configure.py"), "--workdir", tmpdir]

            proc_ok = subprocess.run(
                cmd_base + ["--apply-json", json.dumps({"assistant_web_grounding_type": "WEB_GROUNDING_TYPE_ENTERPRISE_WEB_SEARCH"})],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr)
            parsed = prism_config_module.read_config(workdir=tmpdir)
            self.assertEqual(parsed.get("assistant_web_grounding_type"), "WEB_GROUNDING_TYPE_ENTERPRISE_WEB_SEARCH")

            proc_set = subprocess.run(
                cmd_base + ["--set", "assistant_web_grounding_type=WEB_GROUNDING_TYPE_DISABLED"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc_set.returncode, 0, proc_set.stderr)
            parsed2 = prism_config_module.read_config(workdir=tmpdir)
            self.assertEqual(parsed2.get("assistant_web_grounding_type"), "WEB_GROUNDING_TYPE_DISABLED")

            proc_bad = subprocess.run(
                cmd_base + ["--apply-json", json.dumps({"assistant_web_grounding_type": "WEB_GROUNDING_INVALID"})],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc_bad.returncode, 1)
            self.assertIn("Invalid assistant_web_grounding_type", proc_bad.stdout + proc_bad.stderr)

    @patch("scripts.verify.make_request")
    def test_verify_check_search_engine_tier_and_regional_host(self, mock_make_request):
        """verify.check_search_engine uses v1alpha + regional host and flags missing SUBSCRIPTION_TIER_SEARCH_AND_ASSISTANT."""
        captured_urls = []
        engine_payload = {}

        def side_effect(url, **kwargs):
            captured_urls.append(url)
            return engine_payload

        mock_make_request.side_effect = side_effect

        # Case 1: Compliant intranet engine in regional 'us' location -> ACTIVE
        engine_payload = {
            "engines": [
                {
                    "name": "projects/123456/locations/us/collections/default_collection/engines/acme-prod-search-engine",
                    "displayName": "Acme (Production) Search App",
                    "appType": "APP_TYPE_INTRANET",
                    "dataStoreIds": ["drive-collection_google_drive"],
                    "searchEngineConfig": {
                        "searchTier": "SEARCH_TIER_ENTERPRISE",
                        "requiredSubscriptionTier": "SUBSCRIPTION_TIER_SEARCH_AND_ASSISTANT",
                        "searchAddOns": ["SEARCH_ADD_ON_LLM"],
                    },
                    "features": {"skills": "FEATURE_STATE_ON"},
                }
            ]
        }
        res_ok = verify_module.check_search_engine("acme-prod", "us", "mock-token")
        self.assertTrue(captured_urls[-1].startswith("https://us-discoveryengine.googleapis.com/v1alpha/"))
        self.assertEqual(len(res_ok), 1)
        self.assertEqual(res_ok[0][1], "ACTIVE")
        self.assertIn("Tier: SEARCH_TIER_ENTERPRISE", res_ok[0][2])
        self.assertIn("SubTier: SUBSCRIPTION_TIER_SEARCH_AND_ASSISTANT", res_ok[0][2])

        # Case 2: Intranet engine missing requiredSubscriptionTier -> ERROR
        engine_payload = {
            "engines": [
                {
                    "name": "projects/123456/locations/global/collections/default_collection/engines/acme-prod-search-engine",
                    "displayName": "Acme (Production) Search App",
                    "appType": "APP_TYPE_INTRANET",
                    "dataStoreIds": ["drive-collection_google_drive"],
                    "searchEngineConfig": {
                        "searchTier": "SEARCH_TIER_STANDARD",
                    },
                }
            ]
        }
        res_err = verify_module.check_search_engine("acme-prod", "global", "mock-token")
        self.assertTrue(captured_urls[-1].startswith("https://discoveryengine.googleapis.com/v1alpha/"))
        self.assertEqual(res_err[0][1], "ERROR")
        self.assertIn("SubTier: SUBSCRIPTION_TIER_UNSPECIFIED", res_err[0][2])
        self.assertIn("SUBSCRIPTION_TIER_SEARCH_AND_ASSISTANT", res_err[0][2])

    @patch("scripts.verify.make_request")
    def test_verify_check_assistant_widget_config_split_brain(self, mock_make_request):
        """verify.check_assistant flags ERROR when assistant enables web grounding but WidgetConfig.assistantSettings is null/False."""
        assistant_payload = {}
        widget_payload = {}

        def side_effect(url, **kwargs):
            if url.endswith("/engines"):
                return {
                    "engines": [
                        {
                            "name": "projects/123456/locations/global/collections/default_collection/engines/acme-prod-search-engine",
                            "appType": "APP_TYPE_INTRANET",
                        }
                    ]
                }
            if url.endswith("/assistants/default_assistant"):
                return assistant_payload
            if url.endswith("/widgetConfigs/default_search_widget_config"):
                return widget_payload
            return {}

        mock_make_request.side_effect = side_effect

        # Case 1: Split-brain — default_assistant has Google Search, widgetConfig.assistantSettings is null -> ERROR
        assistant_payload = {"webGroundingType": "WEB_GROUNDING_TYPE_GOOGLE_SEARCH"}
        widget_payload = {"name": "default_search_widget_config", "assistantSettings": None}
        res_null = verify_module.check_assistant("acme-prod", "global", "mock-token")
        self.assertEqual(res_null[0][1], "ERROR")
        self.assertIn("WidgetWebGrounding: False", res_null[0][2])
        self.assertIn("Split-Brain", res_null[0][2])

        # Case 2: Split-brain — Enterprise Web Search enabled, googleSearchGroundingEnabled is False -> ERROR
        assistant_payload = {"webGroundingType": "WEB_GROUNDING_TYPE_ENTERPRISE_WEB_SEARCH"}
        widget_payload = {"assistantSettings": {"googleSearchGroundingEnabled": False}}
        res_false = verify_module.check_assistant("acme-prod", "global", "mock-token")
        self.assertEqual(res_false[0][1], "ERROR")
        self.assertIn("WidgetWebGrounding: False", res_false[0][2])

        # Case 3: Healthy — both default_assistant and widgetConfig enable web grounding -> ACTIVE
        assistant_payload = {"webGroundingType": "WEB_GROUNDING_TYPE_GOOGLE_SEARCH"}
        widget_payload = {"assistantSettings": {"googleSearchGroundingEnabled": True}}
        res_ok = verify_module.check_assistant("acme-prod", "global", "mock-token")
        self.assertEqual(res_ok[0][1], "ACTIVE")
        self.assertIn("Web Grounding: WEB_GROUNDING_TYPE_GOOGLE_SEARCH", res_ok[0][2])
        self.assertIn("WidgetWebGrounding: True", res_ok[0][2])

        # Case 4: Intentionally disabled web grounding -> ACTIVE even when widget grounding is False
        assistant_payload = {"webGroundingType": "WEB_GROUNDING_TYPE_DISABLED"}
        widget_payload = {"assistantSettings": {"googleSearchGroundingEnabled": False}}
        res_disabled = verify_module.check_assistant("acme-prod", "global", "mock-token")
        self.assertEqual(res_disabled[0][1], "ACTIVE")
        self.assertIn("Web Grounding: WEB_GROUNDING_TYPE_DISABLED", res_disabled[0][2])


class TestRelease1Guardrails(unittest.TestCase):
    """Release 1 (v1.5.1) guardrails: fail-closed corrupt state, status wording, --deep removal, bootstrap plan guard, CI parity."""

    def _write_valid_tfvars(self, directory):
        tfvars_path = os.path.join(directory, "terraform.tfvars")
        with open(tfvars_path, "w", encoding="utf-8") as f:
            f.write(
                'customer_id = "testcust"\n'
                'customer_name = "Test Customer"\n'
                'company_domain = "testcust.org"\n'
                'workspace_customer_id = "C09999999"\n'
                'billing_account = "012345-6789AB-CDEF01"\n'
                'environments = ["non-prod", "prod"]\n'
            )
        return tfvars_path

    def test_corrupt_state_fails_closed_in_status_and_configure(self):
        """Corrupt terraform.tfstate must fail closed in status.py (exit 1, phase 0, state_mismatch) and configure.py (stage 0)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tfvars_path = self._write_valid_tfvars(tmpdir)
            corrupt_state_path = os.path.join(tmpdir, "terraform.tfstate")
            with open(corrupt_state_path, "w", encoding="utf-8") as f:
                f.write("{corrupt json: [unclosed")

            # 1. status.py --json --skip-auth-check --skip-tools-check
            status_proc = subprocess.run(
                [
                    sys.executable,
                    os.path.join(REPO_ROOT, "scripts", "status.py"),
                    "--json",
                    "--skip-auth-check",
                    "--skip-tools-check",
                    "--workdir", tmpdir,
                    "--tfvars-file", tfvars_path,
                    "--state-file", corrupt_state_path,
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
            )
            self.assertEqual(status_proc.returncode, 1, f"Expected exit 1, got {status_proc.returncode}: {status_proc.stderr}")
            status_payload = json.loads(status_proc.stdout)
            self.assertEqual(status_payload["phase"], 0)
            self.assertEqual(status_payload["handoff_template"], "state_mismatch")

            # 2. configure.py --check --json
            cfg_proc = subprocess.run(
                [
                    sys.executable,
                    os.path.join(REPO_ROOT, "scripts", "configure.py"),
                    "--check",
                    "--json",
                    "--workdir", tmpdir,
                    "--tfvars-file", tfvars_path,
                    "--state-file", corrupt_state_path,
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
            )
            cfg_payload = json.loads(cfg_proc.stdout)
            self.assertEqual(cfg_payload["stage"], 0, f"Expected stage 0 on corrupt state, got {cfg_payload}")
            self.assertNotEqual(cfg_payload["stage"], 1)

    def test_status_make_command_and_docs_wording(self):
        """make -n status ARGS=\"--json\" must succeed and operator docs must not contain 'make status --json'."""
        make_proc = subprocess.run(
            ["make", "-n", "status", 'ARGS=--json'],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(make_proc.returncode, 0, f"make -n status ARGS=\"--json\" failed: {make_proc.stderr}")

        operator_docs = [
            "AGENTS.md",
            ".agent/workflows/deploy.md",
            "README.md",
            "RUNBOOK.md",
            "GEMINI.md",
            "PRACTITIONERS_GUIDE.md",
            "docs/CONNECTORS_ROADMAP.md",
        ]
        for rel_path in operator_docs:
            abs_path = os.path.join(REPO_ROOT, rel_path)
            self.assertTrue(os.path.isfile(abs_path), f"Expected operator doc to exist: {rel_path}")
            with open(abs_path, "r", encoding="utf-8") as f:
                content = f.read()
            self.assertNotIn(
                "make status --json",
                content,
                f"{rel_path} still contains broken 'make status --json' (must use 'make status ARGS=\"--json\"')",
            )

    def test_status_deep_flag_removed(self):
        """scripts/status.py must reject --deep and omit it from --help."""
        status_script = os.path.join(REPO_ROOT, "scripts", "status.py")

        deep_proc = subprocess.run(
            [sys.executable, status_script, "--deep"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(deep_proc.returncode, 0, "status.py --deep must exit non-zero")
        self.assertIn("--deep", deep_proc.stderr)

        help_proc = subprocess.run(
            [sys.executable, status_script, "--help"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(help_proc.returncode, 0)
        self.assertNotIn("--deep", help_proc.stdout)

    def test_bootstrap_sh_enforces_saved_plan_and_plan_guard(self):
        """bootstrap.sh must run init -> plan -out -> plan_guard -> apply <plan>, block on deletions, and avoid bare apply advice."""
        bootstrap_script = os.path.join(REPO_ROOT, "bootstrap.sh")
        self.assertTrue(os.path.isfile(bootstrap_script), f"bootstrap.sh not found at {bootstrap_script}")

        with tempfile.TemporaryDirectory() as tmpdir:
            stub_dir = os.path.join(tmpdir, "stubs")
            os.makedirs(stub_dir, exist_ok=True)

            gcloud_stub = os.path.join(stub_dir, "gcloud")
            with open(gcloud_stub, "w", encoding="utf-8") as f:
                f.write(
                    "#!/usr/bin/env bash\n"
                    'printf "%s\\n" "$*" >> "${STUB_GCLOUD_LOG}"\n'
                    'if [ "${1:-}" = "config" ] && [ "${2:-}" = "get-value" ]; then\n'
                    '  echo "tester@example.com"\n'
                    "fi\n"
                    "exit 0\n"
                )
            os.chmod(gcloud_stub, 0o755)

            terraform_stub = os.path.join(stub_dir, "terraform")
            with open(terraform_stub, "w", encoding="utf-8") as f:
                f.write(
                    "#!/usr/bin/env bash\n"
                    'printf "%s\\n" "$*" >> "${STUB_TF_LOG}"\n'
                    'subcmd="${1:-}"\n'
                    'if [ "${subcmd}" = "plan" ]; then\n'
                    '  out_path=""\n'
                    '  prev=""\n'
                    '  for arg in "$@"; do\n'
                    '    if [ "${prev}" = "-out" ]; then\n'
                    '      out_path="${arg}"\n'
                    '      prev=""\n'
                    '    elif [[ "${arg}" == -out=* ]]; then\n'
                    '      out_path="${arg#-out=}"\n'
                    '    elif [ "${arg}" = "-out" ]; then\n'
                    '      prev="-out"\n'
                    "    fi\n"
                    "  done\n"
                    '  if [ -n "${out_path}" ]; then\n'
                    '    mkdir -p "$(dirname "${out_path}")"\n'
                    '    printf "FAKE_TFPLAN_BINARY\\n" > "${out_path}"\n'
                    "  fi\n"
                    "  exit 0\n"
                    'elif [ "${subcmd}" = "show" ]; then\n'
                    '  cat "${STUB_TF_PLAN_JSON}"\n'
                    "  exit 0\n"
                    "fi\n"
                    "exit 0\n"
                )
            os.chmod(terraform_stub, 0o755)

            def run_case(case_name, plan_obj):
                case_dir = os.path.join(tmpdir, case_name)
                os.makedirs(case_dir, exist_ok=True)
                gcloud_log = os.path.join(case_dir, "gcloud.log")
                tf_log = os.path.join(case_dir, "terraform.log")
                plan_json_path = os.path.join(case_dir, "plan.json")
                with open(plan_json_path, "w", encoding="utf-8") as f:
                    json.dump(plan_obj, f)

                env = os.environ.copy()
                env.pop("ALLOW_DESTROY", None)
                env["PATH"] = f"{stub_dir}:{env.get('PATH', '/usr/bin:/bin')}"
                env["BOOTSTRAP_PROJECT"] = "test-proj"
                env["STUB_GCLOUD_LOG"] = gcloud_log
                env["STUB_TF_LOG"] = tf_log
                env["STUB_TF_PLAN_JSON"] = plan_json_path

                which_proc = subprocess.run(
                    ["bash", "-c", "command -v gcloud && command -v terraform"],
                    cwd=case_dir,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                resolved = [line.strip() for line in which_proc.stdout.splitlines() if line.strip()]
                self.assertEqual(resolved, [gcloud_stub, terraform_stub])

                proc = subprocess.run(
                    ["bash", bootstrap_script],
                    cwd=case_dir,
                    env=env,
                    capture_output=True,
                    text=True,
                )
                tf_calls = []
                if os.path.exists(tf_log):
                    with open(tf_log, "r", encoding="utf-8") as f:
                        tf_calls = [line.strip() for line in f if line.strip()]
                return proc, tf_calls

            # Case 1: 0 deletions -> init, plan -out=<file>, show -json, apply <file>
            safe_plan = {
                "resource_changes": [
                    {
                        "address": 'google_project.projects["non-prod"]',
                        "type": "google_project",
                        "change": {"actions": ["create"]},
                    }
                ]
            }
            proc_safe, tf_calls_safe = run_case("case_safe", safe_plan)
            self.assertEqual(
                proc_safe.returncode,
                0,
                f"Expected safe bootstrap.sh to succeed, got {proc_safe.returncode}\nSTDOUT:\n{proc_safe.stdout}\nSTDERR:\n{proc_safe.stderr}",
            )

            subcmds = [c.split()[0] for c in tf_calls_safe]
            self.assertIn("init", subcmds, f"Expected terraform init in {tf_calls_safe}")
            self.assertIn("plan", subcmds, f"Expected terraform plan in {tf_calls_safe}")
            self.assertIn("apply", subcmds, f"Expected terraform apply in {tf_calls_safe}")

            init_idx = subcmds.index("init")
            plan_idx = subcmds.index("plan")
            apply_idx = subcmds.index("apply")
            self.assertLess(init_idx, plan_idx, f"init must precede plan: {tf_calls_safe}")
            self.assertLess(plan_idx, apply_idx, f"plan must precede apply: {tf_calls_safe}")

            plan_call = tf_calls_safe[plan_idx]
            out_match = re.search(r"-out(?:=|\s+)(\S+)", plan_call)
            self.assertIsNotNone(out_match, f"terraform plan must specify -out=<file>: {plan_call}")
            saved_plan_file = out_match.group(1)

            apply_calls = [c for c in tf_calls_safe if c.split()[0] == "apply"]
            for apply_call in apply_calls:
                self.assertIn(
                    saved_plan_file,
                    apply_call,
                    f"terraform apply must apply the saved plan file '{saved_plan_file}', got: {apply_call}",
                )

            self.assertNotIn(
                "terraform apply",
                proc_safe.stdout,
                "bootstrap.sh next steps must not advise bare 'terraform apply'",
            )

            # Case 2: 1 deletion -> non-zero exit and NO terraform apply recorded
            destructive_plan = {
                "resource_changes": [
                    {
                        "address": 'google_project.projects["prod"]',
                        "type": "google_project",
                        "change": {"actions": ["delete"]},
                    }
                ]
            }
            proc_dest, tf_calls_dest = run_case("case_destructive", destructive_plan)
            self.assertNotEqual(proc_dest.returncode, 0, "Destructive plan must cause bootstrap.sh to exit non-zero")
            dest_subcmds = [c.split()[0] for c in tf_calls_dest]
            self.assertIn("plan", dest_subcmds, f"Expected terraform plan before guard failure: {tf_calls_dest}")
            self.assertNotIn("apply", dest_subcmds, f"terraform apply must NOT run on destructive plan: {tf_calls_dest}")

    def test_ci_workflow_runs_marketing_assets_check(self):
        """CI workflow .github/workflows/terraform.yml must run package_marketing_assets.py --check."""
        ci_path = os.path.join(REPO_ROOT, ".github", "workflows", "terraform.yml")
        self.assertTrue(os.path.isfile(ci_path), f"CI workflow not found at {ci_path}")
        with open(ci_path, "r", encoding="utf-8") as f:
            content = f.read()
        self.assertIn("package_marketing_assets.py --check", content)


class TestRelease2SecretHygiene(unittest.TestCase):
    """Release 2 (v1.5.2) secret hygiene: safe 0600 credentials, no shell sourcing, token scoping, plan modes, TF sensitivity."""

    CONNECTOR_TF_VARS = {
        "workspace": "TF_VAR_workspace_oauth",
        "jira": "TF_VAR_jira_auth",
        "confluence": "TF_VAR_confluence_auth",
        "slack": "TF_VAR_slack_auth",
        "hubspot": "TF_VAR_hubspot_auth",
    }

    def _import_credentials(self):
        import scripts.credentials as credentials_module
        return credentials_module

    def _prepare_make_workdir(self, tmpdir):
        """Copy Makefile and scripts/ into an isolated temp working directory."""
        workdir = os.path.join(tmpdir, "work")
        os.makedirs(workdir, exist_ok=True)
        shutil.copy2(os.path.join(REPO_ROOT, "Makefile"), os.path.join(workdir, "Makefile"))
        shutil.copytree(os.path.join(REPO_ROOT, "scripts"), os.path.join(workdir, "scripts"))
        return workdir

    def _create_gcloud_stub(self, stub_dir, token="dummy-token"):
        gcloud_stub = os.path.join(stub_dir, "gcloud")
        with open(gcloud_stub, "w", encoding="utf-8") as f:
            f.write(
                "#!/usr/bin/env bash\n"
                f'printf "%s\\n" "{token}"\n'
                "exit 0\n"
            )
        os.chmod(gcloud_stub, 0o755)
        return gcloud_stub

    def _create_terraform_stub(self, stub_dir):
        """Create a Python terraform stub that dumps env on plan, writes -out respecting umask, and serves clean show -json."""
        tf_stub = os.path.join(stub_dir, "terraform")
        with open(tf_stub, "w", encoding="utf-8") as f:
            f.write(
                f"#!{sys.executable}\n"
                "import json, os, sys\n"
                "args = sys.argv[1:]\n"
                "subcmd = args[0] if args else ''\n"
                "if subcmd == 'plan':\n"
                "    dump_path = os.environ.get('STUB_TF_ENV_DUMP')\n"
                "    if dump_path:\n"
                "        with open(dump_path, 'w', encoding='utf-8') as df:\n"
                "            json.dump(dict(os.environ), df)\n"
                "    out_path = ''\n"
                "    i = 1\n"
                "    while i < len(args):\n"
                "        if args[i] == '-out' and i + 1 < len(args):\n"
                "            out_path = args[i + 1]\n"
                "            i += 2\n"
                "        elif args[i].startswith('-out='):\n"
                "            out_path = args[i][5:]\n"
                "            i += 1\n"
                "        else:\n"
                "            i += 1\n"
                "    if out_path:\n"
                "        with open(out_path, 'w', encoding='utf-8') as pf:\n"
                "            pf.write('FAKE_TFPLAN_BINARY\\n')\n"
                "    sys.exit(0)\n"
                "elif subcmd == 'show':\n"
                "    print(json.dumps({'resource_changes': []}))\n"
                "    sys.exit(0)\n"
                "sys.exit(0)\n"
            )
        os.chmod(tf_stub, 0o755)
        return tf_stub

    def _clean_env_with_stubs(self, stub_dir):
        env = os.environ.copy()
        env.pop("GOOGLE_OAUTH_ACCESS_TOKEN", None)
        for k in list(env.keys()):
            if k.startswith("TF_VAR_"):
                env.pop(k, None)
        env["PATH"] = f"{stub_dir}:{env.get('PATH', '/usr/bin:/bin')}"
        return env

    def test_credentials_special_chars_roundtrip_and_legacy_compat(self):
        """Special chars (', $, backtick, newline, shell injection) round-trip byte-identically for all 5 connectors without shell eval; legacy export format remains readable."""
        creds = self._import_credentials()

        with tempfile.TemporaryDirectory() as tmpdir:
            pwn_marker_1 = os.path.join(tmpdir, "pwn_touch_1")
            pwn_marker_2 = os.path.join(tmpdir, "pwn_touch_2")

            expected_payloads = {}
            for connector in self.CONNECTOR_TF_VARS:
                payload = {
                    "client_id": f"{connector}-id-$HOME",
                    "client_secret": (
                        f"s'ecret-$USER-`touch {pwn_marker_1}`\n"
                        f"line2'; touch {pwn_marker_2} #"
                    ),
                }
                expected_payloads[connector] = payload
                creds.write_connector_credentials(tmpdir, connector, payload)

                env_path = os.path.join(tmpdir, f".env.{connector}")
                self.assertTrue(os.path.isfile(env_path), f"Expected {env_path} to be created")
                with open(env_path, "r", encoding="utf-8") as f:
                    raw = f.read()
                self.assertFalse(raw.lstrip().startswith("export "), f"{env_path} must be pure JSON, not shell export")

                read_back = creds.read_connector_credentials(tmpdir, connector)
                self.assertEqual(read_back, payload, f"Round-trip mismatch for {connector}")

            loaded_env = creds.load_tf_var_env(tmpdir, base_env={}, with_token=False)
            for connector, tf_var in self.CONNECTOR_TF_VARS.items():
                self.assertIn(tf_var, loaded_env, f"Missing {tf_var} in loaded env")
                self.assertEqual(
                    json.loads(loaded_env[tf_var]),
                    expected_payloads[connector],
                    f"Env value mismatch for {tf_var}",
                )

            self.assertFalse(os.path.exists(pwn_marker_1), "Backtick command injection executed!")
            self.assertFalse(os.path.exists(pwn_marker_2), "Quote-break command injection executed!")

            # Backward-compatible reading of legacy export TF_VAR_jira_auth='...' format
            legacy_dir = os.path.join(tmpdir, "legacy")
            os.makedirs(legacy_dir, exist_ok=True)
            with open(os.path.join(legacy_dir, ".env.jira"), "w", encoding="utf-8") as f:
                f.write("export TF_VAR_jira_auth='{\"client_id\":\"abc\"}'\n")

            self.assertEqual(
                creds.read_connector_credentials(legacy_dir, "jira"),
                {"client_id": "abc"},
                "Legacy export TF_VAR_jira_auth file must remain readable",
            )
            self.assertTrue(creds.has_connector_credentials(legacy_dir, "jira"))

    def test_credential_files_mode_0600_under_umask_000(self):
        """Credential files written by credentials.py and _prism_config.py:save_config_updates must be mode 0600 even under umask 000."""
        with tempfile.TemporaryDirectory() as tmpdir:
            creds_dir = os.path.join(tmpdir, "creds_direct")
            tfvars_dir = os.path.join(tmpdir, "via_configure")
            os.makedirs(creds_dir, exist_ok=True)
            os.makedirs(tfvars_dir, exist_ok=True)

            child_script = (
                "import os, sys\n"
                f"sys.path.insert(0, {REPO_ROOT!r})\n"
                "os.umask(0)\n"
                "import scripts.credentials as creds\n"
                "import scripts._prism_config as cfg\n"
                f"creds_dir = {creds_dir!r}\n"
                f"tfvars_dir = {tfvars_dir!r}\n"
                "for conn in ('workspace', 'jira', 'confluence', 'slack', 'hubspot'):\n"
                "    creds.write_connector_credentials(creds_dir, conn, {'client_secret': f'{conn}-secret'})\n"
                "tfvars_path = os.path.join(tfvars_dir, 'terraform.tfvars.json')\n"
                "cfg.save_config_updates(tfvars_path, {\n"
                "    'customer_id': 'testcust',\n"
                "    'jira_auth': {'client_id': 'jid', 'client_secret': 'jira-super-secret'},\n"
                "    'hubspot_auth': {'oauth_access_token': 'hs-super-secret'},\n"
                "    'workspace_oauth': {'client_id': 'wid', 'client_secret': 'ws-super-secret'},\n"
                "    'confluence_auth': {'api_token': 'conf-super-secret'},\n"
                "    'slack_auth': {'bot_token': 'slack-super-secret'},\n"
                "}, workdir=tfvars_dir)\n"
            )
            proc = subprocess.run(
                [sys.executable, "-c", child_script],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"Subprocess failed under umask 000:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )

            for conn in self.CONNECTOR_TF_VARS:
                direct_path = os.path.join(creds_dir, f".env.{conn}")
                self.assertTrue(os.path.isfile(direct_path), f"Missing {direct_path}")
                mode = os.stat(direct_path).st_mode & 0o777
                self.assertEqual(mode, 0o600, f"{direct_path} mode was {oct(mode)}, expected 0o600")

                cfg_path = os.path.join(tfvars_dir, f".env.{conn}")
                self.assertTrue(os.path.isfile(cfg_path), f"Missing {cfg_path} from save_config_updates")
                cfg_mode = os.stat(cfg_path).st_mode & 0o777
                self.assertEqual(cfg_mode, 0o600, f"{cfg_path} mode was {oct(cfg_mode)}, expected 0o600")

            with open(os.path.join(tfvars_dir, "terraform.tfvars.json"), "r", encoding="utf-8") as f:
                tfvars_text = f.read()
            for leaked in ("jira-super-secret", "hs-super-secret", "ws-super-secret", "conf-super-secret", "slack-super-secret"):
                self.assertNotIn(leaked, tfvars_text, f"Secret '{leaked}' must not be written to terraform.tfvars.json")

    def test_make_plan_connectors_loads_all_five_credentials_without_shell_sourcing(self):
        """make plan-connectors must pass all 5 TF_VAR_* credentials byte-identically to terraform without shell execution."""
        with tempfile.TemporaryDirectory() as tmpdir:
            workdir = self._prepare_make_workdir(tmpdir)
            stub_dir = os.path.join(tmpdir, "stubs")
            os.makedirs(stub_dir, exist_ok=True)
            gcloud_stub = self._create_gcloud_stub(stub_dir, token="dummy-token")
            tf_stub = self._create_terraform_stub(stub_dir)

            pwn_marker = os.path.join(tmpdir, "pwn_make_plan")
            payloads = {
                "workspace": {"client_id": "ws-id", "client_secret": "ws-sec"},
                "jira": {"client_id": "jira-id", "client_secret": f"j'$(touch {pwn_marker})-`touch {pwn_marker}`\nline2"},
                "confluence": {"client_id": "conf-id", "api_token": "conf'tok$1"},
                "slack": {"bot_token": "xoxb-slack'tok"},
                "hubspot": {"oauth_access_token": "hs-tok$2"},
            }
            for conn, payload in payloads.items():
                with open(os.path.join(workdir, f".env.{conn}"), "w", encoding="utf-8") as f:
                    json.dump(payload, f)

            env_dump = os.path.join(tmpdir, "tf_env.json")
            env = self._clean_env_with_stubs(stub_dir)
            env["STUB_TF_ENV_DUMP"] = env_dump

            which_proc = subprocess.run(
                ["bash", "-c", "command -v gcloud && command -v terraform"],
                cwd=workdir,
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(
                [line.strip() for line in which_proc.stdout.splitlines() if line.strip()],
                [gcloud_stub, tf_stub],
            )

            proc = subprocess.run(
                ["make", "plan-connectors"],
                cwd=workdir,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"make plan-connectors failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )
            self.assertFalse(os.path.exists(pwn_marker), "Shell injection executed during make plan-connectors!")

            with open(env_dump, "r", encoding="utf-8") as f:
                tf_env = json.load(f)
            for conn, tf_var in self.CONNECTOR_TF_VARS.items():
                self.assertIn(tf_var, tf_env, f"Expected {tf_var} in terraform env")
                self.assertEqual(
                    json.loads(tf_env[tf_var]),
                    payloads[conn],
                    f"{tf_var} in terraform env was not byte-identical to .env.{conn}",
                )

    def test_make_token_export_scoping(self):
        """GOOGLE_OAUTH_ACCESS_TOKEN must reach terraform in plan-connectors, but NOT python3 in status or licenses-dryrun."""
        with tempfile.TemporaryDirectory() as tmpdir:
            workdir = self._prepare_make_workdir(tmpdir)

            # Part 1: make plan-connectors -> stub terraform receives GOOGLE_OAUTH_ACCESS_TOKEN == "dummy-token"
            tf_stub_dir = os.path.join(tmpdir, "stubs_tf")
            os.makedirs(tf_stub_dir, exist_ok=True)
            self._create_gcloud_stub(tf_stub_dir, token="dummy-token")
            self._create_terraform_stub(tf_stub_dir)

            tf_env_dump = os.path.join(tmpdir, "tf_env.json")
            env_tf = self._clean_env_with_stubs(tf_stub_dir)
            env_tf["STUB_TF_ENV_DUMP"] = tf_env_dump

            plan_proc = subprocess.run(
                ["make", "plan-connectors"],
                cwd=workdir,
                env=env_tf,
                capture_output=True,
                text=True,
            )
            self.assertEqual(
                plan_proc.returncode,
                0,
                f"make plan-connectors failed:\nSTDOUT:\n{plan_proc.stdout}\nSTDERR:\n{plan_proc.stderr}",
            )
            with open(tf_env_dump, "r", encoding="utf-8") as f:
                tf_env = json.load(f)
            self.assertEqual(
                tf_env.get("GOOGLE_OAUTH_ACCESS_TOKEN"),
                "dummy-token",
                "Expected GOOGLE_OAUTH_ACCESS_TOKEN='dummy-token' in terraform env during plan-connectors",
            )

            # Part 2: make status and make licenses-dryrun -> stub python3 must NOT receive GOOGLE_OAUTH_ACCESS_TOKEN
            py_stub_dir = os.path.join(tmpdir, "stubs_py")
            os.makedirs(py_stub_dir, exist_ok=True)
            gcloud_stub = self._create_gcloud_stub(py_stub_dir, token="dummy-token")
            py_stub = os.path.join(py_stub_dir, "python3")
            with open(py_stub, "w", encoding="utf-8") as f:
                f.write(
                    f"#!{sys.executable}\n"
                    "import json, os, sys\n"
                    "with open(os.environ['STUB_PY_ENV_DUMP'], 'w', encoding='utf-8') as df:\n"
                    "    json.dump(dict(os.environ), df)\n"
                    "sys.exit(0)\n"
                )
            os.chmod(py_stub, 0o755)

            env_py = self._clean_env_with_stubs(py_stub_dir)
            which_proc = subprocess.run(
                ["bash", "-c", "command -v gcloud && command -v python3"],
                cwd=workdir,
                env=env_py,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(
                [line.strip() for line in which_proc.stdout.splitlines() if line.strip()],
                [gcloud_stub, py_stub],
            )

            for target in ("status", "licenses-dryrun"):
                py_env_dump = os.path.join(tmpdir, f"py_env_{target}.json")
                target_env = dict(env_py)
                target_env["STUB_PY_ENV_DUMP"] = py_env_dump
                proc = subprocess.run(
                    ["make", target],
                    cwd=workdir,
                    env=target_env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"make {target} failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
                )
                with open(py_env_dump, "r", encoding="utf-8") as f:
                    py_env = json.load(f)
                self.assertNotIn(
                    "GOOGLE_OAUTH_ACCESS_TOKEN",
                    py_env,
                    f"make {target} must NOT export GOOGLE_OAUTH_ACCESS_TOKEN to child python3 process",
                )

    def test_plan_directory_0700_and_plan_files_0600_under_umask_000(self):
        """plan-foundation, plan-governance, and plan-connectors under umask 000 must create .plans as 0700 and *.tfplan as 0600."""
        with tempfile.TemporaryDirectory() as tmpdir:
            workdir = self._prepare_make_workdir(tmpdir)
            stub_dir = os.path.join(tmpdir, "stubs")
            os.makedirs(stub_dir, exist_ok=True)
            self._create_gcloud_stub(stub_dir, token="dummy-token")
            self._create_terraform_stub(stub_dir)

            env = self._clean_env_with_stubs(stub_dir)
            targets = [
                ("plan-foundation", "foundation.tfplan"),
                ("plan-governance", "governance.tfplan"),
                ("plan-connectors", "connectors.tfplan"),
            ]
            for target, plan_name in targets:
                proc = subprocess.run(
                    ["bash", "-c", f"umask 000 && make {target}"],
                    cwd=workdir,
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"make {target} failed under umask 000:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
                )
                plans_dir = os.path.join(workdir, ".plans")
                plan_file = os.path.join(plans_dir, plan_name)
                self.assertTrue(os.path.isdir(plans_dir), f".plans dir missing after {target}")
                self.assertTrue(os.path.isfile(plan_file), f"{plan_file} missing after {target}")

                dir_mode = os.stat(plans_dir).st_mode & 0o777
                file_mode = os.stat(plan_file).st_mode & 0o777
                self.assertEqual(dir_mode, 0o700, f".plans mode after {target} was {oct(dir_mode)}, expected 0o700")
                self.assertEqual(file_mode, 0o600, f"{plan_name} mode after {target} was {oct(file_mode)}, expected 0o600")

    def test_terraform_connector_params_sensitivity_contract(self):
        """main.tf must wrap params and action_params on google_discovery_engine_data_connector.connectors in sensitive(...) and never unwrap secrets with nonsensitive()."""
        main_tf_path = os.path.join(REPO_ROOT, "main.tf")
        with open(main_tf_path, "r", encoding="utf-8") as f:
            main_tf = f.read()

        resource_match = re.search(
            r'resource\s+"google_discovery_engine_data_connector"\s+"connectors"\s*\{(.*?)^\}',
            main_tf,
            re.DOTALL | re.MULTILINE,
        )
        self.assertIsNotNone(
            resource_match,
            'Could not locate resource "google_discovery_engine_data_connector" "connectors" in main.tf',
        )
        block = resource_match.group(1)

        self.assertRegex(
            block,
            r"(?m)^\s*params\s*=\s*sensitive\(",
            "google_discovery_engine_data_connector.connectors must wrap params in sensitive(...)",
        )
        self.assertRegex(
            block,
            r"(?m)^\s*action_params\s*=\s*sensitive\(",
            "google_discovery_engine_data_connector.connectors must wrap action_params in sensitive(...)",
        )

        secret_fields = (
            "client_secret",
            "api_token",
            "oauth_access_token",
            "refresh_token",
            "bot_token",
            "user_token",
            "service_key",
            "private_app_access_token",
            "bearer_token",
            "password",
        )
        for field in secret_fields:
            bad = re.search(rf"nonsensitive\([^\n]*\b{field}\b", main_tf)
            self.assertIsNone(
                bad,
                f"main.tf must not unwrap secret field '{field}' with nonsensitive(): {bad.group(0) if bad else ''}",
            )


class TestRelease3HonestVerification(unittest.TestCase):
    """Release 3 (v1.6.0) honest verification: wait polling, token refresh, HTTP timeouts, seat shortfall, connector collection paths, publish/sync failure propagation, and HubSpot auth_key parity."""

    def _create_gcloud_stub(self, stub_dir, counter_file=None, token="dummy-token"):
        gcloud_stub = os.path.join(stub_dir, "gcloud")
        if counter_file:
            script = (
                f"#!{sys.executable}\n"
                "import os, sys\n"
                f"counter_path = {counter_file!r}\n"
                "n = 0\n"
                "if os.path.exists(counter_path):\n"
                "    try:\n"
                "        with open(counter_path, 'r', encoding='utf-8') as f:\n"
                "            n = int(f.read().strip() or '0')\n"
                "    except Exception:\n"
                "        n = 0\n"
                "n += 1\n"
                "with open(counter_path, 'w', encoding='utf-8') as f:\n"
                "    f.write(str(n))\n"
                "print(f'tok-{n}')\n"
                "sys.exit(0)\n"
            )
        else:
            script = (
                "#!/usr/bin/env bash\n"
                f'printf "%s\\n" "{token}"\n'
                "exit 0\n"
            )
        with open(gcloud_stub, "w", encoding="utf-8") as f:
            f.write(script)
        os.chmod(gcloud_stub, 0o755)
        return gcloud_stub

    def _clean_env(self, stub_dir, extra=None):
        env = os.environ.copy()
        env.pop("GOOGLE_OAUTH_ACCESS_TOKEN", None)
        for k in list(env.keys()):
            if k.startswith("TF_VAR_") or k.startswith("PRISM_"):
                env.pop(k, None)
        env["PATH"] = f"{stub_dir}:{env.get('PATH', '/usr/bin:/bin')}"
        if extra:
            env.update(extra)
        return env

    def _start_server(self, handler_cls):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        thread.start()
        return server, f"http://127.0.0.1:{server.server_port}"

    def _make_verify_handler(self, state_dict):
        """Build a local Discovery Engine HTTP fake for verify.py tests."""

        class _VerifyHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def _send_json(self, code, payload):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                auth = self.headers.get("Authorization", "")
                if path.endswith("/userStores/default_user_store"):
                    self._send_json(
                        200,
                        {
                            "enableLicenseAutoRegister": True,
                            "enableExpiredLicenseAutoUpdate": True,
                            "defaultLicenseConfig": "projects/123456789012/locations/global/licenseConfigs/lic-1",
                        },
                    )
                elif path.endswith("/licenseConfigs"):
                    seats = str(state_dict.get("seats", 10))
                    self._send_json(
                        200,
                        {
                            "licenseConfigs": [
                                {
                                    "name": "projects/123456789012/locations/global/licenseConfigs/lic-1",
                                    "state": "STATE_ACTIVE",
                                    "licenseCount": seats,
                                }
                            ]
                        },
                    )
                elif path.endswith("/collections"):
                    self._send_json(
                        200,
                        {
                            "collections": [
                                {
                                    "name": "projects/test-proj/locations/global/collections/drive-collection"
                                }
                            ]
                        },
                    )
                elif path.endswith("/dataConnector"):
                    state_dict["connector_polls"] += 1
                    state_dict["auth_headers"].append(auth)
                    active_on = state_dict.get("active_on_poll")
                    conn_state = (
                        "ACTIVE"
                        if (active_on is not None and state_dict["connector_polls"] >= active_on)
                        else "INITIALIZING"
                    )
                    self._send_json(
                        200,
                        {
                            "name": "projects/test-proj/locations/global/collections/drive-collection/dataConnector",
                            "dataSource": "google_drive",
                            "state": conn_state,
                            "connectorModes": ["FEDERATED"],
                        },
                    )
                elif path.endswith("/engines"):
                    self._send_json(
                        200,
                        {
                            "engines": [
                                {
                                    "name": "projects/123456789012/locations/global/collections/default_collection/engines/test-engine",
                                    "displayName": "Test Engine",
                                    "appType": "APP_TYPE_INTRANET",
                                    "searchEngineConfig": {
                                        "searchTier": "SEARCH_TIER_ENTERPRISE",
                                        "requiredSubscriptionTier": "SUBSCRIPTION_TIER_SEARCH_AND_ASSISTANT",
                                    },
                                    "dataStoreIds": ["drive-collection_google_drive"],
                                }
                            ]
                        },
                    )
                elif path.endswith("/assistants/default_assistant"):
                    self._send_json(
                        200,
                        {"webGroundingType": "WEB_GROUNDING_TYPE_GOOGLE_SEARCH"},
                    )
                elif path.endswith("/widgetConfigs/default_search_widget_config"):
                    self._send_json(
                        200,
                        {"assistantSettings": {"googleSearchGroundingEnabled": True}},
                    )
                else:
                    self._send_json(404, {"error": f"Unexpected GET {path}"})

        return _VerifyHandler

    def _make_marketing_handler(self, state_dict):
        """Build a local Discovery Engine HTTP fake for deploy_marketing_assets.py tests."""

        class _MarketingHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def _read_body(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                return self.rfile.read(length) if length > 0 else b""

            def _send_json(self, code, payload):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                if path.endswith("/engines"):
                    self._send_json(
                        200,
                        {
                            "engines": [
                                {
                                    "name": "projects/123456789012/locations/global/collections/default_collection/engines/test-engine",
                                    "displayName": "Test Engine",
                                    "dataStoreIds": [
                                        "drive-collection_google_drive",
                                        "confluence-federated-collection_page",
                                    ],
                                }
                            ]
                        },
                    )
                elif path.endswith("/collections"):
                    self._send_json(
                        200,
                        {
                            "collections": [
                                {"name": "projects/123456789012/locations/global/collections/default_collection"},
                                {"name": "projects/123456789012/locations/global/collections/drive-collection"},
                                {"name": "projects/123456789012/locations/global/collections/confluence-federated-collection"},
                            ]
                        },
                    )
                elif path.endswith("/collections/drive-collection/dataConnector"):
                    self._send_json(
                        200,
                        {
                            "name": "projects/123456789012/locations/global/collections/drive-collection/dataConnector",
                            "dataSource": "google_drive",
                            "state": "ACTIVE",
                            "entities": [
                                {
                                    "entityName": "google_drive",
                                    "dataStore": "projects/123456789012/locations/global/collections/drive-collection/dataStores/drive-collection_google_drive",
                                }
                            ],
                        },
                    )
                elif path.endswith("/collections/confluence-federated-collection/dataConnector"):
                    self._send_json(
                        200,
                        {
                            "name": "projects/123456789012/locations/global/collections/confluence-federated-collection/dataConnector",
                            "dataSource": "confluence",
                            "state": "ACTIVE",
                            "entities": [
                                {
                                    "entityName": "page",
                                    "dataStore": "projects/123456789012/locations/global/collections/confluence-federated-collection/dataStores/confluence-federated-collection_page",
                                }
                            ],
                        },
                    )
                elif path.endswith("/widgetConfigs/default_search_widget_config"):
                    self._send_json(200, {"modelConfigs": {"gemini-2.5-flash": "MODEL_ENABLED"}})
                elif path.endswith("/assistants/default_assistant/agents"):
                    self._send_json(200, {"agents": []})
                elif "/assistants/default_assistant/agents/" in path:
                    agent_id = path.rsplit("/", 1)[-1]
                    agent_name = (
                        f"projects/123456789012/locations/global/collections/default_collection"
                        f"/engines/test-engine/assistants/default_assistant/agents/{agent_id}"
                    )
                    self._send_json(
                        200,
                        {
                            "name": agent_name,
                            "displayName": state_dict["agents"].get(agent_id, agent_id),
                            "state": "ENABLED",
                            "sharingConfig": {"scope": "ALL_USERS"},
                            "activeRevision": "rev-1",
                        },
                    )
                else:
                    self._send_json(404, {"error": f"Unexpected GET {path}"})

            def do_POST(self):
                path = self.path.split("?", 1)[0]
                raw = self._read_body()
                if path.endswith(":upload"):
                    self._send_json(200, {"uploadedBytes": len(raw)})
                elif path.endswith(":publish"):
                    state_dict["publish_calls"] += 1
                    if state_dict.get("fail_publish"):
                        self._send_json(500, {"error": {"code": 500, "message": "Simulated publish failure"}})
                    else:
                        self._send_json(200, {"activeRevision": "rev-1"})
                elif path.endswith(":requestAgentReview") or path.endswith(":enableAgent"):
                    self._send_json(
                        200,
                        {"state": "ENABLED", "sharingConfig": {"scope": "ALL_USERS"}},
                    )
                elif path.endswith("/assistants/default_assistant/agents"):
                    body = json.loads(raw.decode("utf-8")) if raw else {}
                    state_dict["next_agent_id"] += 1
                    aid = f"agent-{state_dict['next_agent_id']}"
                    state_dict["agents"][aid] = body.get("displayName", aid)
                    if "workflowAgentDefinition" in body:
                        state_dict["workflow_payloads"].append(body)
                    agent_name = (
                        f"projects/123456789012/locations/global/collections/default_collection"
                        f"/engines/test-engine/assistants/default_assistant/agents/{aid}"
                    )
                    self._send_json(
                        200,
                        {
                            "name": agent_name,
                            "displayName": body.get("displayName", aid),
                            "state": "PRIVATE",
                            "sharingConfig": {"scope": "ALL_USERS"},
                        },
                    )
                else:
                    self._send_json(404, {"error": f"Unexpected POST {path}"})

            def do_PATCH(self):
                path = self.path.split("?", 1)[0]
                raw = self._read_body()
                body = json.loads(raw.decode("utf-8")) if raw else {}
                self._send_json(
                    200,
                    {
                        "name": body.get("name", path),
                        "displayName": body.get("displayName", ""),
                        "state": "ENABLED",
                        "sharingConfig": body.get("sharingConfig", {"scope": "ALL_USERS"}),
                    },
                )

        return _MarketingHandler

    def _write_hubspot_sync_fixtures(self, workdir):
        tfvars_path = os.path.join(workdir, "terraform.tfvars")
        with open(tfvars_path, "w", encoding="utf-8") as f:
            f.write(
                'enable_hubspot_connector = true\n'
                'hubspot_config = {\n'
                '  enable_actions = true\n'
                '}\n'
            )
        state_path = os.path.join(workdir, "terraform.tfstate")
        state_data = {
            "version": 4,
            "resources": [
                {
                    "type": "google_discovery_engine_data_connector",
                    "name": "connectors",
                    "instances": [
                        {
                            "index_key": "prod-hubspot",
                            "attributes": {
                                "data_source": "hubspot",
                                "connector_modes": ["FEDERATED", "ACTIONS"],
                                "project": "test-proj",
                                "location": "global",
                                "collection_id": "hubspot-federated-collection",
                            },
                        }
                    ],
                }
            ],
        }
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(state_data, f)
        return tfvars_path, state_path

    def test_verify_wait_polls_initializing_and_refreshes_token(self):
        """verify.py --wait must poll on raw INITIALIZING state, refresh gcloud token per poll, exit 0 when ACTIVE, and exit 1 on timeout."""
        with tempfile.TemporaryDirectory() as tmpdir:
            stub_dir = os.path.join(tmpdir, "stubs")
            os.makedirs(stub_dir, exist_ok=True)
            counter_file = os.path.join(tmpdir, "gcloud_counter")
            self._create_gcloud_stub(stub_dir, counter_file=counter_file)

            # Run 1: INITIALIZING on polls 1 & 2, ACTIVE on poll 3 -> exit 0, >=3 polls, refreshed token
            state_ok = {"connector_polls": 0, "auth_headers": [], "active_on_poll": 3, "seats": 10}
            server_ok, base_url_ok = self._start_server(self._make_verify_handler(state_ok))
            try:
                env_ok = self._clean_env(
                    stub_dir,
                    {
                        "PRISM_DISCOVERYENGINE_BASE_URL": base_url_ok,
                        "PRISM_POLL_INTERVAL_SECONDS": "0.05",
                        "PRISM_HTTP_TIMEOUT_SECONDS": "2",
                    },
                )
                proc_ok = subprocess.run(
                    [
                        sys.executable,
                        os.path.join(REPO_ROOT, "scripts", "verify.py"),
                        "--project",
                        "test-proj",
                        "--location",
                        "global",
                        "--governance-mode",
                        "none",
                        "--wait",
                        "10s",
                    ],
                    cwd=tmpdir,
                    env=env_ok,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
            finally:
                server_ok.shutdown()
                server_ok.server_close()

            self.assertEqual(
                proc_ok.returncode,
                0,
                f"Expected verify.py --wait 10s to exit 0 once ACTIVE:\nSTDOUT:\n{proc_ok.stdout}\nSTDERR:\n{proc_ok.stderr}",
            )
            self.assertGreaterEqual(
                state_ok["connector_polls"],
                3,
                f"Expected >= 3 polls before ACTIVE, saw {state_ok['connector_polls']}",
            )
            token_nums = []
            for hdr in state_ok["auth_headers"]:
                m = re.match(r"^Bearer tok-(\d+)$", hdr)
                self.assertIsNotNone(m, f"Expected sequential stub token header, got: {hdr!r}")
                token_nums.append(int(m.group(1)))
            self.assertGreater(
                token_nums[-1],
                token_nums[0],
                f"Expected later polls to use refreshed tokens, got sequence: {token_nums}",
            )

            # Run 2: Always INITIALIZING with short --wait -> must exit 1 after polling
            state_timeout = {"connector_polls": 0, "auth_headers": [], "active_on_poll": None, "seats": 10}
            server_to, base_url_to = self._start_server(self._make_verify_handler(state_timeout))
            try:
                env_to = self._clean_env(
                    stub_dir,
                    {
                        "PRISM_DISCOVERYENGINE_BASE_URL": base_url_to,
                        "PRISM_POLL_INTERVAL_SECONDS": "0.1",
                        "PRISM_HTTP_TIMEOUT_SECONDS": "2",
                    },
                )
                proc_to = subprocess.run(
                    [
                        sys.executable,
                        os.path.join(REPO_ROOT, "scripts", "verify.py"),
                        "--project",
                        "test-proj",
                        "--location",
                        "global",
                        "--governance-mode",
                        "none",
                        "--wait",
                        "1s",
                    ],
                    cwd=tmpdir,
                    env=env_to,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
            finally:
                server_to.shutdown()
                server_to.server_close()

            self.assertEqual(
                proc_to.returncode,
                1,
                f"Expected verify.py to exit 1 when connector stays INITIALIZING:\nSTDOUT:\n{proc_to.stdout}\nSTDERR:\n{proc_to.stderr}",
            )
            self.assertGreaterEqual(
                state_timeout["connector_polls"],
                2,
                f"Expected multiple polls before timeout, saw {state_timeout['connector_polls']}",
            )

    def test_verify_http_timeout_prevents_hang(self):
        """verify.py must enforce PRISM_HTTP_TIMEOUT_SECONDS and exit non-zero quickly when server stalls."""
        stop_event = threading.Event()
        hits = {"count": 0}

        class _HangingHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                hits["count"] += 1
                stop_event.wait(timeout=15)

        with tempfile.TemporaryDirectory() as tmpdir:
            stub_dir = os.path.join(tmpdir, "stubs")
            os.makedirs(stub_dir, exist_ok=True)
            self._create_gcloud_stub(stub_dir, token="tok-timeout")

            server, base_url = self._start_server(_HangingHandler)
            try:
                env = self._clean_env(
                    stub_dir,
                    {
                        "PRISM_DISCOVERYENGINE_BASE_URL": base_url,
                        "PRISM_HTTP_TIMEOUT_SECONDS": "0.5",
                    },
                )
                t0 = time.monotonic()
                proc = subprocess.run(
                    [
                        sys.executable,
                        os.path.join(REPO_ROOT, "scripts", "verify.py"),
                        "--project",
                        "test-proj",
                        "--location",
                        "global",
                        "--governance-mode",
                        "none",
                    ],
                    cwd=tmpdir,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                elapsed = time.monotonic() - t0
            finally:
                stop_event.set()
                server.shutdown()
                server.server_close()

            self.assertGreaterEqual(hits["count"], 1, "Expected verify.py to hit the local hanging fake")
            self.assertLess(elapsed, 5.0, f"verify.py took {elapsed:.2f}s; expected < 5s with 0.5s HTTP timeout")
            self.assertNotEqual(proc.returncode, 0, "Expected non-zero exit when HTTP requests time out")

    def test_verify_seat_shortfall_fails(self):
        """verify.py must exit 1 when active license seats are fewer than seat_count in license_allocations.json."""
        with tempfile.TemporaryDirectory() as tmpdir:
            stub_dir = os.path.join(tmpdir, "stubs")
            os.makedirs(stub_dir, exist_ok=True)
            self._create_gcloud_stub(stub_dir, token="tok-seats")

            cfg_path = os.path.join(tmpdir, "license_allocations.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "location": "global",
                        "allocations": [
                            {"project_id": "test-proj", "seat_count": 10}
                        ],
                    },
                    f,
                )

            state = {"connector_polls": 0, "auth_headers": [], "active_on_poll": 1, "seats": 5}
            server, base_url = self._start_server(self._make_verify_handler(state))
            try:
                env = self._clean_env(
                    stub_dir,
                    {
                        "PRISM_DISCOVERYENGINE_BASE_URL": base_url,
                        "PRISM_HTTP_TIMEOUT_SECONDS": "2",
                    },
                )
                proc = subprocess.run(
                    [
                        sys.executable,
                        os.path.join(REPO_ROOT, "scripts", "verify.py"),
                        "--config-file",
                        cfg_path,
                        "--governance-mode",
                        "none",
                    ],
                    cwd=tmpdir,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
            finally:
                server.shutdown()
                server.server_close()

            self.assertEqual(
                proc.returncode,
                1,
                f"Expected verify.py to exit 1 on seat shortfall (5 < 10):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )

    def test_deploy_marketing_resolves_real_connector_collection_paths(self):
        """deploy_marketing_assets.py must resolve real connector collection paths for dataStoreSpecs, never default_collection."""
        expected_paths = {
            "projects/123456789012/locations/global/collections/drive-collection/dataStores/drive-collection_google_drive",
            "projects/123456789012/locations/global/collections/confluence-federated-collection/dataStores/confluence-federated-collection_page",
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            stub_dir = os.path.join(tmpdir, "stubs")
            os.makedirs(stub_dir, exist_ok=True)
            self._create_gcloud_stub(stub_dir, token="tok-mkt")

            state = {
                "next_agent_id": 0,
                "agents": {},
                "workflow_payloads": [],
                "publish_calls": 0,
                "fail_publish": False,
            }
            server, base_url = self._start_server(self._make_marketing_handler(state))
            try:
                env = self._clean_env(
                    stub_dir,
                    {
                        "PRISM_DISCOVERYENGINE_BASE_URL": base_url,
                        "PRISM_UPLOAD_BASE_URL": f"{base_url}/upload/v1alpha",
                        "PRISM_HTTP_TIMEOUT_SECONDS": "5",
                    },
                )
                proc = subprocess.run(
                    [
                        sys.executable,
                        os.path.join(REPO_ROOT, "scripts", "deploy_marketing_assets.py"),
                        "--project",
                        "test-proj",
                        "--json",
                    ],
                    cwd=REPO_ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
            finally:
                server.shutdown()
                server.server_close()

            self.assertEqual(
                proc.returncode,
                0,
                f"deploy_marketing_assets.py failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )
            self.assertGreaterEqual(
                len(state["workflow_payloads"]),
                1,
                "Expected fake Discovery Engine to receive workflow agent POST payloads",
            )
            for payload in state["workflow_payloads"]:
                specs = payload.get("dataStoreSpecs", {}).get("specs", [])
                actual_paths = {s.get("dataStore") for s in specs}
                self.assertEqual(
                    actual_paths,
                    expected_paths,
                    f"dataStoreSpecs must use real connector collections, got: {actual_paths}",
                )
                for p in actual_paths:
                    self.assertNotIn("/collections/default_collection/", p)

    def test_deploy_marketing_propagates_publish_failure(self):
        """deploy_marketing_assets.py must exit non-zero when :publish returns HTTP 500."""
        with tempfile.TemporaryDirectory() as tmpdir:
            stub_dir = os.path.join(tmpdir, "stubs")
            os.makedirs(stub_dir, exist_ok=True)
            self._create_gcloud_stub(stub_dir, token="tok-mkt-fail")

            state = {
                "next_agent_id": 0,
                "agents": {},
                "workflow_payloads": [],
                "publish_calls": 0,
                "fail_publish": True,
            }
            server, base_url = self._start_server(self._make_marketing_handler(state))
            try:
                env = self._clean_env(
                    stub_dir,
                    {
                        "PRISM_DISCOVERYENGINE_BASE_URL": base_url,
                        "PRISM_UPLOAD_BASE_URL": f"{base_url}/upload/v1alpha",
                        "PRISM_HTTP_TIMEOUT_SECONDS": "5",
                    },
                )
                proc = subprocess.run(
                    [
                        sys.executable,
                        os.path.join(REPO_ROOT, "scripts", "deploy_marketing_assets.py"),
                        "--project",
                        "test-proj",
                        "--json",
                    ],
                    cwd=REPO_ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
            finally:
                server.shutdown()
                server.server_close()

            self.assertGreaterEqual(state["publish_calls"], 1, "Expected :publish endpoint to be called")
            self.assertNotEqual(
                proc.returncode,
                0,
                f"Expected non-zero exit when :publish returns HTTP 500:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )

    def test_sync_workspace_actions_propagates_patch_failure(self):
        """configure.py --sync-workspace-actions must exit 1 when the Discovery Engine PATCH returns HTTP 500."""
        recorded = {"patches": []}

        class _PatchFailHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_PATCH(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length) if length > 0 else b""
                recorded["patches"].append({"path": self.path, "body": raw.decode("utf-8", errors="replace")})
                err = json.dumps({"error": {"code": 500, "message": "Simulated PATCH failure"}}).encode("utf-8")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err)))
                self.end_headers()
                self.wfile.write(err)

        with tempfile.TemporaryDirectory() as tmpdir:
            workdir = os.path.join(tmpdir, "work")
            stub_dir = os.path.join(tmpdir, "stubs")
            os.makedirs(workdir, exist_ok=True)
            os.makedirs(stub_dir, exist_ok=True)
            self._create_gcloud_stub(stub_dir, token="tok-sync-fail")
            self._write_hubspot_sync_fixtures(workdir)

            server, base_url = self._start_server(_PatchFailHandler)
            try:
                env = self._clean_env(
                    stub_dir,
                    {
                        "PRISM_DISCOVERYENGINE_BASE_URL": base_url,
                        "PRISM_HTTP_TIMEOUT_SECONDS": "5",
                        "TF_VAR_hubspot_auth": json.dumps(
                            {"client_id": "hs-client-fail", "client_secret": "hs-secret-fail"}
                        ),
                    },
                )
                proc = subprocess.run(
                    [
                        sys.executable,
                        os.path.join(REPO_ROOT, "scripts", "configure.py"),
                        "--sync-workspace-actions",
                        "--workdir",
                        workdir,
                    ],
                    cwd=workdir,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
            finally:
                server.shutdown()
                server.server_close()

            self.assertGreaterEqual(len(recorded["patches"]), 1, "Expected PATCH request to hit local fake")
            self.assertEqual(
                proc.returncode,
                1,
                f"Expected exit 1 on PATCH HTTP 500:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )

    def test_hubspot_action_params_auth_key_parity(self):
        """HubSpot actionConfig.actionParams must match main.tf BYO OAuth pairs (including auth_key=ByoOAuth) plus schema when client_id is set, and omit all 4 when absent."""
        # Independent oracle copied from main.tf hubspot_connector_action_params
        oracle_pairs = {
            "auth_type": "OAUTH",
            "auth_key": "ByoOAuth",
            "client_id": "hs-byo-client-id",
            "client_secret": "hs-byo-client-secret",
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            # Part 1: Direct call to resolve_hubspot_auth() (requires no HTTP seam)
            empty_dir = os.path.join(tmpdir, "empty")
            os.makedirs(empty_dir, exist_ok=True)
            with patch.dict(
                os.environ,
                {
                    "TF_VAR_hubspot_auth": json.dumps(
                        {
                            "client_id": oracle_pairs["client_id"],
                            "client_secret": oracle_pairs["client_secret"],
                        }
                    )
                },
                clear=False,
            ):
                direct_params = configure_module.resolve_hubspot_auth(tfvars={}, workdir=empty_dir)

            for k, v in oracle_pairs.items():
                self.assertEqual(
                    direct_params.get(k),
                    v,
                    f"resolve_hubspot_auth() missing or mismatched '{k}': got {direct_params}",
                )
            self.assertEqual(
                set(direct_params.keys()) - set(oracle_pairs.keys()),
                {"schema"},
                f"Expected only 'schema' alongside Terraform BYO OAuth pairs, got: {direct_params}",
            )

            # Part 2: Full configure.py --sync-workspace-actions against fake PATCH server
            recorded = {"bodies": []}

            class _PatchCaptureHandler(http.server.BaseHTTPRequestHandler):
                def log_message(self, format, *args):
                    return

                def do_PATCH(self):
                    length = int(self.headers.get("Content-Length", "0") or "0")
                    raw = self.rfile.read(length) if length > 0 else b""
                    recorded["bodies"].append(json.loads(raw.decode("utf-8")) if raw else {})
                    resp = json.dumps({"status": "ok"}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(resp)))
                    self.end_headers()
                    self.wfile.write(resp)

            workdir = os.path.join(tmpdir, "work")
            stub_dir = os.path.join(tmpdir, "stubs")
            os.makedirs(workdir, exist_ok=True)
            os.makedirs(stub_dir, exist_ok=True)
            self._create_gcloud_stub(stub_dir, token="tok-hs-sync")
            self._write_hubspot_sync_fixtures(workdir)

            server, base_url = self._start_server(_PatchCaptureHandler)
            try:
                # Case 1: client_id + client_secret set
                env_case1 = self._clean_env(
                    stub_dir,
                    {
                        "PRISM_DISCOVERYENGINE_BASE_URL": base_url,
                        "PRISM_HTTP_TIMEOUT_SECONDS": "5",
                        "TF_VAR_hubspot_auth": json.dumps(
                            {
                                "client_id": oracle_pairs["client_id"],
                                "client_secret": oracle_pairs["client_secret"],
                            }
                        ),
                    },
                )
                proc1 = subprocess.run(
                    [
                        sys.executable,
                        os.path.join(REPO_ROOT, "scripts", "configure.py"),
                        "--sync-workspace-actions",
                        "--workdir",
                        workdir,
                    ],
                    cwd=workdir,
                    env=env_case1,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )

                # Case 2: no client_id (oauth_access_token only)
                env_case2 = self._clean_env(
                    stub_dir,
                    {
                        "PRISM_DISCOVERYENGINE_BASE_URL": base_url,
                        "PRISM_HTTP_TIMEOUT_SECONDS": "5",
                        "TF_VAR_hubspot_auth": json.dumps(
                            {"oauth_access_token": "hs-private-app-token-only"}
                        ),
                    },
                )
                proc2 = subprocess.run(
                    [
                        sys.executable,
                        os.path.join(REPO_ROOT, "scripts", "configure.py"),
                        "--sync-workspace-actions",
                        "--workdir",
                        workdir,
                    ],
                    cwd=workdir,
                    env=env_case2,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
            finally:
                server.shutdown()
                server.server_close()

            self.assertEqual(
                proc1.returncode,
                0,
                f"Case 1 sync failed:\nSTDOUT:\n{proc1.stdout}\nSTDERR:\n{proc1.stderr}",
            )
            self.assertEqual(
                proc2.returncode,
                0,
                f"Case 2 sync failed:\nSTDOUT:\n{proc2.stdout}\nSTDERR:\n{proc2.stderr}",
            )
            self.assertEqual(len(recorded["bodies"]), 2, f"Expected 2 PATCH requests, got {len(recorded['bodies'])}")

            params_case1 = recorded["bodies"][0].get("actionConfig", {}).get("actionParams", {})
            for k, v in oracle_pairs.items():
                self.assertEqual(
                    params_case1.get(k),
                    v,
                    f"Case 1 PATCH actionParams missing or mismatched '{k}': {params_case1}",
                )
            self.assertEqual(
                set(params_case1.keys()) - set(oracle_pairs.keys()),
                {"schema"},
                f"Case 1 PATCH actionParams extra keys must be only 'schema': {params_case1}",
            )

            params_case2 = recorded["bodies"][1].get("actionConfig", {}).get("actionParams", {})
            for forbidden in ("auth_type", "auth_key", "client_id", "client_secret"):
                self.assertNotIn(
                    forbidden,
                    params_case2,
                    f"Case 2 (no client_id) PATCH actionParams must not send '{forbidden}': {params_case2}",
                )


class TestRelease4Stage34LoopClosure(unittest.TestCase):
    """Release 4 (v1.7.0) Stage 3 & 4 loop closure: Workspace connector check, assistant adoption, user store bind + tfvars writeback, People Directory admin email preflight & outputs, dynamic DWD scopes."""

    def _clean_env(self, stub_dir=None, extra=None):
        env = os.environ.copy()
        env.pop("GOOGLE_OAUTH_ACCESS_TOKEN", None)
        for k in list(env.keys()):
            if k.startswith("TF_VAR_") or k.startswith("PRISM_"):
                env.pop(k, None)
        if stub_dir:
            env["PATH"] = f"{stub_dir}:{env.get('PATH', '/usr/bin:/bin')}"
        if extra:
            env.update(extra)
        return env

    def _create_gcloud_stub(self, stub_dir, token="dummy-r4-token"):
        gcloud_stub = os.path.join(stub_dir, "gcloud")
        script = (
            "#!/usr/bin/env bash\n"
            f'printf "%s\\n" "{token}"\n'
            "exit 0\n"
        )
        with open(gcloud_stub, "w", encoding="utf-8") as f:
            f.write(script)
        os.chmod(gcloud_stub, 0o755)
        return gcloud_stub

    def _create_terraform_stub(self, stub_dir, log_file, plan_json=None):
        tf_stub = os.path.join(stub_dir, "terraform")
        default_plan = plan_json or {
            "resource_changes": [
                {
                    "address": 'google_discovery_engine_assistant.default["non-prod"]',
                    "type": "google_discovery_engine_assistant",
                    "change": {"actions": ["update"]},
                }
            ]
        }
        script = (
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            f"log_path = {log_file!r}\n"
            f"plan_payload = {default_plan!r}\n"
            "argv = sys.argv[1:]\n"
            "with open(log_path, 'a', encoding='utf-8') as f:\n"
            "    f.write(json.dumps(argv) + '\\n')\n"
            "if argv and argv[0] == 'plan':\n"
            "    for arg in argv[1:]:\n"
            "        if arg.startswith('-out='):\n"
            "            out_path = arg.split('=', 1)[1]\n"
            "            os.makedirs(os.path.dirname(out_path) or '.', exist_ok=True)\n"
            "            with open(out_path, 'w', encoding='utf-8') as pf:\n"
            "                pf.write('stub-plan')\n"
            "    sys.exit(0)\n"
            "if len(argv) >= 2 and argv[0] == 'show' and '-json' in argv:\n"
            "    print(json.dumps(plan_payload))\n"
            "    sys.exit(0)\n"
            "sys.exit(0)\n"
        )
        with open(tf_stub, "w", encoding="utf-8") as f:
            f.write(script)
        os.chmod(tf_stub, 0o755)
        return tf_stub

    def _start_server(self, handler_cls):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        thread.start()
        return server, f"http://127.0.0.1:{server.server_port}"

    def _read_tf_log(self, log_file):
        if not os.path.exists(log_file):
            return []
        with open(log_file, "r", encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def test_stage3_checks_workspace_connectors_in_state(self):
        """Stage 3 must stay at phase 3 when any Workspace connector key is missing from state, and advance to phase 4/5 once all 4 keys per env are present."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tfvars_path = os.path.join(tmpdir, "terraform.tfvars")
            state_path = os.path.join(tmpdir, "terraform.tfstate")

            with open(tfvars_path, "w", encoding="utf-8") as f:
                f.write(
                    'customer_id = "acmecorp"\n'
                    'customer_name = "Acme Corp"\n'
                    'company_domain = "acme.com"\n'
                    'workspace_customer_id = "C09999999"\n'
                    'billing_account = "012345-6789AB-CDEF01"\n'
                    'environments = ["non-prod", "prod"]\n'
                    'planned_connectors = ["workspace", "jira"]\n'
                    'enable_connectors = true\n'
                    'enable_jira_connector = true\n'
                    'jira_config = {\n'
                    '  instance_uri = "https://acme.atlassian.net"\n'
                    '  data_source = "jira"\n'
                    '}\n'
                    'license_config_id = ""\n'
                    'subscription_id = ""\n'
                )

            def _write_state(connector_keys):
                state_data = {
                    "version": 4,
                    "terraform_version": "1.14.8",
                    "resources": [
                        {
                            "type": "google_discovery_engine_data_connector",
                            "name": "connectors",
                            "instances": [
                                {"index_key": ck, "attributes": {"data_source": ck.split("-")[-1]}}
                                for ck in connector_keys
                            ],
                        }
                    ],
                    "outputs": {
                        "project_ids": {"value": {"non-prod": "acmecorp-non-prod", "prod": "acmecorp-prod"}},
                        "search_engine_names": {
                            "value": {
                                "non-prod": "projects/acmecorp-non-prod/locations/global/collections/default_collection/engines/eng-np",
                                "prod": "projects/acmecorp-prod/locations/global/collections/default_collection/engines/eng-p",
                            }
                        },
                        "assistant_names": {
                            "value": {
                                "non-prod": "projects/acmecorp-non-prod/locations/global/collections/default_collection/engines/eng-np/assistants/default_assistant",
                                "prod": "projects/acmecorp-prod/locations/global/collections/default_collection/engines/eng-p/assistants/default_assistant",
                            }
                        },
                        "data_connector_names": {
                            "value": {ck: f"projects/p/locations/global/collections/{ck}/dataConnector" for ck in connector_keys}
                        },
                    },
                }
                with open(state_path, "w", encoding="utf-8") as sf:
                    json.dump(state_data, sf)

            # Missing non-prod-google_mail
            missing_mail_keys = [
                "non-prod-jira",
                "prod-jira",
                "non-prod-google_calendar",
                "non-prod-google_drive",
                "non-prod-google_chat",
                "prod-google_mail",
                "prod-google_calendar",
                "prod-google_drive",
                "prod-google_chat",
            ]
            _write_state(missing_mail_keys)

            proc_missing = subprocess.run(
                [
                    sys.executable,
                    os.path.join(REPO_ROOT, "scripts", "status.py"),
                    "--json",
                    "--skip-auth-check",
                    "--skip-tools-check",
                    "--workdir",
                    tmpdir,
                ],
                cwd=tmpdir,
                env=self._clean_env(),
                capture_output=True,
                text=True,
                timeout=15,
            )
            payload_missing = json.loads(proc_missing.stdout)
            self.assertEqual(
                payload_missing.get("phase"),
                3,
                f"Missing non-prod-google_mail must hold status at phase 3, got: {payload_missing}",
            )

            # Now add non-prod-google_mail so all 4 Workspace connectors exist for every env
            _write_state(missing_mail_keys + ["non-prod-google_mail"])
            proc_complete = subprocess.run(
                [
                    sys.executable,
                    os.path.join(REPO_ROOT, "scripts", "status.py"),
                    "--json",
                    "--skip-auth-check",
                    "--skip-tools-check",
                    "--workdir",
                    tmpdir,
                ],
                cwd=tmpdir,
                env=self._clean_env(),
                capture_output=True,
                text=True,
                timeout=15,
            )
            payload_complete = json.loads(proc_complete.stdout)
            self.assertIn(
                payload_complete.get("phase"),
                (4, 5),
                f"With all 4 Workspace connectors + Jira present in state, expected phase 4 or 5, got: {payload_complete}",
            )

    def test_adopt_assistant_decision_table(self):
        """adopt_assistant.py must import ONLY on (engine without assistant + HTTP 200), matching independent address/ID table for global and regional locations, and handle 404/403/500."""
        adopt_script = os.path.join(REPO_ROOT, "scripts", "adopt_assistant.py")
        self.assertTrue(os.path.exists(adopt_script), f"Expected adoption script at {adopt_script}")

        # Independent oracle table (NOT derived from adopt_assistant.py)
        oracle_cases = [
            {
                "label": "global",
                "env": "non-prod",
                "project": "acme-non-prod",
                "location": "global",
                "engine_id": "acme-non-prod-engine",
                "expected_addr": 'google_discovery_engine_assistant.default["non-prod"]',
                "expected_id": "projects/acme-non-prod/locations/global/collections/default_collection/engines/acme-non-prod-engine/assistants/default_assistant",
            },
            {
                "label": "regional_us",
                "env": "prod",
                "project": "acme-prod",
                "location": "us",
                "engine_id": "acme-prod-engine",
                "expected_addr": 'google_discovery_engine_assistant.default["prod"]',
                "expected_id": "projects/acme-prod/locations/us/collections/default_collection/engines/acme-prod-engine/assistants/default_assistant",
            },
        ]

        server_state = {"status": 200, "paths": []}

        class _AssistantGetHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                server_state["paths"].append(self.path)
                code = server_state["status"]
                body = json.dumps({"name": self.path} if code == 200 else {"error": {"code": code}}).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def _make_state(include_engine, include_assistant, case):
            resources = []
            if include_engine:
                resources.append(
                    {
                        "type": "google_discovery_engine_search_engine",
                        "name": "engines",
                        "instances": [
                            {
                                "index_key": case["env"],
                                "attributes": {
                                    "project": case["project"],
                                    "location": case["location"],
                                    "collection_id": "default_collection",
                                    "engine_id": case["engine_id"],
                                },
                            }
                        ],
                    }
                )
            if include_assistant:
                resources.append(
                    {
                        "type": "google_discovery_engine_assistant",
                        "name": "default",
                        "instances": [
                            {
                                "index_key": case["env"],
                                "attributes": {"assistant_id": "default_assistant"},
                            }
                        ],
                    }
                )
            return {"version": 4, "resources": resources, "outputs": {}}

        server, base_url = self._start_server(_AssistantGetHandler)
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                stub_dir = os.path.join(tmpdir, "stubs")
                os.makedirs(stub_dir, exist_ok=True)
                self._create_gcloud_stub(stub_dir)

                def _run_case(state_obj, http_status):
                    case_dir = tempfile.mkdtemp(dir=tmpdir)
                    tf_log = os.path.join(case_dir, "tf.log")
                    self._create_terraform_stub(stub_dir, tf_log)
                    with open(os.path.join(case_dir, "terraform.tfstate"), "w", encoding="utf-8") as sf:
                        json.dump(state_obj, sf)
                    server_state["status"] = http_status
                    server_state["paths"] = []
                    env = self._clean_env(
                        stub_dir,
                        {
                            "PRISM_DISCOVERYENGINE_BASE_URL": base_url,
                            "PRISM_HTTP_TIMEOUT_SECONDS": "5",
                        },
                    )
                    proc = subprocess.run(
                        [sys.executable, adopt_script, "--workdir", case_dir],
                        cwd=case_dir,
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=15,
                    )
                    calls = self._read_tf_log(tf_log)
                    imports = [c for c in calls if c and c[0] == "import"]
                    return proc, imports, list(server_state["paths"])

                # (a) No engine + 200 -> exit 0, no import
                proc, imports, _ = _run_case(_make_state(False, False, oracle_cases[0]), 200)
                self.assertEqual(proc.returncode, 0, f"No-engine case failed: {proc.stderr}")
                self.assertEqual(imports, [], f"No-engine case must not import: {imports}")

                # (c) Engine WITH assistant + 200 -> exit 0, no import
                proc, imports, paths = _run_case(_make_state(True, True, oracle_cases[0]), 200)
                self.assertEqual(proc.returncode, 0, f"Engine+assistant case failed: {proc.stderr}")
                self.assertEqual(imports, [], f"Engine+assistant case must not import: {imports}")
                self.assertEqual(paths, [], f"Engine+assistant case should skip HTTP GET: {paths}")

                # (b) Engine WITHOUT assistant across global and regional fixtures
                for case in oracle_cases:
                    # HTTP 200 -> exit 0 + exact terraform import
                    proc, imports, paths = _run_case(_make_state(True, False, case), 200)
                    self.assertEqual(proc.returncode, 0, f"{case['label']} HTTP 200 failed: {proc.stderr}")
                    self.assertEqual(
                        imports,
                        [["import", case["expected_addr"], case["expected_id"]]],
                        f"{case['label']} recorded wrong import args: {imports}",
                    )
                    self.assertTrue(
                        any(f"/locations/{case['location']}/" in p for p in paths),
                        f"{case['label']} GET URL must include /locations/{case['location']}/, got: {paths}",
                    )

                    # HTTP 404 -> exit 0 + no import
                    proc, imports, _ = _run_case(_make_state(True, False, case), 404)
                    self.assertEqual(proc.returncode, 0, f"{case['label']} HTTP 404 must exit 0: {proc.stderr}")
                    self.assertEqual(imports, [], f"{case['label']} HTTP 404 must not import: {imports}")

                    # HTTP 403 and 500 -> exit non-zero + no import
                    for err_code in (403, 500):
                        proc, imports, _ = _run_case(_make_state(True, False, case), err_code)
                        self.assertNotEqual(
                            proc.returncode,
                            0,
                            f"{case['label']} HTTP {err_code} must exit non-zero",
                        )
                        self.assertEqual(
                            imports,
                            [],
                            f"{case['label']} HTTP {err_code} must not import: {imports}",
                        )
        finally:
            server.shutdown()
            server.server_close()

    def test_make_plan_connectors_runs_adopt_before_plan_and_apply_does_not(self):
        """make plan-connectors must run terraform import before plan -out; make apply-connectors must never run import."""
        class _OkAssistantHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                body = json.dumps({"name": self.path}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server, base_url = self._start_server(_OkAssistantHandler)
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                workdir = os.path.join(tmpdir, "work")
                stub_dir = os.path.join(tmpdir, "stubs")
                os.makedirs(workdir, exist_ok=True)
                os.makedirs(stub_dir, exist_ok=True)

                os.symlink(os.path.join(REPO_ROOT, "scripts"), os.path.join(workdir, "scripts"))
                shutil.copy2(os.path.join(REPO_ROOT, "Makefile"), os.path.join(workdir, "Makefile"))

                tf_log = os.path.join(tmpdir, "tf_calls.jsonl")
                self._create_gcloud_stub(stub_dir)
                self._create_terraform_stub(stub_dir, tf_log)

                with open(os.path.join(workdir, "terraform.tfvars"), "w", encoding="utf-8") as f:
                    f.write(
                        'customer_id = "acmecorp"\n'
                        'customer_name = "Acme Corp"\n'
                        'company_domain = "acme.com"\n'
                        'workspace_customer_id = "C09999999"\n'
                        'billing_account = "012345-6789AB-CDEF01"\n'
                        'environments = ["non-prod"]\n'
                        'enable_connectors = true\n'
                    )

                with open(os.path.join(workdir, "terraform.tfstate"), "w", encoding="utf-8") as sf:
                    json.dump(
                        {
                            "version": 4,
                            "resources": [
                                {
                                    "type": "google_discovery_engine_search_engine",
                                    "name": "engines",
                                    "instances": [
                                        {
                                            "index_key": "non-prod",
                                            "attributes": {
                                                "project": "acmecorp-non-prod",
                                                "location": "global",
                                                "collection_id": "default_collection",
                                                "engine_id": "acmecorp-non-prod-engine",
                                            },
                                        }
                                    ],
                                }
                            ],
                            "outputs": {
                                "project_ids": {"value": {"non-prod": "acmecorp-non-prod"}},
                            },
                        },
                        sf,
                    )

                env = self._clean_env(
                    stub_dir,
                    {
                        "PRISM_DISCOVERYENGINE_BASE_URL": base_url,
                        "PRISM_HTTP_TIMEOUT_SECONDS": "5",
                    },
                )

                proc_plan = subprocess.run(
                    ["make", "plan-connectors"],
                    cwd=workdir,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                self.assertEqual(
                    proc_plan.returncode,
                    0,
                    f"make plan-connectors failed:\nSTDOUT:\n{proc_plan.stdout}\nSTDERR:\n{proc_plan.stderr}",
                )

                plan_calls = self._read_tf_log(tf_log)
                import_indices = [i for i, c in enumerate(plan_calls) if c and c[0] == "import"]
                plan_out_indices = [
                    i
                    for i, c in enumerate(plan_calls)
                    if c and c[0] == "plan" and any(arg.startswith("-out=") for arg in c)
                ]
                self.assertTrue(import_indices, f"make plan-connectors did not record terraform import: {plan_calls}")
                self.assertTrue(plan_out_indices, f"make plan-connectors did not record terraform plan -out: {plan_calls}")
                self.assertLess(
                    import_indices[0],
                    plan_out_indices[0],
                    f"terraform import must run BEFORE terraform plan -out, got order: {plan_calls}",
                )

                # Clear log and run apply-connectors; assert NO import is recorded
                os.remove(tf_log)
                proc_apply = subprocess.run(
                    ["make", "apply-connectors"],
                    cwd=workdir,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                self.assertEqual(
                    proc_apply.returncode,
                    0,
                    f"make apply-connectors failed:\nSTDOUT:\n{proc_apply.stdout}\nSTDERR:\n{proc_apply.stderr}",
                )

                apply_calls = self._read_tf_log(tf_log)
                apply_imports = [c for c in apply_calls if c and c[0] == "import"]
                self.assertEqual(
                    apply_imports,
                    [],
                    f"make apply-connectors must NOT run terraform import, got: {apply_calls}",
                )
                self.assertTrue(
                    any(c and c[0] == "apply" for c in apply_calls),
                    f"make apply-connectors must invoke terraform apply, got: {apply_calls}",
                )
        finally:
            server.shutdown()
            server.server_close()

    def test_status_names_engine_present_assistant_missing_condition(self):
        """When engine + all enabled connectors exist in state but assistant_names is missing, status.py --json must report phase 3 and explicitly name default_assistant / assistant_adoption."""
        with tempfile.TemporaryDirectory() as tmpdir:
            with open(os.path.join(tmpdir, "terraform.tfvars"), "w", encoding="utf-8") as f:
                f.write(
                    'customer_id = "acmecorp"\n'
                    'customer_name = "Acme Corp"\n'
                    'company_domain = "acme.com"\n'
                    'workspace_customer_id = "C09999999"\n'
                    'billing_account = "012345-6789AB-CDEF01"\n'
                    'environments = ["non-prod"]\n'
                    'enable_connectors = true\n'
                )

            ws_keys = [
                "non-prod-google_mail",
                "non-prod-google_calendar",
                "non-prod-google_drive",
                "non-prod-google_chat",
            ]
            with open(os.path.join(tmpdir, "terraform.tfstate"), "w", encoding="utf-8") as sf:
                json.dump(
                    {
                        "version": 4,
                        "resources": [
                            {
                                "type": "google_discovery_engine_data_connector",
                                "name": "connectors",
                                "instances": [
                                    {"index_key": ck, "attributes": {"data_source": ck.split("-")[-1]}}
                                    for ck in ws_keys
                                ],
                            }
                        ],
                        "outputs": {
                            "project_ids": {"value": {"non-prod": "acmecorp-non-prod"}},
                            "search_engine_names": {
                                "value": {
                                    "non-prod": "projects/acmecorp-non-prod/locations/global/collections/default_collection/engines/eng-np"
                                }
                            },
                            "assistant_names": {"value": {}},
                            "data_connector_names": {
                                "value": {ck: f"projects/p/locations/global/collections/{ck}/dataConnector" for ck in ws_keys}
                            },
                        },
                    },
                    sf,
                )

            proc = subprocess.run(
                [
                    sys.executable,
                    os.path.join(REPO_ROOT, "scripts", "status.py"),
                    "--json",
                    "--skip-auth-check",
                    "--skip-tools-check",
                    "--workdir",
                    tmpdir,
                ],
                cwd=tmpdir,
                env=self._clean_env(),
                capture_output=True,
                text=True,
                timeout=15,
            )
            payload = json.loads(proc.stdout)
            self.assertEqual(payload.get("phase"), 3, f"Expected phase 3, got: {payload}")
            phase_name = str(payload.get("phase_name", "")).lower()
            blockers_text = " ".join(str(b) for b in payload.get("blockers", [])).lower()
            self.assertTrue(
                ("assistant_adoption" in phase_name)
                or ("default_assistant" in phase_name)
                or ("default_assistant" in blockers_text)
                or ("assistant_adoption" in blockers_text),
                f"Expected phase_name or blockers to name default_assistant/assistant_adoption, got: {payload}",
            )

    def test_allocate_licenses_distribute_binds_user_store_and_writes_tfvars(self):
        """allocate_licenses.py --distribute must PATCH default_user_store and write license_config_names to --tfvars-file."""
        expected_cfg_name = "projects/123456789012/locations/global/licenseConfigs/lic-non-prod-01"
        recorded = {"distributed": False, "patches": []}

        class _LicenseFakeHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def _send_json(self, code, payload):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                if path == "/v1/projects/acmecorp-non-prod":
                    self._send_json(200, {"projectNumber": "123456789012", "lifecycleState": "ACTIVE"})
                elif "/billingAccountLicenseConfigs/" in path:
                    self._send_json(200, {"licenseCount": "50", "availableLicenseCount": "40"})
                elif path.endswith("/licenseConfigs"):
                    if recorded["distributed"]:
                        self._send_json(
                            200,
                            {
                                "licenseConfigs": [
                                    {
                                        "name": expected_cfg_name,
                                        "state": "ACTIVE",
                                        "freeTrial": False,
                                        "licenseCount": "5",
                                    }
                                ]
                            },
                        )
                    else:
                        self._send_json(200, {"licenseConfigs": []})
                else:
                    self._send_json(404, {"error": f"unexpected GET {self.path}"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                _ = self.rfile.read(length) if length > 0 else b""
                if ":distributeLicenseConfig" in self.path:
                    recorded["distributed"] = True
                    self._send_json(200, {"done": True, "response": {"name": expected_cfg_name}})
                else:
                    self._send_json(404, {"error": f"unexpected POST {self.path}"})

            def do_PATCH(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length) if length > 0 else b""
                body = json.loads(raw.decode("utf-8")) if raw else {}
                recorded["patches"].append({"path": self.path, "body": body})
                self._send_json(200, body)

        server, base_url = self._start_server(_LicenseFakeHandler)
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                stub_dir = os.path.join(tmpdir, "stubs")
                os.makedirs(stub_dir, exist_ok=True)
                self._create_gcloud_stub(stub_dir)

                cfg_path = os.path.join(tmpdir, "licenses.json")
                tfvars_path = os.path.join(tmpdir, "terraform.tfvars")

                with open(cfg_path, "w", encoding="utf-8") as cf:
                    json.dump(
                        {
                            "billing_account": "012345-6789AB-CDEF01",
                            "license_config_id": "billing-lic-001",
                            "subscription_id": "sub-001",
                            "licensing_project": "billing-central-proj",
                            "location": "global",
                            "allocations": [
                                {
                                    "environment": "non-prod",
                                    "project_id": "acmecorp-non-prod",
                                    "project_number": "123456789012",
                                    "seat_count": 5,
                                }
                            ],
                        },
                        cf,
                    )

                with open(tfvars_path, "w", encoding="utf-8") as tf:
                    tf.write('# Existing customer config\ncustomer_id = "acmecorp"\n')

                env = self._clean_env(
                    stub_dir,
                    {
                        "PRISM_DISCOVERYENGINE_BASE_URL": base_url,
                        "PRISM_CRM_BASE_URL": base_url,
                        "PRISM_HTTP_TIMEOUT_SECONDS": "5",
                    },
                )
                proc = subprocess.run(
                    [
                        sys.executable,
                        os.path.join(REPO_ROOT, "scripts", "allocate_licenses.py"),
                        "--distribute",
                        "--config-file",
                        cfg_path,
                        "--tfvars-file",
                        tfvars_path,
                    ],
                    cwd=tmpdir,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"allocate_licenses.py --distribute failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
                )

                # Assert PATCH userStores/default_user_store was received
                user_store_patches = [
                    p for p in recorded["patches"] if "/userStores/default_user_store" in p["path"]
                ]
                self.assertEqual(
                    len(user_store_patches),
                    1,
                    f"Expected exactly 1 PATCH to userStores/default_user_store, got: {recorded['patches']}",
                )
                patch_body = user_store_patches[0]["body"]
                self.assertEqual(patch_body.get("defaultLicenseConfig"), expected_cfg_name)
                self.assertIs(patch_body.get("enableLicenseAutoRegister"), True)
                self.assertIs(patch_body.get("enableExpiredLicenseAutoUpdate"), True)

                # Assert license_config_names was written to tfvars while preserving existing content
                with open(tfvars_path, "r", encoding="utf-8") as tf:
                    tfvars_content = tf.read()
                self.assertIn('customer_id = "acmecorp"', tfvars_content)
                self.assertIn("license_config_names", tfvars_content)
                self.assertIn(expected_cfg_name, tfvars_content)
                parsed = prism_config_module.read_config(tfvars_path)
                self.assertEqual(
                    parsed.get("license_config_names", {}).get("non-prod"),
                    expected_cfg_name,
                    f"Parsed tfvars missing expected license_config_names['non-prod']: {parsed}",
                )
        finally:
            server.shutdown()
            server.server_close()

    def test_people_directory_requires_workspace_admin_email(self):
        """configure.py --enable-connectors with planned_connectors=['people_directory'] must reject missing/placeholder workspace_admin_email and accept a valid email."""
        configure_script = os.path.join(REPO_ROOT, "scripts", "configure.py")

        def _run_enable(admin_email_line):
            with tempfile.TemporaryDirectory() as tmpdir:
                tfvars_path = os.path.join(tmpdir, "terraform.tfvars")
                state_path = os.path.join(tmpdir, "terraform.tfstate")

                with open(state_path, "w", encoding="utf-8") as sf:
                    json.dump(
                        {
                            "version": 4,
                            "resources": [],
                            "outputs": {
                                "project_ids": {"value": {"non-prod": "acmecorp-non-prod"}}
                            },
                        },
                        sf,
                    )

                with open(tfvars_path, "w", encoding="utf-8") as tf:
                    tf.write(
                        'customer_id = "acmecorp"\n'
                        'customer_name = "Acme Corp"\n'
                        'company_domain = "acme.com"\n'
                        'workspace_customer_id = "C09999999"\n'
                        'billing_account = "012345-6789AB-CDEF01"\n'
                        'environments = ["non-prod"]\n'
                        'planned_connectors = ["people_directory"]\n'
                        'enable_connectors = false\n'
                        'enable_people_directory_connector = false\n'
                        f"{admin_email_line}"
                    )

                proc = subprocess.run(
                    [sys.executable, configure_script, "--enable-connectors", "--workdir", tmpdir],
                    cwd=tmpdir,
                    env=self._clean_env(),
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                updated = prism_config_module.read_config(tfvars_path) or {}
                return proc, updated

        # Missing workspace_admin_email -> exit 1 naming workspace_admin_email
        proc_missing, _ = _run_enable("")
        self.assertEqual(proc_missing.returncode, 1, f"Expected exit 1 when workspace_admin_email is missing: {proc_missing.stdout}")
        self.assertIn("workspace_admin_email", (proc_missing.stdout + proc_missing.stderr).lower())

        # Placeholder workspace_admin_email -> exit 1 naming workspace_admin_email
        proc_placeholder, _ = _run_enable('workspace_admin_email = "admin@example.com"\n')
        self.assertEqual(proc_placeholder.returncode, 1, f"Expected exit 1 when workspace_admin_email is placeholder: {proc_placeholder.stdout}")
        self.assertIn("workspace_admin_email", (proc_placeholder.stdout + proc_placeholder.stderr).lower())

        # Valid workspace_admin_email -> exit 0 and enables people_directory connector
        proc_valid, updated = _run_enable('workspace_admin_email = "admin@acme.com"\n')
        self.assertEqual(
            proc_valid.returncode,
            0,
            f"Expected exit 0 with valid workspace_admin_email:\nSTDOUT:\n{proc_valid.stdout}\nSTDERR:\n{proc_valid.stderr}",
        )
        self.assertIs(updated.get("enable_people_directory_connector"), True)

    def test_people_directory_output_and_dynamic_dwd_scopes_contract(self):
        """outputs.tf and status.py must report native_cloud_identity for People Directory, and main.tf must derive local.dwd_scopes dynamically per connector."""
        # 1. outputs.tf uses local.effective_people_directory_data_source
        with open(os.path.join(REPO_ROOT, "outputs.tf"), "r", encoding="utf-8") as f:
            outputs_content = f.read()
        pd_match = re.search(
            r'output\s+"people_directory_checklist"\s*\{.*?\n\}',
            outputs_content,
            re.DOTALL,
        )
        self.assertIsNotNone(pd_match, "output people_directory_checklist not found in outputs.tf")
        pd_block = pd_match.group(0)
        self.assertIn(
            "local.effective_people_directory_data_source",
            pd_block,
            f"outputs.tf people_directory_checklist must use local.effective_people_directory_data_source:\n{pd_block}",
        )
        self.assertNotIn(
            '"google_people_directory"',
            pd_block,
            "outputs.tf people_directory_checklist must not fall back to google_people_directory",
        )

        # 2. status.py --people-directory-checklist fallback defaults data_source to native_cloud_identity
        with tempfile.TemporaryDirectory() as tmpdir:
            with open(os.path.join(tmpdir, "terraform.tfvars"), "w", encoding="utf-8") as f:
                f.write(
                    'customer_id = "acmecorp"\n'
                    'environments = ["non-prod"]\n'
                )
            # Point PATH to an empty stub dir so `terraform output` fails and exercises status.py fallback
            empty_bin = os.path.join(tmpdir, "nobin")
            os.makedirs(empty_bin, exist_ok=True)
            env = self._clean_env()
            env["PATH"] = empty_bin
            proc = subprocess.run(
                [sys.executable, os.path.join(REPO_ROOT, "scripts", "status.py"), "--people-directory-checklist"],
                cwd=tmpdir,
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, f"status.py --people-directory-checklist failed: {proc.stderr}")
            checklist = json.loads(proc.stdout)
            self.assertEqual(
                checklist.get("non-prod", {}).get("data_source"),
                "native_cloud_identity",
                f"status.py people_directory_checklist must default data_source to native_cloud_identity, got: {checklist}",
            )

        # 3. main.tf derives local.dwd_scopes dynamically per connector (not a static 12-item list)
        with open(os.path.join(REPO_ROOT, "main.tf"), "r", encoding="utf-8") as f:
            main_content = f.read()

        dwd_match = re.search(
            r'dwd_scopes\s*=\s*(.*?)(?=\n\s*\n\s*[a-zA-Z0-9_]+\s*=|\n\s*#|\n\})',
            main_content,
            re.DOTALL,
        )
        self.assertIsNotNone(dwd_match, "local.dwd_scopes definition not found in main.tf")
        dwd_expr = dwd_match.group(1)

        # Must be dynamically derived (not a plain static [...] literal)
        self.assertFalse(
            dwd_expr.lstrip().startswith("["),
            f"local.dwd_scopes must be derived dynamically per connector, not a static list:\n{dwd_expr}",
        )
        self.assertIn("distinct(", dwd_expr, "local.dwd_scopes should deduplicate dynamic scopes with distinct()")

        # Independent scope oracle table: each connector key & its exact required OAuth scopes must appear in the derivation
        expected_scope_oracle = {
            "google_mail": ["https://www.googleapis.com/auth/gmail.readonly"],
            "google_calendar": ["https://www.googleapis.com/auth/calendar.readonly"],
            "google_drive": ["https://www.googleapis.com/auth/drive.readonly"],
            "google_chat": [
                "https://www.googleapis.com/auth/chat.spaces.readonly",
                "https://www.googleapis.com/auth/chat.messages.readonly",
                "https://www.googleapis.com/auth/chat.memberships.readonly",
            ],
            "directory": [
                "https://www.googleapis.com/auth/admin.directory.user.readonly",
                "https://www.googleapis.com/auth/admin.directory.group.readonly",
                "https://www.googleapis.com/auth/admin.directory.group.member.readonly",
                "https://www.googleapis.com/auth/admin.directory.orgunit.readonly",
                "https://www.googleapis.com/auth/admin.directory.userschema.readonly",
                "https://www.googleapis.com/auth/directory.readonly",
            ],
        }
        # Capture the wider DWD locals region in main.tf (in case helper locals like dwd_connector_scopes are defined right above dwd_scopes)
        dwd_region_start = max(0, dwd_match.start() - 2500)
        dwd_region_end = min(len(main_content), dwd_match.end() + 500)
        dwd_region = main_content[dwd_region_start:dwd_region_end]

        for conn_key in ("google_mail", "google_calendar", "google_drive", "google_chat"):
            self.assertIn(
                conn_key,
                dwd_region,
                f"Dynamic DWD scope derivation in main.tf must reference connector '{conn_key}'",
            )
        for scopes in expected_scope_oracle.values():
            for scope_uri in scopes:
                self.assertIn(
                    scope_uri,
                    dwd_region,
                    f"Dynamic DWD scope derivation in main.tf missing required scope '{scope_uri}'",
                )
        self.assertIn(
            "enable_people_directory_connector",
            dwd_region,
            "Dynamic DWD scope derivation in main.tf must account for enable_people_directory_connector",
        )


class TestRelease5OneConfigSource(unittest.TestCase):
    """Independent-oracle tests for Release 5 (v2.0.0 One config source)."""

    @staticmethod
    def _clean_env():
        env = os.environ.copy()
        for key in list(env.keys()):
            if key.startswith("TF_VAR_") or key in (
                "GOOGLE_APPLICATION_CREDENTIALS",
                "CLOUDSDK_AUTH_ACCESS_TOKEN",
            ):
                env.pop(key, None)
        return env

    def test_hcl_importer_handles_hash_in_strings_and_nested_braces_vs_terraform_console(self):
        """Legacy HCL import preserves # and // inside strings and nested braces, matching terraform console exactly."""
        terraform_bin = shutil.which("terraform")
        self.assertIsNotNone(terraform_bin, "terraform binary must be available on PATH for oracle verification")

        legacy_hcl = (
            '// Leading double-slash comment\n'
            '# Leading hash comment\n'
            '/* Block comment\n'
            '   spanning multiple lines */\n'
            'customer_id = "testcust" # trailing hash comment\n'
            'customer_name = "Test Corp" // trailing slash comment\n'
            'company_domain = "test.example.com"\n'
            'workspace_customer_id = "C01234567"\n'
            'billing_account = "012345-6789AB-CDEF01"\n'
            'folder_id = null\n'
            'environments = ["non-prod", "prod"]\n'
            'planned_connectors = ["workspace", "jira"]\n'
            'enable_connectors = false\n'
            'assistant_instructions = "Use #engineering and //docs"\n'
            'seat_allocations = {\n'
            '  "non-prod" = 25\n'
            '  "prod" = 100\n'
            '}\n'
            'workspace_oauth = {\n'
            '  client_id     = "id#1"\n'
            '  client_secret = "sec//2"\n'
            '}\n'
            'jira_config = {\n'
            '  instance_uri = "https://test.atlassian.net" // inline comment\n'
            '  enable_actions = true\n'
            '  entities = ["project", "issue"]\n'
            '  extra_params = {\n'
            '    nested = "val",\n'
            '    flag = "true"\n'
            '  }\n'
            '}\n'
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            shutil.copy(
                os.path.join(REPO_ROOT, "variables.tf"),
                os.path.join(tmpdir, "variables.tf"),
            )
            hcl_path = os.path.join(tmpdir, "terraform.tfvars")
            json_path = os.path.join(tmpdir, "terraform.tfvars.json")
            with open(hcl_path, "w", encoding="utf-8") as f:
                f.write(legacy_hcl)

            imported = prism_config_module.import_hcl_to_json(
                hcl_path, json_path=json_path, backup=True
            )

            # Backup file must be preserved verbatim
            bak_path = f"{hcl_path}.bak"
            self.assertTrue(os.path.isfile(bak_path), f"Expected backup file at {bak_path}")
            with open(bak_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), legacy_hcl)

            # Imported JSON file must exist and match returned dict
            self.assertTrue(os.path.isfile(json_path), f"Expected imported JSON at {json_path}")
            with open(json_path, "r", encoding="utf-8") as f:
                on_disk = json.load(f)
            self.assertEqual(imported, on_disk)

            # Direct value assertions on tricky HCL constructs
            self.assertEqual(imported["assistant_instructions"], "Use #engineering and //docs")
            self.assertEqual(
                imported["jira_config"]["extra_params"],
                {"nested": "val", "flag": "true"},
            )
            self.assertIs(imported["jira_config"]["enable_actions"], True)
            self.assertEqual(imported["jira_config"]["entities"], ["project", "issue"])
            self.assertEqual(imported["seat_allocations"], {"non-prod": 25, "prod": 100})
            self.assertEqual(
                imported["workspace_oauth"],
                {"client_id": "id#1", "client_secret": "sec//2"},
            )
            self.assertIsNone(imported["folder_id"])

            # Independent oracle: terraform console with ONLY variables.tf + var-file
            console_expr = (
                "jsonencode({"
                "customer_id = var.customer_id, "
                "customer_name = var.customer_name, "
                "company_domain = var.company_domain, "
                "workspace_customer_id = var.workspace_customer_id, "
                "billing_account = var.billing_account, "
                "folder_id = var.folder_id, "
                "environments = var.environments, "
                "planned_connectors = var.planned_connectors, "
                "enable_connectors = var.enable_connectors, "
                "assistant_instructions = var.assistant_instructions, "
                "seat_allocations = var.seat_allocations, "
                "workspace_oauth = nonsensitive(var.workspace_oauth), "
                "jira_config = var.jira_config"
                "})\n"
            )

            def _eval_with_terraform_console(var_file_name):
                proc = subprocess.run(
                    [terraform_bin, "console", f"-var-file={var_file_name}"],
                    cwd=tmpdir,
                    env=self._clean_env(),
                    input=console_expr,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"terraform console failed for {var_file_name}:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
                )
                return json.loads(json.loads(proc.stdout.strip()))

            tf_hcl = _eval_with_terraform_console("terraform.tfvars")
            tf_json = _eval_with_terraform_console("terraform.tfvars.json")

            self.assertEqual(
                tf_hcl,
                tf_json,
                "Terraform evaluation of imported terraform.tfvars.json must match legacy HCL terraform.tfvars exactly",
            )
            for key in (
                "customer_id",
                "customer_name",
                "company_domain",
                "workspace_customer_id",
                "billing_account",
                "folder_id",
                "environments",
                "planned_connectors",
                "enable_connectors",
                "assistant_instructions",
                "seat_allocations",
                "workspace_oauth",
            ):
                self.assertEqual(imported[key], tf_hcl[key], f"Mismatch on variable '{key}'")
            for subkey, subval in imported["jira_config"].items():
                self.assertEqual(
                    subval,
                    tf_hcl["jira_config"][subkey],
                    f"Mismatch on jira_config.{subkey}",
                )

    def test_atomic_write_preserves_previous_file_on_mid_write_failure(self):
        """Atomic write must leave previous terraform.tfvars.json byte-for-byte intact and leak no temp files on failure."""
        with tempfile.TemporaryDirectory() as tmpdir:
            json_path = os.path.join(tmpdir, "terraform.tfvars.json")
            initial = {
                "customer_id": "intactcorp",
                "assistant_instructions": "Keep #intact",
                "enable_connectors": False,
            }
            prism_config_module.write_json_atomic(json_path, initial)
            with open(json_path, "rb") as f:
                original_bytes = f.read()

            # Case 1: Crash during os.write before os.replace
            with patch("os.write", side_effect=OSError("simulated mid-write disk full")):
                with self.assertRaises(OSError):
                    prism_config_module.write_json_atomic(json_path, {"customer_id": "corrupted"})
            with open(json_path, "rb") as f:
                self.assertEqual(f.read(), original_bytes)
            self.assertEqual(os.listdir(tmpdir), ["terraform.tfvars.json"])

            # Case 2: Crash during os.replace
            with patch("os.replace", side_effect=OSError("simulated crash before rename")):
                with self.assertRaises(OSError):
                    prism_config_module.write_json_atomic(json_path, {"customer_id": "corrupted"})
            with open(json_path, "rb") as f:
                self.assertEqual(f.read(), original_bytes)
            self.assertEqual(os.listdir(tmpdir), ["terraform.tfvars.json"])

            # Case 3: Unserialisable payload
            with self.assertRaises(TypeError):
                prism_config_module.write_json_atomic(json_path, {"bad": object()})
            with open(json_path, "rb") as f:
                self.assertEqual(f.read(), original_bytes)
            self.assertEqual(os.listdir(tmpdir), ["terraform.tfvars.json"])

    def test_no_duplicate_regex_parsers_or_determine_stage_remain(self):
        """No script under scripts/*.py (excluding test_red.py) may retain duplicated regex tfvars parsers or determine_stage."""
        scripts_dir = os.path.join(REPO_ROOT, "scripts")
        forbidden_tokens = [
            "_parse_flat_map",
            "_extract_balanced_blocks",
            "def parse_tfvars",
            "def update_tfvars",
            "def determine_stage",
            "re.sub(r'#.*$'",
        ]
        violations = []
        for fname in sorted(os.listdir(scripts_dir)):
            if not fname.endswith(".py") or fname == "test_red.py":
                continue
            fpath = os.path.join(scripts_dir, fname)
            with open(fpath, "r", encoding="utf-8") as f:
                for lineno, line in enumerate(f, start=1):
                    for token in forbidden_tokens:
                        if token in line:
                            violations.append(f"scripts/{fname}:{lineno}: found forbidden '{token}'")
        self.assertEqual(
            violations,
            [],
            "Forbidden duplicate parser / stage definitions remain:\n" + "\n".join(violations),
        )

    def test_tfvars_json_is_gitignored(self):
        """terraform.tfvars.json (and *.tfvars.json) must be matched by git check-ignore."""
        for candidate in ("terraform.tfvars.json", "custom.tfvars.json"):
            proc = subprocess.run(
                ["git", "check-ignore", candidate],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"Expected git check-ignore {candidate} to exit 0, got {proc.returncode} (stderr={proc.stderr})",
            )

    def test_configure_and_status_agree_on_stage_with_tfvars_json(self):
        """With subscription_id + license_config_id set and license_config_names missing in terraform.tfvars.json, both status.py and configure.py report Stage 4."""
        with tempfile.TemporaryDirectory() as tmpdir:
            json_path = os.path.join(tmpdir, "terraform.tfvars.json")
            state_path = os.path.join(tmpdir, "terraform.tfstate")

            config_data = {
                "customer_id": "stagecorp",
                "customer_name": "Stage Corp",
                "company_domain": "stagecorp.com",
                "workspace_customer_id": "C09999999",
                "billing_account": "012345-6789AB-CDEF01",
                "environments": ["non-prod"],
                "planned_connectors": ["workspace"],
                "enable_connectors": True,
                "subscription_id": "sub-1234567890",
                "license_config_id": "lic-1234567890",
            }
            prism_config_module.write_json_atomic(json_path, config_data)

            state_data = {
                "version": 4,
                "resources": [],
                "outputs": {
                    "project_ids": {"value": {"non-prod": "stagecorp-non-prod"}},
                    "search_engine_names": {
                        "value": {
                            "non-prod": "projects/123456789/locations/global/collections/default_collection/engines/stagecorp-engine"
                        }
                    },
                    "assistant_names": {
                        "value": {
                            "non-prod": "projects/123456789/locations/global/collections/default_collection/engines/stagecorp-engine/assistants/default_assistant"
                        }
                    },
                    "data_connector_names": {
                        "value": {
                            "non-prod-google_mail": "projects/123456789/locations/global/collections/mail-col/dataConnector",
                            "non-prod-google_calendar": "projects/123456789/locations/global/collections/cal-col/dataConnector",
                            "non-prod-google_drive": "projects/123456789/locations/global/collections/drive-col/dataConnector",
                            "non-prod-google_chat": "projects/123456789/locations/global/collections/chat-col/dataConnector",
                        }
                    },
                },
            }
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump(state_data, f)

            status_proc = subprocess.run(
                [
                    sys.executable,
                    os.path.join(REPO_ROOT, "scripts", "status.py"),
                    "--json",
                    "--workdir",
                    tmpdir,
                    "--skip-auth-check",
                    "--skip-tools-check",
                ],
                cwd=tmpdir,
                env=self._clean_env(),
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(
                status_proc.returncode,
                0,
                f"status.py --json failed:\nSTDOUT:\n{status_proc.stdout}\nSTDERR:\n{status_proc.stderr}",
            )
            status_out = json.loads(status_proc.stdout)

            cfg_proc = subprocess.run(
                [
                    sys.executable,
                    os.path.join(REPO_ROOT, "scripts", "configure.py"),
                    "--check",
                    "--json",
                    "--workdir",
                    tmpdir,
                ],
                cwd=tmpdir,
                env=self._clean_env(),
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(
                cfg_proc.returncode,
                0,
                f"configure.py --check --json failed:\nSTDOUT:\n{cfg_proc.stdout}\nSTDERR:\n{cfg_proc.stderr}",
            )
            cfg_out = json.loads(cfg_proc.stdout)

            self.assertEqual(
                status_out.get("phase"),
                4,
                f"Expected status.py to report phase 4, got: {status_out}",
            )
            self.assertEqual(
                cfg_out.get("stage"),
                4,
                f"Expected configure.py --check --json to report stage 4 (not 5), got: {cfg_out}",
            )


class TestRelease6IsolationRemoteState(unittest.TestCase):
    """Independent-oracle tests for Release 6 (v2.1.0 Isolation & remote state)."""

    @staticmethod
    def _clean_env(stub_dir=None, extra=None):
        env = os.environ.copy()
        for key in list(env.keys()):
            if key.startswith("TF_VAR_") or key in (
                "PRISM_CUSTOMER",
                "GOOGLE_APPLICATION_CREDENTIALS",
                "CLOUDSDK_AUTH_ACCESS_TOKEN",
                "GOOGLE_OAUTH_ACCESS_TOKEN",
            ):
                env.pop(key, None)
        if stub_dir:
            env["PATH"] = f"{stub_dir}{os.pathsep}{env.get('PATH', '')}"
        if extra:
            env.update(extra)
        return env

    @staticmethod
    def _create_gcloud_stub(stub_dir):
        gcloud_stub = os.path.join(stub_dir, "gcloud")
        script = (
            f"#!{sys.executable}\n"
            "import sys\n"
            "print('stub-access-token')\n"
            "sys.exit(0)\n"
        )
        with open(gcloud_stub, "w", encoding="utf-8") as f:
            f.write(script)
        os.chmod(gcloud_stub, 0o755)
        return gcloud_stub

    @staticmethod
    def _create_terraform_stub(stub_dir, log_file):
        tf_stub = os.path.join(stub_dir, "terraform")
        plan_payload = {
            "resource_changes": [
                {
                    "address": 'google_project.projects["prod"]',
                    "type": "google_project",
                    "change": {"actions": ["create"]},
                }
            ]
        }
        script = (
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            f"log_file = {log_file!r}\n"
            f"plan_payload = {plan_payload!r}\n"
            "argv = sys.argv[1:]\n"
            "with open(log_file, 'a', encoding='utf-8') as lf:\n"
            "    lf.write(json.dumps({\n"
            "        'argv': argv,\n"
            "        'tf_var_jira_auth': os.environ.get('TF_VAR_jira_auth', ''),\n"
            "    }) + '\\n')\n"
            "if argv and argv[0] == 'plan':\n"
            "    for arg in argv[1:]:\n"
            "        if arg.startswith('-out='):\n"
            "            out_path = arg.split('=', 1)[1]\n"
            "            os.makedirs(os.path.dirname(out_path) or '.', exist_ok=True)\n"
            "            with open(out_path, 'w', encoding='utf-8') as pf:\n"
            "                pf.write('stub-plan')\n"
            "    sys.exit(0)\n"
            "if len(argv) >= 2 and argv[0] == 'show' and '-json' in argv:\n"
            "    print(json.dumps(plan_payload))\n"
            "    sys.exit(0)\n"
            "sys.exit(0)\n"
        )
        with open(tf_stub, "w", encoding="utf-8") as f:
            f.write(script)
        os.chmod(tf_stub, 0o755)
        return tf_stub

    @staticmethod
    def _write_json(path, payload, mode=None):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        if mode is not None:
            os.chmod(path, mode)

    def test_side_by_side_customer_deployments_never_cross(self):
        """Side-by-side deployments/acme and deployments/globex must stay isolated across status, credentials, plans, and licence files."""
        with tempfile.TemporaryDirectory() as tmpdir:
            workdir = os.path.join(tmpdir, "work")
            stub_dir = os.path.join(tmpdir, "stubs")
            os.makedirs(workdir, exist_ok=True)
            os.makedirs(stub_dir, exist_ok=True)

            shutil.copy2(os.path.join(REPO_ROOT, "Makefile"), os.path.join(workdir, "Makefile"))
            shutil.copytree(
                os.path.join(REPO_ROOT, "scripts"),
                os.path.join(workdir, "scripts"),
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )

            acme_dir = os.path.join(workdir, "deployments", "acme")
            globex_dir = os.path.join(workdir, "deployments", "globex")

            # Acme fixture: Stage 1 (no state), acme-secret, acme-prod licence file
            self._write_json(
                os.path.join(acme_dir, "terraform.tfvars.json"),
                {
                    "customer_id": "acme",
                    "customer_name": "Acme Corp",
                    "company_domain": "acme.com",
                    "workspace_customer_id": "C01111111",
                    "billing_account": "012345-6789AB-CDEF01",
                    "environments": ["prod"],
                    "enable_connectors": False,
                    "enable_jira_connector": False,
                },
            )
            self._write_json(
                os.path.join(acme_dir, ".env.jira"),
                {"api_token": "acme-secret"},
                mode=0o600,
            )
            self._write_json(
                os.path.join(acme_dir, "config", "license_allocations.json"),
                {
                    "billing_account": "012345-6789AB-CDEF01",
                    "license_config_id": "lic-acme",
                    "licensing_project": "acme-prod",
                    "location": "global",
                    "allocations": [
                        {
                            "environment": "prod",
                            "project_id": "acme-prod",
                            "project_number": "111111111111",
                            "seat_count": 10,
                        }
                    ],
                },
                mode=0o600,
            )

            # Globex fixture: Stage 2 (projects in state, connectors disabled), globex-secret, globex-prod licence file
            self._write_json(
                os.path.join(globex_dir, "terraform.tfvars.json"),
                {
                    "customer_id": "globex",
                    "customer_name": "Globex Corp",
                    "company_domain": "globex.com",
                    "workspace_customer_id": "C02222222",
                    "billing_account": "012345-6789AB-CDEF02",
                    "environments": ["prod"],
                    "enable_connectors": False,
                    "enable_jira_connector": False,
                },
            )
            self._write_json(
                os.path.join(globex_dir, "terraform.tfstate"),
                {
                    "version": 4,
                    "resources": [],
                    "outputs": {
                        "project_ids": {"value": {"prod": "globex-prod"}},
                    },
                },
            )
            self._write_json(
                os.path.join(globex_dir, ".env.jira"),
                {"api_token": "globex-secret"},
                mode=0o600,
            )
            self._write_json(
                os.path.join(globex_dir, "config", "license_allocations.json"),
                {
                    "billing_account": "012345-6789AB-CDEF02",
                    "license_config_id": "lic-globex",
                    "licensing_project": "globex-prod",
                    "location": "global",
                    "allocations": [
                        {
                            "environment": "prod",
                            "project_id": "globex-prod",
                            "project_number": "222222222222",
                            "seat_count": 20,
                        }
                    ],
                },
                mode=0o600,
            )

            status_script = os.path.join(workdir, "scripts", "status.py")
            creds_script = os.path.join(workdir, "scripts", "credentials.py")

            # 1. status.py reports phase 1 for acme and phase 2 for globex
            acme_status_proc = subprocess.run(
                [
                    sys.executable,
                    status_script,
                    "--workdir",
                    workdir,
                    "--customer",
                    "acme",
                    "--json",
                    "--skip-auth-check",
                    "--skip-tools-check",
                ],
                cwd=workdir,
                env=self._clean_env(),
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(
                acme_status_proc.returncode,
                0,
                f"acme status.py failed:\nSTDOUT:\n{acme_status_proc.stdout}\nSTDERR:\n{acme_status_proc.stderr}",
            )
            acme_status = json.loads(acme_status_proc.stdout)
            self.assertEqual(acme_status.get("phase"), 1, f"Expected acme phase 1, got: {acme_status}")

            globex_status_proc = subprocess.run(
                [
                    sys.executable,
                    status_script,
                    "--workdir",
                    workdir,
                    "--customer",
                    "globex",
                    "--json",
                    "--skip-auth-check",
                    "--skip-tools-check",
                ],
                cwd=workdir,
                env=self._clean_env(),
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(
                globex_status_proc.returncode,
                2,
                f"globex status.py expected exit 2 (Stage 2 gate):\nSTDOUT:\n{globex_status_proc.stdout}\nSTDERR:\n{globex_status_proc.stderr}",
            )
            globex_status = json.loads(globex_status_proc.stdout)
            self.assertEqual(globex_status.get("phase"), 2, f"Expected globex phase 2, got: {globex_status}")

            # 2. credentials.py --exec isolates .env.jira per deployment directory
            acme_creds_proc = subprocess.run(
                [
                    sys.executable,
                    creds_script,
                    "--workdir",
                    acme_dir,
                    "--exec",
                    "--",
                    sys.executable,
                    "-c",
                    "import os; print(os.environ.get('TF_VAR_jira_auth', ''))",
                ],
                cwd=workdir,
                env=self._clean_env(),
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(acme_creds_proc.returncode, 0, f"acme credentials.py failed: {acme_creds_proc.stderr}")
            self.assertIn("acme-secret", acme_creds_proc.stdout)
            self.assertNotIn("globex-secret", acme_creds_proc.stdout)

            globex_creds_proc = subprocess.run(
                [
                    sys.executable,
                    creds_script,
                    "--workdir",
                    globex_dir,
                    "--exec",
                    "--",
                    sys.executable,
                    "-c",
                    "import os; print(os.environ.get('TF_VAR_jira_auth', ''))",
                ],
                cwd=workdir,
                env=self._clean_env(),
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(globex_creds_proc.returncode, 0, f"globex credentials.py failed: {globex_creds_proc.stderr}")
            self.assertIn("globex-secret", globex_creds_proc.stdout)
            self.assertNotIn("acme-secret", globex_creds_proc.stdout)

            # 3. make plan-foundation CUSTOMER=acme creates plan ONLY under deployments/acme/.plans/ (0700 dir, 0600 file)
            tf_log = os.path.join(tmpdir, "tf_calls.jsonl")
            self._create_gcloud_stub(stub_dir)
            self._create_terraform_stub(stub_dir, tf_log)

            plan_proc = subprocess.run(
                ["make", "plan-foundation", "CUSTOMER=acme"],
                cwd=workdir,
                env=self._clean_env(stub_dir=stub_dir),
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(
                plan_proc.returncode,
                0,
                f"make plan-foundation CUSTOMER=acme failed:\nSTDOUT:\n{plan_proc.stdout}\nSTDERR:\n{plan_proc.stderr}",
            )

            acme_plans_dir = os.path.join(acme_dir, ".plans")
            acme_plan_file = os.path.join(acme_plans_dir, "foundation.tfplan")
            self.assertTrue(os.path.isdir(acme_plans_dir), f"Expected {acme_plans_dir} to exist")
            self.assertTrue(os.path.isfile(acme_plan_file), f"Expected {acme_plan_file} to exist")
            self.assertEqual(
                stat.S_IMODE(os.stat(acme_plans_dir).st_mode),
                0o700,
                f"Expected {acme_plans_dir} mode 0700",
            )
            self.assertEqual(
                stat.S_IMODE(os.stat(acme_plan_file).st_mode),
                0o600,
                f"Expected {acme_plan_file} mode 0600",
            )
            self.assertFalse(
                os.path.exists(os.path.join(workdir, ".plans")),
                "Root .plans/ must NOT be created when CUSTOMER=acme is set",
            )
            self.assertFalse(
                os.path.exists(os.path.join(globex_dir, ".plans")),
                "deployments/globex/.plans/ must NOT be created when CUSTOMER=acme is set",
            )

            # Verify terraform stub saw acme-only secret and acme licence path
            with open(tf_log, "r", encoding="utf-8") as lf:
                tf_calls = [json.loads(line) for line in lf if line.strip()]
            plan_calls = [c for c in tf_calls if c.get("argv") and c["argv"][0] == "plan"]
            self.assertEqual(len(plan_calls), 1, f"Expected 1 terraform plan call, got: {tf_calls}")
            self.assertIn("acme-secret", plan_calls[0]["tf_var_jira_auth"])
            self.assertNotIn("globex-secret", plan_calls[0]["tf_var_jira_auth"])
            self.assertTrue(
                any("deployments/acme/config/license_allocations.json" in arg for arg in plan_calls[0]["argv"]),
                f"Expected acme license_allocations_path in terraform plan args: {plan_calls[0]['argv']}",
            )

            # Licence allocation files remain completely isolated
            with open(os.path.join(acme_dir, "config", "license_allocations.json"), "r", encoding="utf-8") as f:
                acme_lic = json.load(f)
            with open(os.path.join(globex_dir, "config", "license_allocations.json"), "r", encoding="utf-8") as f:
                globex_lic = json.load(f)
            self.assertEqual(acme_lic["licensing_project"], "acme-prod")
            self.assertEqual(globex_lic["licensing_project"], "globex-prod")

    def test_deployments_runtime_artefacts_are_gitignored(self):
        """Every runtime artefact path under deployments/<customer>/ must be matched by git check-ignore."""
        ignored_paths = (
            "deployments/acme/config/license_allocations.json",
            "deployments/acme/terraform.tfvars",
            "deployments/acme/terraform.tfvars.json",
            "deployments/acme/terraform.tfstate",
            "deployments/acme/.plans/foundation.tfplan",
            "deployments/acme/.env.jira",
            "deployments/acme/.env.workspace",
            "deployments/acme/backend.hcl",
        )
        for rel_path in ignored_paths:
            proc = subprocess.run(
                ["git", "check-ignore", rel_path],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"Expected git check-ignore '{rel_path}' to exit 0, got {proc.returncode} (stderr={proc.stderr})",
            )

    def test_root_level_deployment_unchanged(self):
        """Root-level fixture (no --customer, no PRISM_CUSTOMER) must resolve root tfvars and tfstate identically to pre-Release 6."""
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("PRISM_CUSTOMER", None)
                self.assertEqual(
                    os.path.abspath(prism_config_module.resolve_deployment_dir(tmpdir)),
                    os.path.abspath(tmpdir),
                )

            # Case 1: Root terraform.tfvars.json + root terraform.tfstate -> Stage 2
            self._write_json(
                os.path.join(tmpdir, "terraform.tfvars.json"),
                {
                    "customer_id": "rootcorp",
                    "customer_name": "Root Corp",
                    "company_domain": "rootcorp.com",
                    "workspace_customer_id": "C03333333",
                    "billing_account": "012345-6789AB-CDEF01",
                    "environments": ["non-prod", "prod"],
                    "enable_connectors": False,
                },
            )
            self._write_json(
                os.path.join(tmpdir, "terraform.tfstate"),
                {
                    "version": 4,
                    "resources": [],
                    "outputs": {
                        "project_ids": {
                            "value": {"non-prod": "rootcorp-non-prod", "prod": "rootcorp-prod"}
                        }
                    },
                },
            )

            proc_json = subprocess.run(
                [
                    sys.executable,
                    os.path.join(REPO_ROOT, "scripts", "status.py"),
                    "--workdir",
                    tmpdir,
                    "--json",
                    "--skip-auth-check",
                    "--skip-tools-check",
                ],
                cwd=tmpdir,
                env=self._clean_env(),
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(
                proc_json.returncode,
                2,
                f"Root-level Stage 2 status.py expected exit 2:\nSTDOUT:\n{proc_json.stdout}\nSTDERR:\n{proc_json.stderr}",
            )
            payload_json = json.loads(proc_json.stdout)
            self.assertEqual(payload_json.get("phase"), 2)
            self.assertEqual(payload_json.get("handoff_template"), "dwd")

            # Case 2: Root legacy terraform.tfvars (no state) -> Stage 1
            os.remove(os.path.join(tmpdir, "terraform.tfvars.json"))
            os.remove(os.path.join(tmpdir, "terraform.tfstate"))
            with open(os.path.join(tmpdir, "terraform.tfvars"), "w", encoding="utf-8") as f:
                f.write(
                    'customer_id = "rootcorp"\n'
                    'customer_name = "Root Corp"\n'
                    'company_domain = "rootcorp.com"\n'
                    'workspace_customer_id = "C03333333"\n'
                    'billing_account = "012345-6789AB-CDEF01"\n'
                    'environments = ["non-prod", "prod"]\n'
                    'enable_connectors = false\n'
                )

            proc_hcl = subprocess.run(
                [
                    sys.executable,
                    os.path.join(REPO_ROOT, "scripts", "status.py"),
                    "--workdir",
                    tmpdir,
                    "--json",
                    "--skip-auth-check",
                    "--skip-tools-check",
                ],
                cwd=tmpdir,
                env=self._clean_env(),
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(
                proc_hcl.returncode,
                0,
                f"Root-level Stage 1 legacy tfvars status.py expected exit 0:\nSTDOUT:\n{proc_hcl.stdout}\nSTDERR:\n{proc_hcl.stderr}",
            )
            payload_hcl = json.loads(proc_hcl.stdout)
            self.assertEqual(payload_hcl.get("phase"), 1)
            self.assertEqual(payload_hcl.get("phase_name"), "foundation_apply")

    def test_customer_id_rejects_path_traversal(self):
        """Passing path traversal or invalid customer IDs must raise ValueError in resolve_deployment_dir and exit non-zero in status.py."""
        invalid_ids = ("../escape", "foo/bar", "foo\\bar", "..", "/etc/passwd")
        with tempfile.TemporaryDirectory() as tmpdir:
            for bad_id in invalid_ids:
                with self.assertRaises(ValueError, msg=f"resolve_deployment_dir must reject {bad_id!r}"):
                    prism_config_module.resolve_deployment_dir(tmpdir, customer=bad_id)

            for bad_id in ("../escape", "foo/bar"):
                proc = subprocess.run(
                    [
                        sys.executable,
                        os.path.join(REPO_ROOT, "scripts", "status.py"),
                        "--workdir",
                        tmpdir,
                        "--customer",
                        bad_id,
                        "--json",
                        "--skip-auth-check",
                        "--skip-tools-check",
                    ],
                    cwd=tmpdir,
                    env=self._clean_env(),
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertNotEqual(
                    proc.returncode,
                    0,
                    f"status.py --customer {bad_id!r} must exit non-zero, got 0 (stdout={proc.stdout})",
                )
                self.assertNotIn(
                    "unrecognized arguments",
                    proc.stderr.lower(),
                    f"status.py must recognise --customer and reject {bad_id!r} via validation, not argparse unknown-flag error: {proc.stderr}",
                )

    def test_backend_example_and_license_allocations_path_contract(self):
        """backend.tf.example must declare backend 'gcs', main.tf must keep ${path.module}/config/license_allocations.json default, and AGENTS.md <= 150 lines."""
        # 1. backend.tf.example exists and declares backend "gcs"
        backend_example = os.path.join(REPO_ROOT, "backend.tf.example")
        self.assertTrue(os.path.isfile(backend_example), "Expected backend.tf.example at repo root")
        with open(backend_example, "r", encoding="utf-8") as f:
            backend_content = f.read()
        self.assertRegex(
            backend_content,
            r'backend\s+"gcs"\s*\{',
            "backend.tf.example must declare a 'backend \"gcs\"' block",
        )

        # 2. variables.tf declares license_allocations_path defaulting to ""
        with open(os.path.join(REPO_ROOT, "variables.tf"), "r", encoding="utf-8") as f:
            variables_content = f.read()
        var_match = re.search(
            r'variable\s+"license_allocations_path"\s*\{.*?\n\}',
            variables_content,
            re.DOTALL,
        )
        self.assertIsNotNone(var_match, "variables.tf must declare variable 'license_allocations_path'")
        self.assertRegex(
            var_match.group(0),
            r'default\s*=\s*""',
            "variable 'license_allocations_path' must default to empty string \"\"",
        )

        # 3. main.tf local_file.license_allocations preserves ${path.module}/config/license_allocations.json default
        with open(os.path.join(REPO_ROOT, "main.tf"), "r", encoding="utf-8") as f:
            main_content = f.read()
        lf_match = re.search(
            r'resource\s+"local_file"\s+"license_allocations"\s*\{.*?\n\}',
            main_content,
            re.DOTALL,
        )
        self.assertIsNotNone(lf_match, "resource local_file.license_allocations not found in main.tf")
        lf_block = lf_match.group(0)
        self.assertIn(
            "var.license_allocations_path",
            lf_block,
            "local_file.license_allocations must reference var.license_allocations_path",
        )
        self.assertIn(
            '"${path.module}/config/license_allocations.json"',
            lf_block,
            "local_file.license_allocations must preserve ${path.module}/config/license_allocations.json as default",
        )

        # 4. AGENTS.md line count <= 150
        agents_md = os.path.join(REPO_ROOT, "AGENTS.md")
        with open(agents_md, "r", encoding="utf-8") as f:
            line_count = sum(1 for _ in f)
        self.assertLessEqual(
            line_count,
            150,
            f"AGENTS.md exceeds 150-line budget ({line_count} lines)",
        )

    def test_dwd_checklist_scopes_terraform_state_per_customer(self):
        """status.py --dwd-checklist must pass -state=<workdir>/deployments/<customer>/terraform.tfstate when --customer is set and backend.tf is absent, and omit -state when backend.tf exists or --customer is omitted."""
        with tempfile.TemporaryDirectory() as tmpdir:
            workdir = os.path.join(tmpdir, "work")
            stub_dir = os.path.join(tmpdir, "stubs")
            os.makedirs(os.path.join(workdir, "deployments", "acme"), exist_ok=True)
            os.makedirs(stub_dir, exist_ok=True)

            tf_log = os.path.join(tmpdir, "tf_output_calls.jsonl")
            gcloud_stub = os.path.join(stub_dir, "gcloud")
            with open(gcloud_stub, "w", encoding="utf-8") as f:
                f.write(f"#!{sys.executable}\nimport sys\nsys.exit(1)\n")
            os.chmod(gcloud_stub, 0o755)
            tf_stub = os.path.join(stub_dir, "terraform")
            with open(tf_stub, "w", encoding="utf-8") as f:
                f.write(
                    f"#!{sys.executable}\n"
                    "import json, sys\n"
                    f"log_file = {tf_log!r}\n"
                    "argv = sys.argv[1:]\n"
                    "with open(log_file, 'a', encoding='utf-8') as lf:\n"
                    "    lf.write(json.dumps(argv) + '\\n')\n"
                    "if argv and argv[0] == 'output':\n"
                    "    print(json.dumps({'prod': {'project_id': 'acme-prod'}}))\n"
                    "    sys.exit(0)\n"
                    "sys.exit(0)\n"
                )
            os.chmod(tf_stub, 0o755)

            status_script = os.path.join(REPO_ROOT, "scripts", "status.py")

            def _run_dwd(extra_args):
                if os.path.exists(tf_log):
                    os.remove(tf_log)
                proc = subprocess.run(
                    [sys.executable, status_script, "--dwd-checklist", "--workdir", workdir] + extra_args,
                    cwd=workdir,
                    env=self._clean_env(stub_dir=stub_dir),
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"status.py --dwd-checklist {extra_args} failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
                )
                with open(tf_log, "r", encoding="utf-8") as lf:
                    calls = [json.loads(line) for line in lf if line.strip()]
                output_calls = [c for c in calls if c and c[0] == "output"]
                self.assertEqual(len(output_calls), 1, f"Expected 1 terraform output call, got: {calls}")
                return output_calls[0]

            # 1. --customer acme without backend.tf -> passes -state=<workdir>/deployments/acme/terraform.tfstate
            argv_acme = _run_dwd(["--customer", "acme"])
            state_args = [a for a in argv_acme if a.startswith("-state=")]
            self.assertEqual(
                len(state_args),
                1,
                f"Expected -state=... for --customer acme without backend.tf, got: {argv_acme}",
            )
            expected_state = os.path.abspath(os.path.join(workdir, "deployments", "acme", "terraform.tfstate"))
            actual_state = os.path.abspath(os.path.join(workdir, state_args[0].split("=", 1)[1]))
            self.assertEqual(
                actual_state,
                expected_state,
                f"Expected -state={expected_state}, got: {state_args[0]}",
            )

            # 2. Root deployment (no --customer, no backend.tf) -> does NOT pass -state
            argv_root = _run_dwd([])
            self.assertFalse(
                any(a == "-state" or a.startswith("-state=") for a in argv_root),
                f"Root --dwd-checklist must NOT pass -state, got: {argv_root}",
            )

            # 3. --customer acme WITH backend.tf present -> does NOT pass -state
            with open(os.path.join(workdir, "backend.tf"), "w", encoding="utf-8") as bf:
                bf.write('terraform {\n  backend "gcs" {}\n}\n')
            argv_remote = _run_dwd(["--customer", "acme"])
            self.assertFalse(
                any(a == "-state" or a.startswith("-state=") for a in argv_remote),
                f"--customer acme with backend.tf must NOT pass -state, got: {argv_remote}",
            )


class TestStage0InitAndIntake(unittest.TestCase):
    """Tests for ahead-of-time --init, --from-file, environments question, and billing_project warnings."""

    def test_configure_init_scaffolds_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            shutil.copy2(os.path.join(REPO_ROOT, "terraform.tfvars.example"), os.path.join(tmpdir, "terraform.tfvars.example"))
            cmd = [sys.executable, os.path.join(REPO_ROOT, "scripts", "configure.py"), "--workdir", tmpdir, "--customer", "acme", "--init", "--json"]
            res1 = subprocess.run(cmd, capture_output=True, text=True, check=True)
            data1 = json.loads(res1.stdout)
            self.assertEqual(data1["status"], "initialized")
            expected_cfg = os.path.join(tmpdir, "deployments", "acme", "terraform.tfvars.json")
            self.assertTrue(os.path.exists(expected_cfg))

            res2 = subprocess.run(cmd, capture_output=True, text=True, check=True)
            data2 = json.loads(res2.stdout)
            self.assertEqual(data2["status"], "exists")

    def test_configure_from_file_applies_and_validates_environments(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            shutil.copy2(os.path.join(REPO_ROOT, "terraform.tfvars.example"), os.path.join(tmpdir, "terraform.tfvars.example"))
            input_json = os.path.join(tmpdir, "seed.json")
            with open(input_json, "w", encoding="utf-8") as f:
                json.dump({
                    "customer_id": "acme-smoke",
                    "customer_name": "Acme Smoke",
                    "environments": ["non-prod"],
                    "project_id_prefix": "org-",
                    "billing_project": "acme-quota-proj",
                }, f)

            res = subprocess.run(
                [sys.executable, os.path.join(REPO_ROOT, "scripts", "configure.py"), "--workdir", tmpdir, "--customer", "acme", "--from-file", input_json, "--json"],
                capture_output=True, text=True, check=True,
            )
            out = json.loads(res.stdout)
            self.assertEqual(out["status"], "applied")
            saved = json.loads(open(os.path.join(tmpdir, "deployments", "acme", "terraform.tfvars.json"), encoding="utf-8").read())
            self.assertEqual(saved["environments"], ["non-prod"])
            self.assertEqual(saved["project_id_prefix"], "org-")
            self.assertEqual(saved["billing_project"], "acme-quota-proj")

            # Invalid environments rejected
            bad = subprocess.run(
                [sys.executable, os.path.join(REPO_ROOT, "scripts", "configure.py"), "--workdir", tmpdir, "--customer", "acme", "--apply-json", '{"environments": []}'],
                capture_output=True, text=True,
            )
            self.assertNotEqual(bad.returncode, 0)

    def test_interactive_questions_includes_environments_and_audit_warns_on_null_billing_project(self):
        questions = configure_module.get_interactive_questions()
        env_q = next((q for q in questions if q.get("id") == "environments"), None)
        self.assertIsNotNone(env_q)
        self.assertTrue(env_q["is_multi_select"])
        self.assertEqual([o["value"] for o in env_q["options"]], ["non-prod", "prod"])

        audit = configure_module.audit_inputs({"customer_id": "acme", "billing_project": None, "sa_email": None})
        self.assertIn("billing_project", audit["configured_variables"])
        self.assertTrue(any("billing_project" in w for w in audit["warnings"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
