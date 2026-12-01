"""
Parses a raw Playwright codegen script into a structured, redacted flow.

A recorded flow is a human typing real credentials into a real login form.
That raw script therefore contains plaintext secrets. This module converts
it into a structured JSON flow where every value that looks like a secret
(password, email, pin, otp, token, card, account, cvv, ssn) is replaced
with a reference to a named vault entry -- never the literal value. The
referenced name is not itself the secret; the human sets the real value
separately with `python set_secret.py <name>`, which writes straight to
the OS credential store (vault.py) and never passes through this parser,
an MCP tool call, or the flow file. The raw script is deleted immediately
after parsing.
"""
import re
import json
import os
import secrets as _secrets
from pathlib import Path

SECRET_HINTS = (
    "password", "pass", "pin", "otp", "passcode", "secret", "token",
    "card", "cvv", "cvc", "account", "iban", "ssn", "ntn", "cnic",
    "email", "username", "user name", "login", "e-mail",
)

GOTO_RE = re.compile(r'page\.goto\((["\'])(.*?)\1')
ROLE_RE = re.compile(
    r'get_by_role\((["\'])(?P<role>.*?)\1\s*,\s*name=(["\'])(?P<name>.*?)\3(?P<rest>[^)]*)\)'
)
LABEL_RE = re.compile(r'get_by_label\((["\'])(?P<name>.*?)\1(?P<rest>[^)]*)\)')
TESTID_RE = re.compile(r'get_by_test_id\((["\'])(?P<name>.*?)\1\)')
ACTION_RE = re.compile(r'\.(click|fill|check|select_option)\((.*)\)\s*$')
NTH_RE = re.compile(r'\.nth\((\d+)\)')
FILL_VALUE_RE = re.compile(r'(["\'])(.*)\1')
DOWNLOAD_EXPECT_RE = re.compile(r'with\s+page\.expect_download\(\)')


def _looks_secret(label: str) -> bool:
    low = label.lower()
    return any(h in low for h in SECRET_HINTS)


def _vault_var_name(flow_name: str, label: str) -> str:
    base = re.sub(r'[^A-Za-z0-9]+', '_', f"{flow_name}_{label}").upper().strip('_')
    return base[:60]


def _parse_selector(line: str):
    """Returns (selector, rest_of_line_after_the_selector_call). nth(), if
    present, appears chained AFTER the selector call closes -- e.g.
    get_by_role("button", name="X").nth(1).click() -- so it lives in the
    returned rest text, not inside the selector call's own arguments."""
    m = ROLE_RE.search(line)
    if m:
        sel = {"kind": "role", "role": m.group("role"), "name": m.group("name")}
        return sel, line[m.end():]
    m = LABEL_RE.search(line)
    if m:
        sel = {"kind": "label", "name": m.group("name")}
        return sel, line[m.end():]
    m = TESTID_RE.search(line)
    if m:
        return {"kind": "test_id", "name": m.group(1)}, line[m.end():]
    return None, line


def parse_and_redact(raw_script_text: str, flow_name: str, start_url: str):
    """Returns (structured_flow_dict, secret_vault_vars_needed, warnings)."""
    steps = []
    warnings = []
    secret_vault_vars = {}  # var_name -> field label (for the "set this" message)
    pending_download = False

    for raw_line in raw_script_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        if DOWNLOAD_EXPECT_RE.search(line):
            pending_download = True
            continue

        g = GOTO_RE.search(line)
        if g:
            steps.append({"action": "goto", "url": g.group(2)})
            continue

        selector, rest = _parse_selector(line)
        if selector is None:
            # Not a selector line we recognise (e.g. context/browser setup,
            # download.save_as(...), close() calls) -- skip silently, these
            # are either boilerplate or handled structurally elsewhere.
            continue

        nth_m = NTH_RE.search(rest)
        if nth_m:
            selector["nth"] = int(nth_m.group(1))

        act = ACTION_RE.search(rest)
        if not act:
            continue
        action = act.group(1)
        args = act.group(2)

        label = selector.get("name", "")

        if action == "click":
            step = {"action": "download" if pending_download else "click",
                    "selector": selector}
            steps.append(step)
            pending_download = False
            continue

        if action == "fill":
            vm = FILL_VALUE_RE.search(args)
            literal = vm.group(2) if vm else ""
            if _looks_secret(label):
                var_name = _vault_var_name(flow_name, label)
                secret_vault_vars[var_name] = label
                steps.append({
                    "action": "fill",
                    "selector": selector,
                    "value": {"type": "vault", "var": var_name},
                })
            else:
                steps.append({
                    "action": "fill",
                    "selector": selector,
                    "value": {"type": "literal", "value": literal},
                })
            continue

        if action in ("check", "select_option"):
            vm = FILL_VALUE_RE.search(args)
            literal = vm.group(2) if vm else None
            steps.append({"action": action, "selector": selector, "value": literal})
            continue

    if not steps:
        warnings.append(
            "No recognisable steps were parsed out of the raw recording. "
            "The browser may have been closed before any action was taken, "
            "or codegen used a selector style this parser doesn't yet cover."
        )

    flow = {
        "name": flow_name,
        "start_url": start_url,
        "created_at": None,  # filled in by caller
        "secret_env_vars": sorted(secret_vault_vars.keys()),
        "steps": steps,
    }
    return flow, secret_vault_vars, warnings


def redact_file_in_place(raw_path: Path, flow_name: str, start_url: str, out_path: Path, created_at: str):
    raw_text = raw_path.read_text(encoding="utf-8", errors="replace")
    flow, secret_vault_vars, warnings = parse_and_redact(raw_text, flow_name, start_url)
    flow["created_at"] = created_at

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(flow, indent=2), encoding="utf-8")

    # Shred the raw script -- it contains the literal password/email the
    # human just typed. Overwrite before unlink so it isn't recoverable
    # from the file's old disk blocks via a casual undelete.
    try:
        size = raw_path.stat().st_size
        with open(raw_path, "r+b") as f:
            f.write(_secrets.token_bytes(size))
            f.flush()
            os.fsync(f.fileno())
    except FileNotFoundError:
        pass
    raw_path.unlink(missing_ok=True)

    return flow, secret_vault_vars, warnings
