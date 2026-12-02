#!/usr/bin/env python3
"""
Single configuration reader, atomic writer, and one-way HCL importer for Gemini Prism.

Responsibilities:
- Character-wise HCL2 lexer and recursive-descent parser (parse_hcl) for legacy
  terraform.tfvars files, preserving comments and delimiters inside quoted strings.
- Config path resolution preferring terraform.tfvars.json with legacy terraform.tfvars
  fallback (resolve_config_path).
- Unified config reading for JSON and legacy HCL (read_config).
- Atomic 0600 file writes with fsync + os.replace (write_json_atomic, write_config)
  and pure recursive HCL rendering (render_hcl).
- High-level update helper (save_config_updates) enforcing Stage 0 enable_* guards,
  dotted/alias nested merges, Workspace Actions syncing, and secret routing to
  scripts/credentials.py.
- One-way legacy importer (import_hcl_to_json) and CLI (--import-hcl).

Zero external dependencies (Python 3 standard library only).
"""

import argparse
import importlib.util
import json
import os
import re
import secrets
import sys

try:
    from scripts import credentials
except ImportError:
    try:
        import credentials
    except ImportError:
        _creds_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "credentials.py")
        _spec = importlib.util.spec_from_file_location("credentials", _creds_path)
        credentials = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(credentials)


STAGE_0_ENABLE_FLAGS = (
    "enable_connectors",
    "enable_jira_connector",
    "enable_confluence_connector",
    "enable_slack_connector",
    "enable_people_directory_connector",
    "enable_hubspot_connector",
)

SECRET_CONFIG_KEYS = frozenset({
    "workspace_oauth",
    "workspace_auth",
    "jira_auth",
    "confluence_auth",
    "slack_auth",
    "hubspot_auth",
})

FLAT_NESTED_ALIASES = {
    "jira_instance_uri": ("jira_config", "instance_uri"),
    "jira_instance_id": ("jira_config", "instance_id"),
    "confluence_instance_uri": ("confluence_config", "instance_uri"),
    "confluence_instance_id": ("confluence_config", "instance_id"),
    "slack_instance_uri": ("slack_config", "instance_uri"),
    "slack_team_id": ("slack_config", "team_id"),
    "hubspot_instance_uri": ("hubspot_config", "instance_uri"),
    "hubspot_portal_id": ("hubspot_config", "portal_id"),
    "hubspot_enable_actions": ("hubspot_config", "enable_actions"),
}

_BOOL_DOTTED_PATHS = frozenset({
    ("hubspot_config", "enable_actions"),
    ("jira_config", "enable_actions"),
    ("confluence_config", "enable_actions"),
    ("slack_config", "enable_actions"),
})


def _coerce_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in ("true", "1", "yes", "enable", "enabled")


def _is_bare_hcl_ident(name):
    if not isinstance(name, str) or not name:
        return False
    first = name[0]
    if not (first.isalpha() or first == "_"):
        return False
    for ch in name[1:]:
        if not (ch.isalnum() or ch in ("_", "-")):
            return False
    return True


