# AgentPath MCP

Record a browser flow once, by hand. Replay it forever, headless, as an MCP
tool call. Built to replace UiPath's portal-automation role -- starting
with bank-statement downloads for the CDC workshop -- without a separate
recorder app: recording and running are both MCP tools on this same
server, so a Claude agent can call them directly.

## Why this exists

UiPath's bank-portal-download step is deterministic, per-bank, GUI
automation. This replaces it with Playwright, recorded interactively once
per bank/portal and replayed headlessly after that. The architecture
keeps two things separate on purpose:

- **Recording** stays local and interactive -- a human logs in once, with
  a real, visible browser window. This server must run as a *local* MCP
  server (registered in Claude desktop, same way `cdc-workshop` is) for
  that window to actually appear on the user's screen. It will not work
  from a cloud sandbox with no display.
- **Running** a recorded flow is headless and can run anywhere -- cloud,
  scheduled, unattended.

## Credential handling

A recording captures a human typing a real password into a real login
form, so the raw Playwright codegen script briefly contains that password
in plaintext. `stop_recording`:

1. parses the raw script into a structured JSON flow,
2. replaces any field whose label looks like a password/email/pin/otp/
   token/card/account with a reference to an environment variable name
   (never the literal value),
3. overwrites and deletes the raw script.

The structured flow file (`flows/<name>.json`) is safe to read, version,
and commit -- it never contains a secret, only env-var names. At replay
time, `run_flow` reads those env vars directly on the machine it runs on;
the values never pass through the MCP tool call or an agent's context.

Set the required env vars (`stop_recording`'s result tells you which) in
the environment of whatever process runs `run_flow` -- do not put them in
a file that gets committed.

## Tools

- `start_recording(flow_name, start_url)` -- opens a visible browser +
  Playwright Inspector at `start_url`. Perform the flow by hand.
- `stop_recording(flow_name)` -- ends the recording, writes
  `flows/<flow_name>.json`, reports which env vars the flow needs.
- `list_flows()` -- lists recorded flows and any recording in progress.
- `get_flow(flow_name)` -- shows a flow's structured steps (no secrets).
- `run_flow(flow_name, headless=True)` -- replays a flow, returns the
  paths of any downloaded files.

## Running it

```
pip install -r requirements.txt
python -m playwright install chromium
python server.py
```

## Registering as a local MCP server (Claude desktop)

Add an entry alongside the existing `cdc-workshop` / `bybit` local
servers in Claude desktop's MCP config, pointing at this folder's
`server.py` with the Python interpreter that has the requirements above
installed. Restart Claude desktop to pick it up.

## Status

v1. The raw-script parser (`redact.py`) handles the common Playwright
codegen patterns (`goto`, `get_by_role`/`get_by_label`/`get_by_test_id`
+ `click`/`fill`/`check`/`select_option`, and a `download` click wrapped
in `expect_download()`). Anything codegen emits outside that pattern set
is silently skipped rather than guessed at -- `stop_recording`'s
`step_count` and `warnings` tell you if a recording came back thin, in
which case re-record more deliberately (click-heavy, minimal stray
clicks).
