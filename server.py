"""
AgentPath MCP server -- record once (interactive, human-in-the-loop),
replay forever (headless), as MCP tools an agent can call directly instead
of a human running Playwright scripts by hand.

Register this as a local MCP server in Claude desktop (same mechanism as
cdc-workshop) so start_recording opens a real, visible browser window on
this machine.
"""
from pathlib import Path
from fastmcp import FastMCP

import recorder
import runner
import vault

# recording_ui() (MCP-UI/Apps generative UI for the recording form) was
# built and is correct per spec, but tested 2026-12-01 against this user's
# Claude desktop and the host did not render it as an interactive widget --
# it just surfaced the raw HTML as text, which the assistant then
# misdescribed as a form that wasn't actually there. Not registered as a
# tool for now. The implementation lives in recording_ui.py; re-register it
# with `@mcp.tool()` (see git history for this file) once the host supports
# MCP-UI/Apps resource rendering for local servers. start_recording /
# stop_recording / run_flow below are unaffected and are the proven path.

mcp = FastMCP("agentpath")


@mcp.tool()
def start_recording(flow_name: str, start_url: str) -> dict:
    """Open a visible browser with the Playwright Inspector pointed at
    start_url and begin recording. Perform the login/navigation/download
    steps by hand in that window, then call stop_recording with the same
    flow_name. flow_name should be a short slug, e.g. 'hbl_statement'."""
    return recorder.start_recording(flow_name, start_url)


@mcp.tool()
def stop_recording(flow_name: str) -> dict:
    """Stop an in-progress recording and convert it into a structured,
    replayable flow. Any field that looks like a password/email/pin/token
    is replaced with a vault reference -- the flow file never contains a
    literal secret. Returns which vault entries need to be set (by the
    human, with set_secret.py, never through this tool) before the flow
    can be run."""
    return recorder.stop_recording(flow_name)


@mcp.tool()
def vault_status(flow_name: str) -> dict:
    """Check which vault entries a recorded flow needs and whether each is
    already set, WITHOUT ever reading or returning the actual secret value.
    Use this to tell the human exactly what's still missing before a
    run_flow call. Values are never exposed to this tool or returned by
    it -- only true/false presence."""
    path = Path(__file__).resolve().parent / "flows" / f"{flow_name}.json"
    if not path.exists():
        return {"status": "not_found", "flow_name": flow_name}
    import json
    flow = json.loads(path.read_text(encoding="utf-8"))
    needed = flow.get("secret_env_vars", [])
    return {
        "flow_name": flow_name,
        "vault_vars": [
            {"var": var, "set": vault.has_secret(var)} for var in needed
        ],
        "all_set": all(vault.has_secret(var) for var in needed) if needed else True,
        "note": ("Missing ones must be set by the human directly in their "
                 "own terminal with: python set_secret.py <var> -- never "
                 "by passing the value to this or any other tool."),
    }


@mcp.tool()
def list_flows() -> dict:
    """List recorded (ready-to-run) flows and any recording currently in
    progress."""
    return recorder.list_recordings()


@mcp.tool()
def get_flow(flow_name: str) -> dict:
    """Return the structured steps of a recorded flow (no secrets --
    sensitive fields show only their vault variable name, never a value)."""
    path = Path(__file__).resolve().parent / "flows" / f"{flow_name}.json"
    if not path.exists():
        return {"status": "not_found", "flow_name": flow_name}
    import json
    return json.loads(path.read_text(encoding="utf-8"))


@mcp.tool()
def run_flow(flow_name: str, headless: bool = True) -> dict:
    """Replay a previously recorded flow. Secret fields are filled straight
    from the OS credential vault on this machine -- never passed through
    this call. Returns the paths of any files the flow downloaded (e.g. a
    bank statement), which can then be read and handed to Sarhad for
    redaction. If a needed secret isn't in the vault yet, call vault_status
    first to see what's missing."""
    return runner.run_flow(flow_name, headless=headless)


if __name__ == "__main__":
    mcp.run()
