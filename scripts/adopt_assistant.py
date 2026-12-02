#!/usr/bin/env python3
"""
Pre-plan adoption helper for Discovery Engine default_assistant resources.

For each non-deposed google_discovery_engine_search_engine.engines instance in
local Terraform state that does not yet have a corresponding
google_discovery_engine_assistant.default instance in state, checks via the
Discovery Engine v1alpha REST API whether `default_assistant` already exists
server-side.

- HTTP 200 -> runs `terraform import 'google_discovery_engine_assistant.default["<env>"]' <resource_id>`
- HTTP 404 -> assistant does not exist yet; skips with exit 0
- Other HTTP / network / auth error -> prints error to stderr, imports nothing, exits 1

Zero external dependencies (Python 3 standard library only).
"""

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

try:
    from scripts import _prism_config
except ImportError:
    import _prism_config


def _http_timeout():
    raw = os.environ.get("PRISM_HTTP_TIMEOUT_SECONDS", "").strip()
    return float(raw) if raw else 30.0


def _discovery_engine_base_url(location="global"):
    override = os.environ.get("PRISM_DISCOVERYENGINE_BASE_URL", "").strip()
    if override:
        return override.rstrip("/")
    loc = str(location or "global").strip().lower()
    if not loc or loc == "global":
        return "https://discoveryengine.googleapis.com"
    return f"https://{loc}-discoveryengine.googleapis.com"


def _get_access_token():
    env_token = os.environ.get("GOOGLE_OAUTH_ACCESS_TOKEN", "").strip()
    if env_token:
        return env_token

    for cmd in (
        ["gcloud", "auth", "print-access-token"],
        ["gcloud", "auth", "application-default", "print-access-token"],
    ):
        try:
            token = subprocess.check_output(
                cmd, text=True, stderr=subprocess.DEVNULL
            ).strip()
            if token:
                return token
        except Exception:
            continue

    return ""


def _assistant_exists(base_url, resource_id, project, token):
    """
    Check if default_assistant exists server-side.
    Returns (True, None) on HTTP 200, (False, None) on HTTP 404,
    or (None, error_message) on any other HTTP or network error.
    """
    url = f"{base_url}/v1alpha/{resource_id}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    if project:
        headers["x-goog-user-project"] = project

    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=_http_timeout()) as resp:
            if resp.status == 200:
                return True, None
            return None, f"Unexpected HTTP {resp.status} checking {url}"
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False, None
        try:
            body = exc.read().decode("utf-8", errors="replace").strip()
        except Exception:
            body = ""
        detail = f": {body}" if body else ""
        return None, f"HTTP {exc.code} checking {url}{detail}"
    except Exception as exc:
        return None, f"Network error checking {url}: {exc}"


def adopt_assistants(workdir=".", state_file=None, customer=None):
    abs_workdir = os.path.abspath(workdir)
    active_customer = customer or os.environ.get("PRISM_CUSTOMER", "").strip() or None
    deploy_dir = _prism_config.resolve_deployment_dir(abs_workdir, active_customer)
    resolved_state = state_file or os.path.join(deploy_dir, "terraform.tfstate")

    if not os.path.exists(resolved_state):
        return 0

    try:
        with open(resolved_state, "r", encoding="utf-8") as f:
            state = json.load(f)
    except Exception as exc:
        print(f"Error reading Terraform state '{resolved_state}': {exc}", file=sys.stderr)
        return 1

    if not isinstance(state, dict):
        print(f"Error: Terraform state '{resolved_state}' is not a JSON object.", file=sys.stderr)
        return 1

    resources = state.get("resources") or []

    existing_assistants = set()
    engine_instances = []

    for res in resources:
        if not isinstance(res, dict):
            continue
        res_type = res.get("type")
        res_name = res.get("name")
        instances = res.get("instances") or []

        if res_type == "google_discovery_engine_assistant" and res_name == "default":
            for inst in instances:
                if not isinstance(inst, dict) or inst.get("deposed"):
                    continue
                key = inst.get("index_key")
                if key is not None:
                    existing_assistants.add(str(key))
        elif res_type == "google_discovery_engine_search_engine" and res_name == "engines":
            for inst in instances:
                if not isinstance(inst, dict) or inst.get("deposed"):
                    continue
                key = inst.get("index_key")
                if key is not None:
                    engine_instances.append((str(key), inst.get("attributes") or {}))

    candidates = [
        (env_key, attrs)
        for env_key, attrs in engine_instances
        if env_key not in existing_assistants
    ]
    if not candidates:
        return 0

    token = _get_access_token()
    if not token:
        print(
            "Error: Unable to obtain GCP access token for default_assistant adoption "
            "(checked GOOGLE_OAUTH_ACCESS_TOKEN, gcloud auth print-access-token, and ADC).",
            file=sys.stderr,
        )
        return 1

    for env_key, attrs in candidates:
        project = str(attrs.get("project") or attrs.get("project_id") or "").strip()
        location = str(attrs.get("location") or "global").strip() or "global"
        collection_id = str(attrs.get("collection_id") or "default_collection").strip() or "default_collection"
        engine_id = str(attrs.get("engine_id") or "").strip()

        if not project or not engine_id:
            print(
                f"Error: Search engine instance '{env_key}' in state is missing required "
                f"'project' or 'engine_id' attribute.",
                file=sys.stderr,
            )
            return 1

        resource_id = (
            f"projects/{project}/locations/{location}/collections/{collection_id}"
            f"/engines/{engine_id}/assistants/default_assistant"
        )
        base_url = _discovery_engine_base_url(location)
        exists, err = _assistant_exists(base_url, resource_id, project, token)
        if err is not None:
            print(f"Error checking default_assistant for '{env_key}': {err}", file=sys.stderr)
            return 1

        if not exists:
            continue

        address = f'google_discovery_engine_assistant.default["{env_key}"]'
        cmd = ["terraform", "import"]
        if active_customer and not os.path.exists(os.path.join(abs_workdir, "backend.tf")):
            cmd.append(f"-state={resolved_state}")
        cmd.extend([address, resource_id])
        proc = subprocess.run(
            cmd,
            cwd=abs_workdir,
        )
        if proc.returncode != 0:
            print(
                f"Error: terraform import failed for {address} (exit code {proc.returncode}).",
                file=sys.stderr,
            )
            return proc.returncode

    return 0


def main():
    parser = argparse.ArgumentParser(
        description="Adopt existing server-side Discovery Engine default_assistant resources into Terraform state."
    )
    parser.add_argument(
        "--workdir",
        default=".",
        help="Root directory of the Terraform repository (default: '.').",
    )
    parser.add_argument(
        "--customer",
        default=None,
        help="Customer deployment ID (resolves state under deployments/<customer>/terraform.tfstate).",
    )
    parser.add_argument(
        "--state-file",
        default=None,
        help="Optional path to terraform.tfstate (default: <deploy_dir>/terraform.tfstate).",
    )
    args = parser.parse_args()
    try:
        rc = adopt_assistants(workdir=args.workdir, state_file=args.state_file, customer=args.customer)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    sys.exit(rc)


if __name__ == "__main__":
    main()
