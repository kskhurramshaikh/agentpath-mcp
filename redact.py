"""
Turns a raw Playwright codegen script into a structured, redacted flow.

A recorded flow is a human typing real credentials into a real login form, so
the raw script contains plaintext secrets. Every value that looks like a
secret is replaced with a reference to a named vault entry -- never the
literal value. The human sets the real value separately with
`python set_secret.py <name>`. The raw script is shredded after parsing.

The script is read with Python's own parser (ast), not with patterns, and
nothing is ever dropped quietly: a recorded action this module cannot replay
is listed in the flow's "unsupported" field and the runner refuses to run
that flow. A flow that silently lost a step would fail later, somewhere else,
with a misleading error.
"""
import ast
import json
import os
import re
import secrets as _secrets
from pathlib import Path

SECRET_HINTS = (
    "password", "pass", "pin", "otp", "passcode", "secret", "token",
    "card", "cvv", "cvc", "account", "iban", "ssn", "ntn", "cnic",
    "email", "username", "user name", "login", "e-mail",
)

# Ways of finding an element that the runner can rebuild.
FINDERS = {"get_by_role", "get_by_label", "get_by_test_id", "get_by_text", "get_by_placeholder",
           "get_by_alt_text", "get_by_title", "locator", "frame_locator", "filter", "nth"}
FINDER_PROPS = {"first", "last", "content_frame"}
# Finders whose text is something a person can read on the page.
READABLE = {"get_by_label", "get_by_placeholder", "get_by_title", "get_by_test_id", "get_by_alt_text"}

ACTIONS = {"click", "dblclick", "hover", "check", "uncheck", "fill", "press", "select_option"}
ASSERTS = {"to_be_visible", "to_have_text", "to_contain_text", "to_be_checked", "not_to_be_checked",
           "to_have_value", "to_be_empty"}
# Page and browser housekeeping the runner does itself.
HOUSEKEEPING = {"close", "launch", "new_context", "storage_state", "set_default_timeout", "once"}


class Unsupported(Exception):
    """Carries a description that is safe to store: never a typed value."""


def _looks_secret(label: str) -> bool:
    low = label.lower()
    return any(h in low for h in SECRET_HINTS)


def _vault_var_name(flow_name: str, label: str) -> str:
    base = re.sub(r'[^A-Za-z0-9]+', '_', f"{flow_name}_{label}").upper().strip('_')
    return base[:60]


