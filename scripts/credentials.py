#!/usr/bin/env python3
"""
Python-managed 0600 credential storage and injection for Gemini Prism connectors.

Stores connector secrets as pure JSON files (.env.<connector>) created atomically
with mode 0600 from the first byte (even under umask 000), and injects TF_VAR_*
environment variables directly into child processes without shell sourcing.

Also supports backward-compatible, shell-free reading of legacy
`export TF_VAR_...='...'` files.

Zero external dependencies (Python 3 standard library only).
"""

import argparse
import json
import os
import re
import secrets
import subprocess
import sys

CONNECTOR_CREDENTIALS = {
    "workspace": {
        "env_file": ".env.workspace",
        "tf_var": "TF_VAR_workspace_oauth",
        "legacy_tf_vars": ("TF_VAR_workspace_auth",),
        "tfvars_keys": ("workspace_oauth", "workspace_auth"),
    },
    "jira": {
        "env_file": ".env.jira",
        "tf_var": "TF_VAR_jira_auth",
        "legacy_tf_vars": (),
        "tfvars_keys": ("jira_auth",),
    },
    "confluence": {
        "env_file": ".env.confluence",
        "tf_var": "TF_VAR_confluence_auth",
        "legacy_tf_vars": (),
        "tfvars_keys": ("confluence_auth",),
    },
    "slack": {
        "env_file": ".env.slack",
        "tf_var": "TF_VAR_slack_auth",
        "legacy_tf_vars": (),
        "tfvars_keys": ("slack_auth",),
    },
    "hubspot": {
        "env_file": ".env.hubspot",
        "tf_var": "TF_VAR_hubspot_auth",
        "legacy_tf_vars": (),
        "tfvars_keys": ("hubspot_auth",),
    },
}


def _get_connector_spec(connector):
    key = str(connector).strip().lower()
    if key not in CONNECTOR_CREDENTIALS:
        raise ValueError(
            f"Unknown connector {connector!r}; expected one of: {', '.join(CONNECTOR_CREDENTIALS)}"
        )
    return CONNECTOR_CREDENTIALS[key]


def _has_non_empty_value(data):
    if not isinstance(data, dict) or not data:
        return False
    return any(
        (isinstance(v, str) and bool(v.strip())) or (not isinstance(v, str) and v is not None and v != "")
        for v in data.values()
    )


def _parse_legacy_rhs(rhs):
    """Parse a JSON object from the RHS of a legacy shell assignment without shell eval."""
    rhs = rhs.strip()
    if not rhs:
        return None

    candidates = [rhs]
    if len(rhs) >= 2 and rhs[0] == "'" and rhs[-1] == "'":
        candidates.append(rhs[1:-1])
    elif len(rhs) >= 2 and rhs[0] == '"' and rhs[-1] == '"':
        inner = rhs[1:-1]
        candidates.append(inner)
        candidates.append(inner.replace('\\"', '"').replace("\\\\", "\\"))

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except (ValueError, TypeError):
            continue
    return None


def write_connector_credentials(workdir, connector, payload):
    """
    Atomically write connector credentials as pure JSON with mode 0600 from creation.

    Uses os.open(..., O_WRONLY | O_CREAT | O_EXCL, 0o600) so the file is never
    group- or world-readable, even under umask 000. Never swallows OSError/PermissionError.
    """
    spec = _get_connector_spec(connector)

    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (ValueError, TypeError) as exc:
            raise ValueError(f"Credential payload string for {connector!r} must be valid JSON") from exc

    if not isinstance(payload, dict):
        raise ValueError(f"Credential payload for {connector!r} must be a dict")

    target_dir = os.fspath(workdir) if workdir else "."
    target_path = os.path.join(target_dir, spec["env_file"])
    tmp_name = f".{spec['env_file']}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
    tmp_path = os.path.join(target_dir, tmp_name)
    encoded = (json.dumps(payload, indent=2) + "\n").encode("utf-8")

    fd = None
    try:
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        view = memoryview(encoded)
        total = 0
        while total < len(view):
            written = os.write(fd, view[total:])
            if written <= 0:
                raise OSError("Short write while saving credential file")
            total += written
        os.fsync(fd)
        os.close(fd)
        fd = None
        os.replace(tmp_path, target_path)
    except BaseException:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    return target_path


