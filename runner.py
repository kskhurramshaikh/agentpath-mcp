"""
Headless replay of a structured flow file. Secret values are read straight
from the OS credential vault (see vault.py) on the machine that runs this --
they never pass through the MCP tool call, the agent's context, or the flow
file itself. Older flows recorded before the vault existed may still carry
"env" type values; those are still honored by reading os.environ, so nothing
already recorded breaks.
"""
import json
import os
from pathlib import Path

from playwright.sync_api import sync_playwright

from vault import get_secret

BASE = Path(__file__).resolve().parent
FLOWS_DIR = BASE / "flows"
DOWNLOADS_DIR = BASE / "downloads"
DOWNLOADS_DIR.mkdir(exist_ok=True)


class MissingSecretError(Exception):
    pass


def _locator(page, selector: dict):
    kind = selector["kind"]
    if kind == "role":
        loc = page.get_by_role(selector["role"], name=selector["name"])
    elif kind == "label":
        loc = page.get_by_label(selector["name"])
    elif kind == "test_id":
        loc = page.get_by_test_id(selector["name"])
    else:
        raise ValueError(f"Unknown selector kind: {kind}")
    if "nth" in selector:
        loc = loc.nth(selector["nth"])
    return loc


def _resolve_value(value: dict) -> str:
    if value["type"] == "literal":
        return value["value"]
    if value["type"] == "vault":
        var = value["var"]
        val = get_secret(var)
        if val is None:
            raise MissingSecretError(
                f"'{var}' is not set in the credential vault yet. "
                f"Run this in your own terminal, in the agentpath-mcp folder: "
                f"python set_secret.py {var}"
            )
        return val
    if value["type"] == "env":
        # Legacy support for flows recorded before the vault existed.
        var = value["var"]
        val = os.environ.get(var)
        if val is None:
            raise MissingSecretError(
                f"Environment variable {var} is not set on this machine. "
                f"This flow needs it to fill a field recorded as sensitive. "
                f"(This flow predates the credential vault -- consider "
                f"re-recording it so the secret lives in the vault instead.)"
            )
        return val
    raise ValueError(f"Unknown value type: {value['type']}")


def run_flow(flow_name: str, headless: bool = True, timeout_ms: int = 30000) -> dict:
    flow_path = FLOWS_DIR / f"{flow_name}.json"
    if not flow_path.exists():
        return {"status": "not_found",
                "message": f"No flow named '{flow_name}' in {FLOWS_DIR}."}

    flow = json.loads(flow_path.read_text(encoding="utf-8"))
    downloaded_files = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=headless)
        context = browser.new_context(accept_downloads=True)
        page = context.new_page()
        page.set_default_timeout(timeout_ms)

        try:
            for step in flow["steps"]:
                action = step["action"]

                if action == "goto":
                    page.goto(step["url"], wait_until="networkidle")

                elif action == "fill":
                    loc = _locator(page, step["selector"])
                    loc.fill(_resolve_value(step["value"]))

                elif action == "click":
                    loc = _locator(page, step["selector"])
                    loc.click()

                elif action == "check":
                    loc = _locator(page, step["selector"])
                    loc.check()

                elif action == "select_option":
                    loc = _locator(page, step["selector"])
                    loc.select_option(step["value"])

                elif action == "download":
                    loc = _locator(page, step["selector"])
                    with page.expect_download() as dl_info:
                        loc.click()
                    download = dl_info.value
                    save_path = DOWNLOADS_DIR / download.suggested_filename
                    download.save_as(save_path)
                    downloaded_files.append(str(save_path))

                else:
                    raise ValueError(f"Unknown step action: {action}")

            return {"status": "success", "flow_name": flow_name,
                    "downloaded_files": downloaded_files}

        except MissingSecretError as e:
            return {"status": "missing_secret", "message": str(e)}

        except Exception as e:
            shot = DOWNLOADS_DIR / f"{flow_name}_error.png"
            try:
                page.screenshot(path=str(shot))
            except Exception:
                shot = None
            return {"status": "failed", "message": str(e),
                    "screenshot": str(shot) if shot else None,
                    "downloaded_files": downloaded_files}

        finally:
            context.close()
            browser.close()