def _value(node):
    """A literal argument, a compiled pattern, or a nested locator."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "compile":
        flags = [n.attr for n in ast.walk(ast.Module(body=[ast.Expr(a) for a in node.args[1:]], type_ignores=[]))
                 if isinstance(n, ast.Attribute)]
        return {"re": ast.literal_eval(node.args[0]), "ignore_case": bool({"IGNORECASE", "I"} & set(flags))}
    if isinstance(node, ast.Call):
        page, parts = _chain(node)
        return {"chain": parts}
    return ast.literal_eval(node)


def _chain(node):
    """page.a(..).b.c(..) -> ("page", [{"m": "a", ...}, ...])"""
    parts = []
    while not isinstance(node, ast.Name):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            name = node.func.attr
            if name not in FINDERS:
                raise Unsupported(f"finding an element with '{name}'")
            part = {"m": name}
            if node.args:
                part["args"] = [_value(a) for a in node.args]
            if node.keywords:
                part["kwargs"] = {k.arg: _value(k.value) for k in node.keywords}
            parts.insert(0, part)
            node = node.func.value
        elif isinstance(node, ast.Attribute):
            if node.attr not in FINDER_PROPS:
                raise Unsupported(f"finding an element with '{node.attr}'")
            parts.insert(0, {"m": node.attr, "prop": True})
            node = node.value
        else:
            raise Unsupported("an element described in a way this version cannot read")
    return node.id, parts


def _selector(parts):
    """The short form older flows use where it is exact; the full chain otherwise."""
    if not parts:
        raise Unsupported("an action on the page itself")
    head, rest = parts[0], parts[1:]
    kw, args = head.get("kwargs", {}), head.get("args", [])
    simple = None
    if head["m"] == "get_by_role" and set(kw) <= {"name", "exact"} and isinstance(kw.get("name"), str):
        simple = {"kind": "role", "role": args[0], "name": kw["name"]}
    elif head["m"] == "get_by_label" and set(kw) <= {"exact"} and isinstance(args[0], str):
        simple = {"kind": "label", "name": args[0]}
    elif head["m"] == "get_by_test_id" and not kw and isinstance(args[0], str):
        simple = {"kind": "test_id", "name": args[0]}
    if simple is not None:
        if kw.get("exact"):
            simple["exact"] = True
        if not rest:
            return simple
        if len(rest) == 1 and rest[0]["m"] == "nth":
            return {**simple, "nth": rest[0]["args"][0]}
    return {"kind": "chain", "parts": parts}


def _field_label(parts):
    """(text to judge the field by, whether a person could read it)."""
    words, readable = [], False
    for p in parts:
        for v in list(p.get("args", [])) + [p.get("kwargs", {}).get("name")]:
            if isinstance(v, dict):
                v = v.get("re")
            if isinstance(v, str) and p["m"] != "get_by_role":
                words.append(v)
        if p["m"] == "get_by_role" and p.get("kwargs", {}).get("name"):
            n = p["kwargs"]["name"]
            words.append(n if isinstance(n, str) else n.get("re", ""))
            readable = True
        if p["m"] in READABLE:
            readable = True
    return " ".join(words) or "field", readable


class _Reader:
    def __init__(self, flow_name):
        self.flow_name = flow_name
        self.steps, self.unsupported, self.vault = [], [], {}

    def body(self, stmts, expecting=()):
        for s in stmts:
            before = len(self.steps)
            try:
                self.statement(s, expecting)
            except Unsupported as e:
                self.unsupported.append({"after_step": before, "what": str(e)})
            except Exception as e:  # never echo the source: it may hold a typed value
                self.unsupported.append({"after_step": before, "what": f"a line that could not be read ({type(e).__name__})"})

    def statement(self, s, expecting):
        if isinstance(s, (ast.Import, ast.ImportFrom, ast.Pass)):
            return
        if isinstance(s, ast.FunctionDef):
            return self.body(s.body)
        if isinstance(s, ast.With):
            return self.with_block(s, expecting)
        if isinstance(s, ast.Assign):
            return self.assign(s)
        if isinstance(s, ast.Expr) and isinstance(s.value, ast.Call):
            return self.call(s.value, expecting)
        if isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant):
            return
        raise Unsupported(f"a '{type(s).__name__}' line")

    def with_block(self, s, expecting):
        want = list(expecting)
        for item in s.items:
            c = item.context_expr
            name = c.func.attr if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) else getattr(getattr(c, "func", None), "id", "")
            if name == "expect_download":
                want.append(("download", None))
            elif name == "expect_popup":
                var = item.optional_vars.id if item.optional_vars else "page1_info"
                want.append(("popup", var.removesuffix("_info")))
            elif name != "sync_playwright":
                raise Unsupported(f"a '{name}' block")
        self.body(s.body, tuple(want))

    def assign(self, s):
        v = s.value
        if isinstance(v, ast.Attribute) and v.attr == "value":      # download = download_info.value
            return
        if isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute):
            if v.func.attr == "new_page":
                if s.targets[0].id != "page":
                    self.steps.append({"action": "new_page", "opens": s.targets[0].id})
                return
            if v.func.attr in HOUSEKEEPING:
                return
        raise Unsupported("an assignment")

    def call(self, c, expecting):
        if isinstance(c.func, ast.Name):
            if c.func.id == "run":
                return
            raise Unsupported(f"'{c.func.id}'")
        name, target = c.func.attr, c.func.value
        if name == "goto":
            return self.add({"action": "goto", "url": ast.literal_eval(c.args[0])}, target.id)
        if isinstance(target, ast.Name) and name in HOUSEKEEPING:
            return
        if isinstance(target, ast.Call) and isinstance(target.func, ast.Name) and target.func.id == "expect":
            return self.check(name, target.args[0], c.args)
        if name not in ACTIONS:
            raise Unsupported(f"the action '{name}'")
        page, parts = _chain(target)
        sel = _selector(parts)
        step = {"action": name, "selector": sel}
        opts = {k.arg: ast.literal_eval(k.value) for k in c.keywords}
        opts.pop("position", None)                                  # where inside the element: not needed to replay
        if opts:
            step["options"] = opts
        if name == "fill":
            step["value"] = self.typed(parts, ast.literal_eval(c.args[0]))
        elif name in ("press", "select_option"):
            step["value"] = ast.literal_eval(c.args[0])
            if name == "press" and len(step["value"]) == 1 and self.is_secret(parts):
                raise Unsupported("a single key pressed in a sensitive field")
        kinds = dict(expecting)
        if "download" in kinds:
            if name != "click":
                raise Unsupported(f"a download started by '{name}'")
            step["action"] = "download"
        if "popup" in kinds:
            step["opens"] = kinds["popup"]
        self.add(step, page)

    def check(self, name, node, args):
        if name not in ASSERTS:
            raise Unsupported(f"the check '{name}'")
        page, parts = _chain(node)
        step = {"action": "assert", "check": name, "selector": _selector(parts)}
        if args:
            if self.is_secret(parts):
                raise Unsupported("a check on the value of a sensitive field")
            step["value"] = ast.literal_eval(args[0])
        self.add(step, page)

    def add(self, step, page):
        if page != "page":
            step["page"] = page
        self.steps.append(step)

    @staticmethod
    def is_secret(parts):
        label, readable = _field_label(parts)
        return _looks_secret(label) or not readable                 # cannot tell what the field is: treat as secret

    def typed(self, parts, literal):
        if not self.is_secret(parts):
            return {"type": "literal", "value": literal}
        label, _ = _field_label(parts)
        var = _vault_var_name(self.flow_name, label)
        self.vault[var] = label
        return {"type": "vault", "var": var}


def parse_and_redact(raw_script_text: str, flow_name: str, start_url: str):
    """Returns (structured_flow_dict, secret_vault_vars_needed, warnings)."""
    r, warnings = _Reader(flow_name), []
    try:
        r.body(ast.parse(raw_script_text).body)
    except SyntaxError:
        r.unsupported.append({"after_step": 0, "what": "the recording was cut off before it was fully written"})
    if not r.steps:
        warnings.append("No steps were found in the recording. The browser may have been closed before any action was taken.")
    if r.unsupported:
        warnings.append(f"{len(r.unsupported)} recorded action(s) cannot be replayed, so this flow will not run: "
                        + "; ".join(f"after step {u['after_step']}: {u['what']}" for u in r.unsupported)
                        + ". Record it again without them.")
    flow = {
        "name": flow_name,
        "start_url": start_url,
        "created_at": None,  # filled in by caller
        "secret_env_vars": sorted(r.vault),
        "steps": r.steps,
    }
    if r.unsupported:
        flow["unsupported"] = r.unsupported
    return flow, r.vault, warnings


def redact_file_in_place(raw_path: Path, flow_name: str, start_url: str, out_path: Path, created_at: str):
    raw_text = raw_path.read_text(encoding="utf-8", errors="replace")
    try:
        flow, secret_vault_vars, warnings = parse_and_redact(raw_text, flow_name, start_url)
        flow["created_at"] = created_at
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(flow, indent=2), encoding="utf-8")
    finally:
        # Shred the raw script whatever happens -- it contains the literal
        # password the human just typed. Overwrite before unlink so it isn't
        # recoverable from the file's old disk blocks via a casual undelete.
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
