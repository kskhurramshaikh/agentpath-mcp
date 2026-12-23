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
   token/card/account with a reference to a named **vault entry** (never
   the literal value),
3. overwrites and deletes the raw script.

The structured flow file (`flows/<name>.json`) is safe to read, version,
and commit -- it never contains a secret, only vault variable names.

Secrets themselves live in the **credential vault** (`vault.py`), which is
just a thin wrapper around [`keyring`](https://pypi.org/project/keyring/) --
the OS's own secret store (Windows Credential Manager, macOS Keychain, or
the Linux Secret Service). That means:

- Secrets are encrypted at rest by the OS, scoped to the logged-in user.
- They are **never** written to any file in this repo, the flow JSON, or
  the Claude desktop config.
- They are **never** passed as an argument to any MCP tool, so they never
  appear in a conversation or an agent's context.

**Setting a secret is a human-only action**, done directly in your own
terminal, never through chat or a tool call:

```
cd agentpath-mcp
python set_secret.py MINDVERSE_BILLING_RECEIPT_EMAIL
python set_secret.py MINDVERSE_BILLING_RECEIPT_PASSWORD_SHOW_PASSWORD
```

Each prompts with `getpass` (input is masked, never echoed, never sent
anywhere) and writes straight into the OS vault. The agent can call
`vault_status(flow_name)` to see which vault entries a flow still needs
-- it gets back `true`/`false` per variable, never the value itself.

At replay time, `run_flow` resolves each `vault`-type field by reading
straight from `vault.py`'s `get_secret()` -- again, on the machine it
runs on, never through the MCP call. (Flows recorded before the vault
existed may still carry `env`-type references for backward compatibility;
those are resolved from `os.environ` instead, but new recordings always
use the vault.)

## Tools

- `start_recording(flow_name, start_url)` -- opens a visible browser +
  Playwright Inspector at `start_url`. Perform the flow by hand.
- `stop_recording(flow_name)` -- ends the recording, writes
  `flows/<flow_name>.json`, reports which vault entries the flow needs.
- `list_flows()` -- lists recorded flows and any recording in progress.
- `get_flow(flow_name)` -- shows a flow's structured steps (no secrets).
- `vault_status(flow_name)` -- shows which vault entries a flow needs and
  whether each is set (presence only, never the value).
- `run_flow(flow_name, headless=True)` -- replays a flow, returns the
  paths of any downloaded files.
- `draft_cards(flow_name)` -- drafts the flow's intent cards and sends them
  to the Learning inbox (one model call).
- `sync_learning()` -- sends waiting cards and fixes to the inbox and
  applies the ones a person approved there. It cannot approve anything.
- `recording_ui()` -- the recording form, for hosts that render it (see
  "Generative UI" below).

## The brain for exceptions

A normal run uses no model. When a step fails, and only then:

1. **Look.** AgentPath describes the page as text. Typed values are left
   out, and any vault secret the page repeats is blanked. Screenshots never
   leave the machine.
2. **Diagnose.** The text goes through Sarhad (masking) and SmartRouter (the
   only holder of the model key) in a separate process, `gate_worker.py`.
   The model may only pick one label and point at one element. Unless it is
   clear, a stronger model gives a second opinion and the two must agree.
3. **Act.** Plain code decides, in `brain.py`:

   | Label | What code does |
   |---|---|
   | `NOT_LOADED` | waits longer, retries the step once |
   | `MOVED_OR_RENAMED` | uses the new control if it passes the limits |
   | `POPUP_BLOCKING` | closes it by close / "later" only, never by accepting |
   | `ALREADY_IN_STATE` | skips the step if the page proves it |
   | `UNKNOWN`, or not sure | stops for a person |

4. **Prove.** The next step's target must appear, or the file must be saved.
   A step whose result cannot be proven is never repaired unapproved.
5. **Learn.** The fix waits in `learning/` and the Learning inbox. The flow
   file changes only after a person approves. Until then the same fix is
   reused with no model call.

Limits that hold whatever the model says:

- No approved **intent cards** (`flows/<name>.cards.json`), no repair.
- An unapproved fix never runs on a step that submits or changes data. That
  includes typing into a field and any form's submit button.
- Payment, transfer, delete, accept, terms, sign-out and similar controls
  are never touched. Cards can add to this list, not shorten it.
- If the page changed between looking and acting, it stops.
- If the page rejects a value from the vault, no model is asked: the result
  names the vault entry to set again.

Set-up: copy `agentpath.config.example.json` to `agentpath.config.json`
(never committed) and fill in the paths. For the inbox, create an edge
called AgentPath on spAIne's Edges page, then
`python set_secret.py SPAINE_EDGE_TOKEN`.

Tests: `python -m pytest -n 5 tests` (scripted model, local test portal) and
`python tests/live_labels.py 3` (real model, a few cents).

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

The recording is read with Python's own parser (`redact.py`). An action
that cannot be replayed is listed in the flow's `unsupported` field,
`stop_recording` returns `recorded_incomplete`, and `run_flow` refuses to
run it. Nothing is skipped silently.

Credential handling uses a real OS-backed vault (see above) instead of
plain environment variables, so secrets are never passed through Claude
desktop's config file or any environment-variable propagation path.

## Generative UI (parked)

`recording_ui.py` contains a working MCP-UI/Apps resource (`text/html`
embedded resource, legacy postMessage protocol: the embedded page sends
`window.parent.postMessage({type:'tool', messageId, payload:{toolName,
params}}, '*')` to call `start_recording`/`stop_recording` itself, listens
for `ui-message-response`, and swaps the view from a Start form to a Stop
button to a result summary). It is **not currently registered as a tool**
in `server.py`: tested 2026-12-01 against this user's Claude desktop, the
host did not render it as an interactive widget -- it surfaced the raw
HTML as plain tool-result text, which the assistant then misdescribed as
a rendered form. Re-register it with `@mcp.tool()` (see git history on
`server.py`) once the connected host supports MCP-UI/Apps resource
rendering for local servers. `start_recording`/`stop_recording` remain
the proven, directly-callable path in the meantime.