def read_connector_credentials(workdir, connector):
    """
    Read .env.<connector> as pure JSON, falling back to shell-free parsing of
    legacy `export TF_VAR_...=...` or `TF_VAR_...=...` assignments.

    Returns a dict on success, or None if the file is absent or invalid.
    """
    spec = _get_connector_spec(connector)
    target_dir = os.fspath(workdir) if workdir else "."
    target_path = os.path.join(target_dir, spec["env_file"])

    try:
        with open(target_path, "r", encoding="utf-8") as f:
            raw = f.read()
    except OSError:
        return None

    stripped = raw.strip()
    if not stripped:
        return None

    # 1. Pure JSON format (preferred)
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parsed
    except (ValueError, TypeError):
        pass

    # 2. Legacy `export TF_VAR_...=...` or `TF_VAR_...=...` format (no shell eval)
    allowed_vars = (spec["tf_var"],) + tuple(spec.get("legacy_tf_vars", ()))
    var_pattern = "|".join(re.escape(v) for v in allowed_vars)
    assign_re = re.compile(rf"^\s*(?:export\s+)?(?:{var_pattern})\s*=\s*(.+)$", re.DOTALL)

    full_match = assign_re.match(stripped)
    if full_match:
        parsed = _parse_legacy_rhs(full_match.group(1))
        if parsed is not None:
            return parsed

    line_re = re.compile(rf"^\s*(?:export\s+)?(?:{var_pattern})\s*=\s*(.+)$")
    for line in raw.splitlines():
        line_stripped = line.strip()
        if not line_stripped or line_stripped.startswith("#"):
            continue
        m = line_re.match(line_stripped)
        if m:
            parsed = _parse_legacy_rhs(m.group(1))
            if parsed is not None:
                return parsed

    return None


def iter_connector_credentials(workdir, connector, tfvars=None, env=None):
    """
    Yield parsed credential dicts for a connector in priority order:
    1. Environment variables (TF_VAR_* and any legacy TF_VAR_*)
    2. Credential file (.env.<connector>)
    3. tfvars dict entries
    """
    spec = _get_connector_spec(connector)
    env_map = os.environ if env is None else env

    for var_name in (spec["tf_var"],) + tuple(spec.get("legacy_tf_vars", ())):
        raw = str(env_map.get(var_name, "")).strip()
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict) and parsed:
                    yield parsed
            except (ValueError, TypeError):
                pass

    file_data = read_connector_credentials(workdir, connector)
    if isinstance(file_data, dict) and file_data:
        yield file_data

    if isinstance(tfvars, dict):
        for key in spec.get("tfvars_keys", ()):
            val = tfvars.get(key)
            if isinstance(val, dict) and val:
                yield val


def has_connector_credentials(workdir, connector, tfvars=None, env=None):
    """Return True if the connector has non-empty credentials in env, .env.<connector>, or tfvars."""
    spec = _get_connector_spec(connector)
    env_map = os.environ if env is None else env

    for var_name in (spec["tf_var"],) + tuple(spec.get("legacy_tf_vars", ())):
        raw = str(env_map.get(var_name, "")).strip()
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    if _has_non_empty_value(parsed):
                        return True
                elif parsed:
                    return True
            except (ValueError, TypeError):
                return True

    file_data = read_connector_credentials(workdir, connector)
    if _has_non_empty_value(file_data):
        return True

    if isinstance(tfvars, dict):
        for key in spec.get("tfvars_keys", ()):
            val = tfvars.get(key)
            if isinstance(val, dict):
                if _has_non_empty_value(val):
                    return True
            elif val is not None and str(val).strip():
                return True

    return False


def _fetch_gcloud_access_token(env):
    """Fetch a GCP OAuth access token via gcloud, with ADC fallback."""
    commands = (
        ["gcloud", "auth", "print-access-token"],
        ["gcloud", "auth", "application-default", "print-access-token"],
    )
    for cmd in commands:
        try:
            res = subprocess.run(
                cmd,
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            if res.returncode == 0:
                token = res.stdout.strip()
                if token:
                    return token
        except (OSError, subprocess.SubprocessError):
            continue
    return ""


def load_tf_var_env(workdir, base_env=None, with_token=False):
    """
    Build a child-process environment dict with TF_VAR_* credentials loaded from
    .env.<connector> files (when not already set in base_env) and optionally
    GOOGLE_OAUTH_ACCESS_TOKEN fetched via gcloud.
    """
    env = dict(os.environ if base_env is None else base_env)

    for connector, spec in CONNECTOR_CREDENTIALS.items():
        tf_var = spec["tf_var"]
        if not str(env.get(tf_var, "")).strip():
            data = read_connector_credentials(workdir, connector)
            if isinstance(data, dict) and data:
                env[tf_var] = json.dumps(data)

    if with_token and not str(env.get("GOOGLE_OAUTH_ACCESS_TOKEN", "")).strip():
        token = _fetch_gcloud_access_token(env)
        if token:
            env["GOOGLE_OAUTH_ACCESS_TOKEN"] = token

    return env


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Load connector credentials safely and execute a command."
    )
    parser.add_argument(
        "--workdir",
        default=".",
        help="Directory containing .env.<connector> credential files (default: current directory).",
    )
    parser.add_argument(
        "--with-token",
        action="store_true",
        help="Populate GOOGLE_OAUTH_ACCESS_TOKEN via gcloud if not already set.",
    )
    parser.add_argument(
        "--exec",
        dest="exec_mode",
        action="store_true",
        help="Execute the trailing command with loaded TF_VAR_* environment.",
    )
    parser.add_argument(
        "cmd",
        nargs=argparse.REMAINDER,
        help="Command to execute after --exec -- <cmd...>.",
    )

    args = parser.parse_args(argv)
    if not args.exec_mode:
        parser.error("Expected --exec -- <cmd...>")

    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        parser.error("--exec requires a command to execute")

    env = load_tf_var_env(args.workdir, with_token=args.with_token)
    proc = subprocess.run(cmd, env=env)
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
