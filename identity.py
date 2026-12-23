"""
Hides who is signed in, before any text leaves this process.

Sarhad finds personal data by judgement and can miss a sign-in name inside a
long page. AgentPath knows which account a flow signs in with, so these names
are removed by rule first: the saved values themselves, and for an email
address the part before the @ and the names inside it.
"""
import os
import re

from vault import get_secret

# Shared mailbox names that are also ordinary words on a page.
COMMON = {"account", "accounts", "admin", "billing", "contact", "finance", "hello", "info", "mail", "office", "payments",
          "sales", "service", "support", "team", "test", "user", "users"}


def _saved(flow: dict):
    for s in flow["steps"]:
        v = s.get("value")
        if isinstance(v, dict) and v.get("type") in ("vault", "env"):
            x = get_secret(v["var"]) if v["type"] == "vault" else os.environ.get(v["var"])
            if x:
                yield x


def hide(flow: dict, text: str) -> str:
    values, names = set(_saved(flow)), set()
    for v in values:
        if "@" in v:
            local = v.split("@")[0]
            names |= {n for n in [local, *re.split(r"[^A-Za-z]+", local)] if len(n) >= 4 and n.lower() not in COMMON}
    for v in sorted(values, key=len, reverse=True):
        text = text.replace(v, "[secret]")
    for n in sorted(names, key=len, reverse=True):
        text = re.sub(rf"(?<![A-Za-z0-9]){re.escape(n)}(?![A-Za-z0-9])", "[account]", text, flags=re.IGNORECASE)
    return text
