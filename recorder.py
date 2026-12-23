"""
Launches and stops `playwright codegen` as a detached subprocess so an MCP
tool call can return immediately while the human records interactively in
the opened browser window.

IMPORTANT: this only produces a visible, interactive browser window when
the process that runs this code is itself running on the user's own
desktop (i.e. agentpath-mcp registered as a local MCP server in Claude
desktop) -- not inside a cloud sandbox with no display.
"""
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
RECORDINGS_DIR = BASE / "recordings"
FLOWS_DIR = BASE / "flows"
ACTIVE_FILE = RECORDINGS_DIR / "active.json"

RECORDINGS_DIR.mkdir(exist_ok=True)
FLOWS_DIR.mkdir(exist_ok=True)


def _load_active() -> dict:
    if ACTIVE_FILE.exists():
        return json.loads(ACTIVE_FILE.read_text(encoding="utf-8"))
    return {}


def _save_active(data: dict):
    ACTIVE_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def start_recording(flow_name: str, start_url: str) -> dict:
    active = _load_active()
    if flow_name in active:
        return {
            "status": "already_recording",
            "message": f"A recording for '{flow_name}' is already in progress "
                       f"(started {active[flow_name]['started_at']}). "
                       f"Call stop_recording first, or pick a different flow_name.",
        }

    raw_script = RECORDINGS_DIR / f"{flow_name}_raw.py"
    raw_script.unlink(missing_ok=True)

    cmd = [sys.executable, "-m", "playwright", "codegen", start_url,
           "--target", "python", "-o", str(raw_script)]

    popen_kwargs = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, **popen_kwargs)

    active[flow_name] = {
        "pid": proc.pid,
        "start_url": start_url,
        "raw_script": str(raw_script),
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    _save_active(active)

    return {
        "status": "recording_started",
        "flow_name": flow_name,
        "pid": proc.pid,
        "instructions": (
            "A Chromium window with the Playwright Inspector should now be "
            "open on this machine. Log in and perform the navigation/"
            "download steps you want captured. When done, call "
            "stop_recording with this same flow_name -- no need to close "
            "the browser yourself first."
        ),
    }


def _terminate(pid: int):
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except ProcessLookupError:
            pass
        time.sleep(1.5)
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except ProcessLookupError:
            pass


def stop_recording(flow_name: str) -> dict:
    active = _load_active()
    entry = active.get(flow_name)
    if not entry:
        return {"status": "not_recording",
                "message": f"No active recording for '{flow_name}'."}

    _terminate(entry["pid"])
    time.sleep(1.0)  # let the OS flush the codegen output file to disk

    raw_script = Path(entry["raw_script"])
    del active[flow_name]
    _save_active(active)

    if not raw_script.exists() or raw_script.stat().st_size == 0:
        return {
            "status": "empty_recording",
            "message": ("The recording stopped but no script was captured. "
                        "This usually means the browser was closed before "
                        "any action was recorded. Try again and perform at "
                        "least one click before stopping."),
        }

    from redact import redact_file_in_place
    out_path = FLOWS_DIR / f"{flow_name}.json"
    created_at = datetime.now(timezone.utc).isoformat()
    flow, secret_vault_vars, warnings = redact_file_in_place(
        raw_script, flow_name, entry["start_url"], out_path, created_at)

    result = {
        "status": "recorded_incomplete" if flow.get("unsupported") else "recorded",
        "flow_name": flow_name,
        "flow_path": str(out_path),
        "step_count": len(flow["steps"]),
        "warnings": warnings,
    }
    if secret_vault_vars:
        from vault import has_secret
        result["secrets_detected"] = [
            {"vault_var": var, "field": label, "already_in_vault": has_secret(var)}
            for var, label in secret_vault_vars.items()
        ]
        result["note"] = (
            "The fields above were typed during recording and have been "
            "replaced with vault references -- no password or email value "
            "is stored in the flow file. Before running this flow, set each "
            "one yourself (in your own terminal, in the agentpath-mcp "
            "folder) with: python set_secret.py <vault_var>"
        )
    return result


def list_recordings() -> dict:
    return {"active": _load_active(),
            "flows": sorted(p.stem for p in FLOWS_DIR.glob("*.json") if not p.stem.endswith(".cards"))}