class _HclParser:
    """Character-wise HCL2 scanner and recursive-descent parser for .tfvars files."""

    def __init__(self, text):
        self.text = text
        self.length = len(text)
        self.pos = 0
        self.line = 1
        self.col = 1

    def _error(self, message):
        return ValueError(f"HCL parse error at line {self.line}, col {self.col}: {message}")

    def _peek(self, offset=0):
        idx = self.pos + offset
        if idx >= self.length:
            return ""
        return self.text[idx]

    def _advance(self, count=1):
        for _ in range(count):
            if self.pos >= self.length:
                break
            ch = self.text[self.pos]
            self.pos += 1
            if ch == "\n":
                self.line += 1
                self.col = 1
            else:
                self.col += 1

    def _skip_ws_and_comments(self):
        """Skip whitespace and comments (#, //, /* ... */). Returns True if a newline was crossed."""
        saw_newline = False
        while self.pos < self.length:
            ch = self._peek()
            if ch in (" ", "\t", "\r"):
                self._advance()
            elif ch == "\n":
                saw_newline = True
                self._advance()
            elif ch == "#":
                while self.pos < self.length and self._peek() != "\n":
                    self._advance()
            elif ch == "/" and self._peek(1) == "/":
                self._advance(2)
                while self.pos < self.length and self._peek() != "\n":
                    self._advance()
            elif ch == "/" and self._peek(1) == "*":
                self._advance(2)
                closed = False
                while self.pos < self.length:
                    if self._peek() == "*" and self._peek(1) == "/":
                        self._advance(2)
                        closed = True
                        break
                    if self._peek() == "\n":
                        saw_newline = True
                    self._advance()
                if not closed:
                    raise self._error("Unterminated block comment '/*'")
            else:
                break
        return saw_newline

    def _parse_string(self):
        if self._peek() != '"':
            raise self._error("Expected '\"' to start string")
        self._advance()
        chars = []
        while self.pos < self.length:
            ch = self._peek()
            if ch == '"':
                self._advance()
                return "".join(chars)
            if ch == "\n":
                raise self._error("Unterminated quoted string before newline")
            if ch == "\\":
                self._advance()
                if self.pos >= self.length:
                    raise self._error("Unterminated escape sequence in string")
                esc = self._peek()
                self._advance()
                if esc == '"':
                    chars.append('"')
                elif esc == "\\":
                    chars.append("\\")
                elif esc == "n":
                    chars.append("\n")
                elif esc == "r":
                    chars.append("\r")
                elif esc == "t":
                    chars.append("\t")
                elif esc == "/":
                    chars.append("/")
                elif esc == "u":
                    hex_digits = self.text[self.pos:self.pos + 4]
                    if len(hex_digits) != 4 or any(c not in "0123456789abcdefABCDEF" for c in hex_digits):
                        raise self._error("Invalid \\uXXXX unicode escape")
                    self._advance(4)
                    chars.append(chr(int(hex_digits, 16)))
                elif esc == "U":
                    hex_digits = self.text[self.pos:self.pos + 8]
                    if len(hex_digits) != 8 or any(c not in "0123456789abcdefABCDEF" for c in hex_digits):
                        raise self._error("Invalid \\UXXXXXXXX unicode escape")
                    self._advance(8)
                    chars.append(chr(int(hex_digits, 16)))
                else:
                    chars.append(esc)
            else:
                chars.append(ch)
                self._advance()
        raise self._error("Unterminated quoted string at EOF")

    def _parse_heredoc(self):
        self._advance(2)  # consume '<<'
        indented = False
        if self._peek() == "-":
            indented = True
            self._advance()

        marker_chars = []
        while self.pos < self.length:
            ch = self._peek()
            if ch.isalnum() or ch in ("_", "-"):
                marker_chars.append(ch)
                self._advance()
            else:
                break
        marker = "".join(marker_chars)
        if not marker:
            raise self._error("Expected heredoc marker after '<<'")

        while self.pos < self.length and self._peek() in (" ", "\t", "\r"):
            self._advance()
        if self._peek() != "\n":
            raise self._error(f"Expected newline after heredoc marker {marker!r}")
        self._advance()

        lines = []
        while self.pos <= self.length:
            if self.pos == self.length:
                raise self._error(f"Unterminated heredoc waiting for marker {marker!r}")
            line_start = self.pos
            while self.pos < self.length and self._peek() != "\n":
                self._advance()
            raw_line = self.text[line_start:self.pos]
            clean_line = raw_line[:-1] if raw_line.endswith("\r") else raw_line

            is_closing = (clean_line.lstrip(" \t") == marker) if indented else (clean_line == marker)
            if is_closing:
                break

            if self._peek() == "\n":
                self._advance()
            lines.append(clean_line)

        if indented and lines:
            non_empty_indents = [
                len(ln) - len(ln.lstrip(" \t"))
                for ln in lines
                if ln.strip(" \t")
            ]
            if non_empty_indents:
                min_indent = min(non_empty_indents)
                lines = [ln[min_indent:] if len(ln) >= min_indent else "" for ln in lines]

        if not lines:
            return ""
        return "\n".join(lines) + "\n"

    def _parse_identifier(self):
        start = self.pos
        first = self._peek()
        if not (first.isalpha() or first == "_"):
            raise self._error(f"Expected identifier, found {first!r}")
        self._advance()
        while self.pos < self.length:
            ch = self._peek()
            if ch.isalnum() or ch in ("_", "-"):
                self._advance()
            else:
                break
        return self.text[start:self.pos]

    def _parse_number(self):
        start = self.pos
        if self._peek() in ("-", "+"):
            self._advance()
        digits_before = 0
        while self.pos < self.length and self._peek().isdigit():
            self._advance()
            digits_before += 1
        if digits_before == 0:
            raise self._error("Invalid number literal")

        is_float = False
        if self._peek() == "." and self._peek(1).isdigit():
            is_float = True
            self._advance()
            while self.pos < self.length and self._peek().isdigit():
                self._advance()

        if self._peek() in ("e", "E"):
            is_float = True
            self._advance()
            if self._peek() in ("+", "-"):
                self._advance()
            exp_digits = 0
            while self.pos < self.length and self._peek().isdigit():
                self._advance()
                exp_digits += 1
            if exp_digits == 0:
                raise self._error("Invalid exponent in number literal")

        raw = self.text[start:self.pos]
        return float(raw) if is_float else int(raw)

    def _parse_list(self):
        self._advance()  # consume '['
        items = []
        while True:
            self._skip_ws_and_comments()
            if self._peek() == "]":
                self._advance()
                return items
            if self.pos >= self.length:
                raise self._error("Unterminated list '['")
            items.append(self._parse_value())
            self._skip_ws_and_comments()
            ch = self._peek()
            if ch == ",":
                self._advance()
            elif ch == "]":
                self._advance()
                return items
            else:
                raise self._error(f"Expected ',' or ']' in list, found {ch!r}")

    def _parse_object(self):
        self._advance()  # consume '{'
        obj = {}
        while True:
            self._skip_ws_and_comments()
            ch = self._peek()
            if ch == "}":
                self._advance()
                return obj
            if self.pos >= self.length:
                raise self._error("Unterminated object '{'")

            if ch == '"':
                key = self._parse_string()
            elif ch.isalpha() or ch == "_":
                key = self._parse_identifier()
            else:
                raise self._error(f"Expected object key, found {ch!r}")

            self._skip_ws_and_comments()
            sep = self._peek()
            if sep not in ("=", ":"):
                raise self._error(f"Expected '=' or ':' after key {key!r}, found {sep!r}")
            self._advance()

            value = self._parse_value()
            obj[key] = value

            saw_newline = self._skip_ws_and_comments()
            nxt = self._peek()
            if nxt == ",":
                self._advance()
            elif nxt == "}":
                self._advance()
                return obj
            elif saw_newline:
                continue
            else:
                raise self._error(f"Expected ',', newline, or '}}' after object entry {key!r}, found {nxt!r}")

    def _parse_value(self):
        self._skip_ws_and_comments()
        if self.pos >= self.length:
            raise self._error("Unexpected EOF while parsing value")
        ch = self._peek()
        if ch == '"':
            return self._parse_string()
        if ch == "<" and self._peek(1) == "<":
            return self._parse_heredoc()
        if ch == "[":
            return self._parse_list()
        if ch == "{":
            return self._parse_object()
        if ch.isdigit() or (ch in ("-", "+") and self._peek(1).isdigit()):
            return self._parse_number()
        if ch.isalpha() or ch == "_":
            ident = self._parse_identifier()
            if ident == "true":
                return True
            if ident == "false":
                return False
            if ident == "null":
                return None
            raise self._error(f"Unexpected bare identifier {ident!r} as value")
        raise self._error(f"Unexpected character {ch!r} while parsing value")

    def parse_document(self):
        result = {}
        while True:
            self._skip_ws_and_comments()
            if self.pos >= self.length:
                return result
            ch = self._peek()
            if ch == '"':
                key = self._parse_string()
            elif ch.isalpha() or ch == "_":
                key = self._parse_identifier()
            else:
                raise self._error(f"Expected top-level attribute name, found {ch!r}")

            self._skip_ws_and_comments()
            if self._peek() != "=":
                raise self._error(f"Expected '=' after top-level attribute {key!r}, found {self._peek()!r}")
            self._advance()

            result[key] = self._parse_value()

            saw_newline = self._skip_ws_and_comments()
            if self._peek() == ",":
                self._advance()
            elif self.pos >= self.length:
                return result
            elif not saw_newline:
                raise self._error(f"Expected newline or EOF after attribute {key!r}")


