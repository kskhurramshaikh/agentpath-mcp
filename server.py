"""
AgentPath MCP server -- record once (interactive, human-in-the-loop),
replay forever (headless), as MCP tools an agent can call directly instead
of a human running Playwright scripts by hand.

Register this as a local MCP server in Claude desktop (same mechanism as
cdc-workshop) so start_recording opens a real, visible browser window on
this machine.
"""
from pathlib import Path
from fastmcp import FastMCP, Context
from fastmcp.apps.config import AppConfig, UI_EXTENSION_ID
from fastmcp.resources import TextResource
from fastmcp.utilities.mime import UI_MIME_TYPE

import cards
import gate
import learning
import recorder
import runner
import vault
from recording_ui import RECORDING_UI_HTML, RECORDING_UI_URI

# Second attempt at the recording-flow generative UI (2026-12-01), this time
# using the official MCP Apps pattern (spec 2026-01-26, the
# io.modelcontextprotocol/ui extension) rather than the earlier "legacy"
# MCP-UI embedded-resource pattern, which this user's Claude desktop did not
# render. See recording_ui.py for why this version should behave
# differently: a separate ui:// resource plus the real JSON-RPC-over-
# postMessage handshake the spec defines, with Claude desktop itself named
# as a reference host in that spec. start_recording / stop_recording /
# run_flow are unaffected either way and remain directly callable by the
# agent regardless of whether the widget renders.

mcp = FastMCP("agentpath")

mcp.add_resource(TextResource(
    uri=RECORDING_UI_URI,
    name="recording-form",
    title="Record a flow",
    mime_type=UI_MIME_TYPE,
    text=RECORDING_UI_HTML,
))


@mcp.tool()
def debug_client_capabilities(ctx: Context) -> dict:
    """Diagnostic only: report whether the connected MCP client (Claude
    desktop) declared support for the MCP Apps / generative-UI extension
    during its handshake, and what its full declared capabilities look like.
    Call this once to find out whether a non-rendering widget is a client
    capability gap or something else -- not part of the normal recording
    workflow."""
    caps = ctx.session.client_capabilities
    return {
        "client_declares_ui_extension": ctx.client_supports_extension(UI_EXTENSION_ID),
        "raw_client_capabilities": caps.model_dump(exclude_none=True) if caps else None,
        "client_info": getattr(ctx.session, "client_params", None)
        and getattr(ctx.session.client_params, "clientInfo", None)
        and ctx.session.client_params.clientInfo.model_dump(exclude_none=True),
    }


@mcp.tool(app=AppConfig(resource_uri=RECORDING_UI_URI, visibility=["model"]))
def recording_ui() -> str:
    """Open an interactive form to record a new browser flow: enter a flow
    name and start URL, click Start Recording, perform the steps by hand in
    the browser window that opens, then click Stop Recording. Prefer this
    over calling start_recording/stop_recording directly when a human is
    present to use the form."""
    return (
        "Recording form opened. Use it to start recording, or call "
        "start_recording directly if you'd rather drive this yourself."
    )


@mcp.tool(app=AppConfig(visibility=["app", "model"]))
def start_recording(flow_name: str, start_url: str) -> dict:
    """Open a visible browser with the Playwright Inspector pointed at
    start_url and begin recording. Perform the login/navigation/download
    steps by hand in that window, then call stop_recording with the same
    flow_name. flow_name should be a short slug, e.g. 'hbl_statement'."""
    return recorder.start_recording(flow_name, start_url)


@mcp.tool(app=AppConfig(visibility=["app", "model"]))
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
    first to see what's missing.

    If a step fails and the flow has approved intent cards, one bounded
    repair is tried (the page text goes to the model only through Sarhad and
    SmartRouter). A repair is never saved into the flow without a person's
    approval in the Learning inbox. When the result says a step stopped for a
    person, tell them why; do not try to work around it."""
    return runner.run_flow(flow_name, headless=headless)


@mcp.tool()
def draft_cards(flow_name: str) -> dict:
    """Draft the intent cards for a recorded flow (what each step is for, what
    proves it worked, what a repair may never touch) and send them to the
    Learning inbox. Costs one model call. Only a person can approve them, in
    the inbox; until then nothing in this flow is ever repaired."""
    path = Path(__file__).resolve().parent / "flows" / f"{flow_name}.json"
    if not path.exists():
        return {"status": "not_found", "flow_name": flow_name}
    import json
    flow = json.loads(path.read_text(encoding="utf-8"))
    if flow.get("unsupported"):
        return {"status": "incomplete_recording", "flow_name": flow_name}
    if cards.approved(flow) is not None:
        return {"status": "already_approved", "flow_name": flow_name}
    try:
        doc, call = cards.draft(flow, gate.shared())
    except (gate.GateError, ValueError) as e:
        return {"status": "failed", "message": str(e)}
    learning.add_cards(doc)
    return {"status": "drafted", "steps": len(doc["cards"]), "model_cost_usd": call["cost_usd"], "inbox": sync_learning()}


@mcp.tool()
def sync_learning() -> dict:
    """Send waiting cards and fixes to the spAIne Learning inbox and apply the
    ones a person has approved there. This cannot approve anything itself."""
    try:
        return {"status": "ok", **learning.sync(gate.shared())}
    except (learning.InboxError, gate.GateError) as e:
        waiting = sum(c["status"] == "waiting" for c in learning.all_items())
        return {"status": "not_connected", "message": str(e), "waiting": waiting}


if __name__ == "__main__":
    mcp.run()
