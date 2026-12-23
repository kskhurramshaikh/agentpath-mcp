#!/usr/bin/env python
"""
Human-only CLI for storing a secret in the agentpath-mcp credential vault.

Run this yourself, directly in your own terminal, in the agentpath-mcp
folder:

    python set_secret.py MINDVERSE_BILLING_RECEIPT_EMAIL
    python set_secret.py MINDVERSE_BILLING_RECEIPT_PASSWORD_SHOW_PASSWORD

It prompts with getpass (input is masked, nothing is echoed to the
terminal) and writes straight to the OS credential store (Windows
Credential Manager on Windows). The value never goes through Claude,
an MCP tool call, a chat message, or any file on disk.

To see which secrets a flow needs, ask the agent to list them, or open
the flow's JSON file in flows/ and look at "secret_env_vars".
"""
import getpass
import re
import sys

from vault import set_secret, has_secret


def main():
    if len(sys.argv) != 2:
        print("Usage: python set_secret.py <VAR_NAME>")
        print("Example: python set_secret.py MINDVERSE_BILLING_RECEIPT_EMAIL")
        sys.exit(1)

    var_name = sys.argv[1]
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{2,59}", var_name):    # never repeat it: it may be the secret itself
        print("That is not an entry name, so nothing was saved. Type the name here, such as SPAINE_EDGE_TOKEN,")
        print("and paste the secret only when you are asked for the value.")
        sys.exit(1)

    if has_secret(var_name):
        answer = input(f"{var_name} is already set in the vault. Overwrite? [y/N] ")
        if answer.strip().lower() != "y":
            print("Left unchanged.")
            return

    value = getpass.getpass(f"Enter value for {var_name} (input hidden): ")
    if not value:
        print("Empty value -- nothing saved.")
        sys.exit(1)

    if "EMAIL" in var_name.upper() and any(ch.isspace() for ch in value):
        print("That has a space in it, and an email address cannot. Nothing saved -- please run this again.")
        sys.exit(1)

    set_secret(var_name, value)
    print(f"Saved {var_name} to the vault.")


if __name__ == "__main__":
    main()