def parse_hcl(text):
    """Parse an HCL2 .tfvars string into a Python dict using a character-wise parser."""
    if not isinstance(text, str):
        raise TypeError(f"parse_hcl expects str, got {type(text).__name__}")
    return _HclParser(text).parse_document()


def _render_hcl_value(value, indent=0):
    pad = "  " * indent
    inner_pad = "  " * (indent + 1)

    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, list):
        if not value:
            return "[]"
        all_scalar = all(
            item is None or isinstance(item, (bool, int, float, str))
            for item in value
        )
        if all_scalar:
            inline = "[" + ", ".join(_render_hcl_value(item, indent) for item in value) + "]"
            if len(inline) <= 100:
                return inline
        lines = ["["]
        for item in value:
            lines.append(f"{inner_pad}{_render_hcl_value(item, indent + 1)},")
        lines.append(f"{pad}]")
        return "\n".join(lines)
    if isinstance(value, dict):
        if not value:
            return "{}"
        lines = ["{"]
        for k, v in value.items():
            key_str = k if _is_bare_hcl_ident(k) else json.dumps(str(k))
            lines.append(f"{inner_pad}{key_str} = {_render_hcl_value(v, indent + 1)}")
        lines.append(f"{pad}}}")
        return "\n".join(lines)
    return json.dumps(str(value))


