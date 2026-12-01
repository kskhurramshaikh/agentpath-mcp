"""
Credential vault for agentpath-mcp.

Secrets are stored in the operating system's own credential store (Windows
Credential Manager, macOS Keychain, or the Linux Secret Service) via the
`keyring` library -- never in a plaintext file, never in the Claude desktop
config, and never passed through an MCP tool call or the agent's context.

Setting a secret is a human-only action: run `python set_secret.py <VAR>`
in your own terminal. It prompts with getpass (input is not echoed to the
screen and is never sent anywhere) and writes directly to the OS vault.
Nothing in this file, or in any MCP tool, ever accepts a secret value as
an argument -- that would put it in the conversation. Only presence/absence
checks and resolution-for-replay are exposed to the agent.
"""
import keyring

SERVICE_NAME = "agentpath-mcp"


def set_secret(var_name: str, value: str) -> None:
    """Human-only entry point (called from set_secret.py's getpass prompt)."""
    keyring.set_password(SERVICE_NAME, var_name, value)


def get_secret(var_name: str) -> str | None:
    return keyring.get_password(SERVICE_NAME, var_name)


def has_secret(var_name: str) -> bool:
    return get_secret(var_name) is not None


def delete_secret(var_name: str) -> bool:
    try:
        keyring.delete_password(SERVICE_NAME, var_name)
        return True
    except keyring.errors.PasswordDeleteError:
        return False
