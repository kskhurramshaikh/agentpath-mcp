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
    is replaced with an environment-variable reference -- the flow file
    never contains a literal secret. Returns which env vars need to be set
    before the flow can be run."""
    return recorder.stop_recording(flow_name)


@mcp.tool()
def list_flows() -> dict:
    """List recorded (ready-to-run) flows and any recording currently in
    progress."""
    return recorder.list_recordings()


@mcp.tool()
def get_flow(flow_name: str) -> dict:
    """Return the structured steps of a recorded flow (no secrets --
    sensitive fields show only their env-var name, never a value)."""
    path = Path(__file__).resolve().parent / "flows" / f"{flow_name}.json"
    if not path.exists():
        return {"status": "not_found", "flow_name": flow_name}
    import json
    return json.loads(path.read_text(encoding="utf-8"))


@mcp.tool()
def run_flow(flow_name: str, headless: bool = True) -> dict:
    """Replay a previously recorded flow. Secret fields are filled from
    environment variables on this machine -- never passed through this
    call. Returns the paths of any files the flow downloaded (e.g. a bank
    statement), which can then be read and handed to Sarhad for redaction."""
    return runner.run_flow(flow_name, headless=headless)


if __name__ == "__main__":
    mcp.run()