def render_hcl(data):
    """Render a Python dict to valid HCL2 .tfvars syntax without regex rewriting."""
    if not isinstance(data, dict):
        raise ValueError(f"render_hcl expects a dict, got {type(data).__name__}")
    lines = []
    for key, value in data.items():
        key_str = key if _is_bare_hcl_ident(key) else json.dumps(str(key))
        lines.append(f"{key_str} = {_render_hcl_value(value, indent=0)}")
    if not lines:
        return ""
    return "\n".join(lines) + "\n"


_CUSTOMER_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]*")


def validate_customer_id(customer: str) -> str:
    """
    Validate a customer identifier for safe path namespacing under deployments/<customer>/.
    Enforces ^[a-z0-9][a-z0-9_-]*$ and raises ValueError on invalid or path-traversal inputs.
    """
    if not isinstance(customer, str) or not _CUSTOMER_ID_RE.fullmatch(customer):
        raise ValueError(
            f"Invalid customer ID {customer!r}: must match ^[a-z0-9][a-z0-9_-]*$"
        )
    return customer


def resolve_deployment_dir(workdir=".", customer=None) -> str:
    """
    Resolve the effective deployment directory for a root or customer-isolated deployment.
    Uses explicit customer arg, falling back to PRISM_CUSTOMER env var.
    Returns workdir unchanged when no customer is active; otherwise returns
    <workdir>/deployments/<customer>.
    """
    base = os.fspath(workdir) if workdir else "."
    resolved_customer = customer or os.environ.get("PRISM_CUSTOMER", "").strip() or None
    if resolved_customer is None:
        return base
    validated = validate_customer_id(resolved_customer)
    return os.path.join(base, "deployments", validated)


def resolve_deployment_paths(workdir=".", customer=None) -> dict:
    """
    Resolve all standard runtime artefact paths for a root or customer-isolated deployment.
    """
    deployment_dir = resolve_deployment_dir(workdir=workdir, customer=customer)
    return {
        "deployment_dir": deployment_dir,
        "config_file": resolve_config_path(deployment_dir),
        "state_file": os.path.join(deployment_dir, "terraform.tfstate"),
        "plans_dir": os.path.join(deployment_dir, ".plans"),
        "license_allocations_file": os.path.join(deployment_dir, "config", "license_allocations.json"),
        "backend_config_file": os.path.join(deployment_dir, "backend.hcl"),
    }


def resolve_config_path(workdir=".", config_path=None):
    """
    Resolve the active Prism configuration path.

    Priority:
    1. Explicit config_path if provided.
    2. <workdir>/terraform.tfvars.json if it exists.
    3. <workdir>/terraform.tfvars if it exists.
    4. Default <workdir>/terraform.tfvars.json.
    """
    if config_path:
        return os.fspath(config_path)
    base = os.fspath(workdir) if workdir else "."
    json_candidate = os.path.join(base, "terraform.tfvars.json")
    if os.path.exists(json_candidate):
        return json_candidate
    hcl_candidate = os.path.join(base, "terraform.tfvars")
    if os.path.exists(hcl_candidate):
        return hcl_candidate
    return json_candidate


def read_config(path=None, workdir="."):
    """
    Read a Prism config file (JSON or legacy HCL) and return a dict, or None if absent.
    Raises ValueError on corrupt JSON, non-dict JSON, or invalid HCL.
    """
    target = resolve_config_path(workdir=workdir, config_path=path)
    if not os.path.exists(target):
        return None

    with open(target, "r", encoding="utf-8") as f:
        content = f.read()

    stripped = content.lstrip()
    if target.endswith(".json") or stripped.startswith("{"):
        parsed = json.loads(content)
        if not isinstance(parsed, dict):
            raise ValueError(f"Expected JSON object in {target}, got {type(parsed).__name__}")
        return parsed

    return parse_hcl(content)


def _write_text_atomic(path, text):
    """Atomically write UTF-8 text with mode 0600, fsync, and os.replace."""
    target_path = os.fspath(path)
    target_dir = os.path.dirname(target_path) or "."
    base_name = os.path.basename(target_path)
    tmp_name = f".{base_name}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
    tmp_path = os.path.join(target_dir, tmp_name)
    encoded = text.encode("utf-8")

    fd = None
    try:
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        view = memoryview(encoded)
        total = 0
        while total < len(view):
            written = os.write(fd, view[total:])
            if written <= 0:
                raise OSError(f"Short write while saving {target_path}")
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


def write_json_atomic(path, data):
    """Atomically write a dict as formatted JSON with mode 0600."""
    if not isinstance(data, dict):
        raise ValueError(f"Config data must be a dict, got {type(data).__name__}")
    return _write_text_atomic(path, json.dumps(data, indent=2) + "\n")


def write_config(path, data):
    """
    Atomically write config data to path.
    Writes JSON when path ends with '.json', otherwise pure recursive HCL.
    """
    if not isinstance(data, dict):
        raise ValueError(f"Config data must be a dict, got {type(data).__name__}")
    target_path = os.fspath(path)
    if target_path.endswith(".json"):
        return write_json_atomic(target_path, data)
    return _write_text_atomic(target_path, render_hcl(data))


def _set_nested(data, parts, value):
    cursor = data
    for key in parts[:-1]:
        existing = cursor.get(key)
        if not isinstance(existing, dict):
            existing = {}
            cursor[key] = existing
        cursor = existing
    cursor[parts[-1]] = value


def _load_seed_config(target_path, workdir):
    dir_name = os.path.dirname(target_path) or "."
    candidates = [os.path.join(dir_name, "terraform.tfvars.example")]
    if workdir:
        wd_candidate = os.path.join(os.fspath(workdir), "terraform.tfvars.example")
        if wd_candidate not in candidates:
            candidates.append(wd_candidate)
    abs_dir = os.path.abspath(dir_name)
    parent_dir = os.path.dirname(abs_dir)
    if os.path.basename(parent_dir) == "deployments":
        root_candidate = os.path.join(os.path.dirname(parent_dir), "terraform.tfvars.example")
        if root_candidate not in candidates:
            candidates.append(root_candidate)

    for candidate in candidates:
        if os.path.exists(candidate):
            with open(candidate, "r", encoding="utf-8") as f:
                seeded = parse_hcl(f.read())
            for secret_key in SECRET_CONFIG_KEYS:
                seeded.pop(secret_key, None)
            return seeded
    return {}


def save_config_updates(path, updates, stage=0, allow_enable=False, workdir="."):
    """
    Load config, apply updates with Stage 0 safety guard, dotted/alias merges,
    Workspace Actions syncing, and secret routing, then write atomically.
    """
    target_path = resolve_config_path(workdir=workdir, config_path=path)
    dir_name = os.path.dirname(target_path) or "."

    if os.path.exists(target_path):
        data = read_config(target_path) or {}
    else:
        data = _load_seed_config(target_path, workdir)

    pending = dict(updates or {})

    # Stage 0 safety guard
    if stage == 0 and not allow_enable:
        for flag in STAGE_0_ENABLE_FLAGS:
            pending[flag] = False

    # Route connector secrets to 0600 .env.<connector> files via credentials.py
    credential_updates = (
        ("workspace", pending.get("workspace_oauth") or pending.get("workspace_auth")),
        ("jira", pending.get("jira_auth")),
        ("confluence", pending.get("confluence_auth")),
        ("slack", pending.get("slack_auth")),
        ("hubspot", pending.get("hubspot_auth")),
    )
    for connector_name, raw_auth in credential_updates:
        if not raw_auth:
            continue
        if isinstance(raw_auth, dict):
            payload = raw_auth
        elif connector_name == "hubspot" and not str(raw_auth).strip().startswith("{"):
            payload = {"oauth_access_token": str(raw_auth).strip()}
        else:
            payload = str(raw_auth).strip()
        credentials.write_connector_credentials(dir_name, connector_name, payload)

    # Never store secrets in config files
    for secret_key in SECRET_CONFIG_KEYS:
        pending.pop(secret_key, None)
        data.pop(secret_key, None)

    # Separate top-level updates from nested/dotted updates so nested overlays apply last
    nested_updates = []
    for key, value in pending.items():
        if key in FLAT_NESTED_ALIASES:
            if value is not None:
                nested_updates.append((FLAT_NESTED_ALIASES[key], value))
            continue
        if "." in key:
            parts = tuple(p for p in key.split(".") if p)
            if parts and value is not None:
                nested_updates.append((parts, value))
            continue

        if key in ("geap_governance_mode", "admin_feature_profile"):
            if value is not None:
                data[key] = str(value).strip().lower()
        elif key == "enable_workspace_actions":
            if value is not None:
                ws_act_bool = _coerce_bool(value)
                data["enable_workspace_actions"] = ws_act_bool
                wcfg = data.get("workspace_actions_config")
                if isinstance(wcfg, dict):
                    for sub_cfg in wcfg.values():
                        if isinstance(sub_cfg, dict):
                            sub_cfg["enable_actions"] = ws_act_bool
        elif key in STAGE_0_ENABLE_FLAGS:
            data[key] = _coerce_bool(value)
        else:
            data[key] = value

    for parts, value in nested_updates:
        if parts in _BOOL_DOTTED_PATHS or parts[-1] == "enable_actions":
            value = _coerce_bool(value)
        _set_nested(data, parts, value)

    write_config(target_path, data)
    return data


def import_hcl_to_json(hcl_path, json_path=None, backup=True):
    """
    One-way importer: parse a legacy HCL .tfvars file and write terraform.tfvars.json atomically.
    When backup=True, writes a backup copy to '<hcl_path>.bak' and leaves hcl_path untouched.
    """
    src_path = os.fspath(hcl_path)
    if not os.path.exists(src_path):
        raise FileNotFoundError(f"HCL config file not found: {src_path}")

    with open(src_path, "r", encoding="utf-8") as f:
        raw_text = f.read()

    data = parse_hcl(raw_text)

    if json_path:
        dest_path = os.fspath(json_path)
    else:
        dest_path = os.path.join(os.path.dirname(src_path) or ".", "terraform.tfvars.json")

    if backup:
        _write_text_atomic(f"{src_path}.bak", raw_text)

    write_json_atomic(dest_path, data)
    return data


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Gemini Prism configuration reader and legacy HCL importer."
    )
    parser.add_argument(
        "--import-hcl",
        metavar="PATH",
        help="One-way import a legacy HCL terraform.tfvars file to terraform.tfvars.json.",
    )
    parser.add_argument(
        "--output",
        metavar="PATH",
        help="Destination JSON path for --import-hcl (default: <dir>/terraform.tfvars.json).",
    )
    parser.add_argument(
        "--no-backup",
        action="store_true",
        help="Skip writing <hcl_path>.bak when running --import-hcl.",
    )
    parser.add_argument(
        "--read",
        metavar="PATH",
        help="Read a config file (JSON or HCL) and print it as formatted JSON.",
    )

    args = parser.parse_args(argv)

    if args.import_hcl:
        dest = args.output or os.path.join(
            os.path.dirname(args.import_hcl) or ".", "terraform.tfvars.json"
        )
        data = import_hcl_to_json(
            args.import_hcl,
            json_path=dest,
            backup=not args.no_backup,
        )
        print(f"Imported {len(data)} top-level variables from {args.import_hcl} to {dest}")
        return 0

    if args.read:
        data = read_config(path=args.read)
        if data is None:
            print(f"Config file not found: {args.read}", file=sys.stderr)
            return 1
        print(json.dumps(data, indent=2))
        return 0

    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
