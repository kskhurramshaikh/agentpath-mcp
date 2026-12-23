"""
Headless replay of a structured flow file. Secret values are read straight
from the OS credential vault (see vault.py) on the machine that runs this --
they never pass through the MCP tool call, the agent's context, or the flow
file itself. Older flows recorded before the vault existed may still carry
"env" type values; those are still honored by reading os.environ, so nothing
already recorded breaks.

No model is involved in a normal run. When a step fails and the flow has
approved intent cards, brain.py gets one bounded chance to recover.
"""
import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect, sync_playwright

import brain as B
import cards
import gate as G
import identity
import learning
from vault import get_secret

BASE = Path(__file__).resolve().parent
FLOWS_DIR = BASE / "flows"
DOWNLOADS_DIR = BASE / "downloads"
RUNS_DIR = BASE / "runs"
DOWNLOADS_DIR.mkdir(exist_ok=True)
CHAIN_OK = {"get_by_role", "get_by_label", "get_by_test_id", "get_by_text", "get_by_placeholder", "get_by_alt_text",
            "get_by_title", "locator", "frame_locator", "filter", "nth", "first", "last", "content_frame"}


class MissingSecretError(Exception):
    pass


class StepFailed(Exception):
    pass


def _arg(page, v):
    if isinstance(v, dict) and "re" in v:
        return re.compile(v["re"], re.IGNORECASE if v.get("ignore_case") else 0)
    if isinstance(v, dict) and "chain" in v:
        return _locator(page, {"kind": "chain", "parts": v["chain"]})
    return v


def _locator(page, selector: dict):
    kind = selector["kind"]
    exact = {"exact": True} if selector.get("exact") else {}
    if kind == "role":
        loc = page.get_by_role(selector["role"], name=selector["name"], **exact)
    elif kind == "label":
        loc = page.get_by_label(selector["name"], **exact)
    elif kind == "test_id":
        loc = page.get_by_test_id(selector["name"])
    elif kind == "chain":
        loc = page
        for p in selector["parts"]:
            if p["m"] not in CHAIN_OK:
                raise ValueError(f"Unknown selector part: {p['m']}")
            loc = getattr(loc, p["m"])
            if not p.get("prop"):
                loc = loc(*[_arg(page, a) for a in p.get("args", [])],
                          **{k: _arg(page, v) for k, v in p.get("kwargs", {}).items()})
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


class Run:
    StepFailed = StepFailed
    locate = staticmethod(_locator)

    def __init__(self, flow, context, timeout_ms):
        self.flow, self.steps, self.context, self.timeout_ms = flow, flow["steps"], context, timeout_ms
        self.id = datetime.now(timezone(timedelta(hours=5))).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        self.dir = RUNS_DIR / f"{flow['name']}-{self.id}"
        self.pages, self.files, self.secrets, self.saved = {}, [], set(), set()
        self.error_kind = ""

    def scrub(self, text: str) -> str:
        """No typed secret ever leaves this process, whatever a page or an error message repeats."""
        for s in sorted(self.secrets, key=len, reverse=True):
            text = text.replace(s, "[secret]").replace(json.dumps(s)[1:-1], "[secret]")
        return identity.hide(self.flow, text)

    def page(self, step):
        return self.pages[step.get("page", "page")]

    def open(self, alias):
        p = self.context.new_page()
        p.set_default_timeout(self.timeout_ms)
        self.pages[alias] = p
        return p

    def shot(self, page, name):
        self.dir.mkdir(parents=True, exist_ok=True)
        p = self.dir / f"{name}.png"
        try:
            page.screenshot(path=str(p))
        except PlaywrightError:
            return None
        return p

    def value(self, v):
        val = _resolve_value(v)
        if v["type"] != "literal" and val:
            self.secrets.add(val)
        return val

    # ------------------------------------------------ doing a step
    def do(self, i, step=None):
        step = step or self.steps[i]
        try:
            self._do(i, step)
        except PlaywrightError as e:
            first = str(e).splitlines()[0]
            blocked = "intercepts pointer events" in str(e)
            self.error_kind = self.scrub("something else on the page is covering the control" if blocked else first)[:200]
            raise StepFailed(self.error_kind) from None

    def _do(self, i, step):
        action = step["action"]
        if action == "new_page":
            self.open(step["opens"])
            return
        page = self.page(step)
        if action == "goto":
            page.goto(step["url"], wait_until="networkidle")
            return
        # The next three exist only in steps a person approved a fix for (or while such a fix is being tried).
        limit = step.get("wait_ms", self.timeout_ms)
        if step.get("skip_if_done") and self.proven(i, wait=min(3000, limit)):
            return
        loc = _locator(page, step["selector"])
        for sel in step.get("dismiss_first", []):
            closer = _locator(page, sel)
            try:
                closer.wait_for(state="visible", timeout=min(3000, limit))
            except PlaywrightError:
                continue                                           # it did not appear this time
            closer.click()
        opts = {**step.get("options", {}), "timeout": limit}

        def act():
            if action in ("click", "dblclick", "hover"):
                getattr(loc, action)(**opts)
            elif action in ("check", "uncheck"):
                getattr(loc, action)(timeout=limit)
            elif action == "fill":
                loc.fill(self.value(step["value"]), timeout=limit)
            elif action in ("press", "select_option"):
                getattr(loc, action)(step["value"], timeout=limit)
            elif action == "assert":
                self.check(loc, step, limit)
            elif action == "download":
                with page.expect_download(timeout=limit) as dl_info:
                    loc.click(**opts)
                download = dl_info.value
                save_path = DOWNLOADS_DIR / Path(download.suggested_filename).name
                download.save_as(save_path)
                self.files.append(str(save_path))
                if save_path.stat().st_size:
                    self.saved.add(i)
            else:
                raise ValueError(f"Unknown step action: {action}")

        if step.get("opens"):
            with page.expect_popup(timeout=limit) as pop:
                act()
            pop.value.set_default_timeout(self.timeout_ms)
            self.pages[step["opens"]] = pop.value
        else:
            act()

    @staticmethod
    def check(loc, step, limit):
        try:
            getattr(expect(loc), step["check"])(*([step["value"]] if "value" in step else []), timeout=limit)
        except AssertionError:
            raise PlaywrightError(f"check failed: {step['check']}") from None

    # ------------------------------------------------ proof
    def proven(self, i, wait=None) -> bool:
        kind = cards.evidence_check(self.steps, i)
        if kind == "download_saved":
            return i in self.saved
        if kind != "next_target_visible":
            return False
        nxt = self.steps[i + 1]
        if nxt.get("page", "page") not in self.pages:
            return False
        loc = _locator(self.page(nxt), nxt["selector"])
        try:
            if wait == 0:
                return loc.first.is_visible()
            loc.first.wait_for(state="visible", timeout=wait or self.timeout_ms)
            return True
        except PlaywrightError:
            return False

    def check_typed_values(self, i):
        """If the page itself rejects something we typed, no repair can help: say which value it is."""
        for j, s in enumerate(self.steps[:i]):
            if s["action"] != "fill" or s.get("page", "page") != self.steps[i].get("page", "page"):
                continue
            try:
                loc = _locator(self.page(s), s["selector"])
                bad = loc.count() == 1 and loc.is_visible() and loc.evaluate(
                    "e => !!(e.validity && !e.validity.valid)", timeout=1000)
            except PlaywrightError:
                continue
            if bad:
                var = s["value"].get("var")
                raise B.Stop(f"the page rejected what was typed in step {j + 1}. " + (
                    f"Check the saved value {var} and set it again with: python set_secret.py {var}" if var
                    else "The recorded value is not valid there."))


def _report(name, ok, brain):
    n = len(brain.healed)
    bits = [f"{name}: {'succeeded' if ok else 'stopped for a person'}."]
    if n:
        bits.append(f"{n} exception{'s' * (n > 1)} healed ({', '.join(h['label'] for h in brain.healed)}).")
    bits.append(f"{brain.calls} model call{'s' * (brain.calls != 1)}.")
    if n:
        bits.append("Update waiting for approval.")
    return " ".join(bits)


def run_flow(flow_name: str, headless: bool = True, timeout_ms: int = 30000, gate=None) -> dict:
    flow_path = FLOWS_DIR / f"{flow_name}.json"
    if not flow_path.exists():
        return {"status": "not_found",
                "message": f"No flow named '{flow_name}' in {FLOWS_DIR}."}

    gate = gate or G.shared()
    if any(c["status"] == "waiting" and c["flow"] == flow_name for c in learning.all_items()):
        try:
            learning.sync(gate)                                # pick up answers given since the last run
        except (learning.InboxError, G.GateError):
            pass                                               # still waiting; the run says so
    flow = json.loads(flow_path.read_text(encoding="utf-8"))
    if flow.get("unsupported"):
        return {"status": "incomplete_recording", "unsupported": flow["unsupported"],
                "message": "This recording holds actions that cannot be replayed, so it was not run. Record it again without them."}

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=headless)
        context = browser.new_context(accept_downloads=True)
        run = Run(flow, context, timeout_ms)
        run.open("page")
        brain = B.Brain(run, gate)
        i = 0

        def result(status, **extra):
            out = {"status": status, "flow_name": flow_name, "downloaded_files": run.files, **extra}
            if brain.cards is not None:
                out.update(run_id=run.id, report=_report(flow_name, status == "success", brain), healed=brain.healed,
                           model_calls=brain.calls, model_cost_usd=round(brain.cost, 6))
            return out

        try:
            for i in range(len(run.steps)):
                try:
                    run.do(i)
                except StepFailed:
                    brain.recover(i)
            return result("success")

        except MissingSecretError as e:
            return {"status": "missing_secret", "message": str(e)}

        except Exception as e:
            shot = DOWNLOADS_DIR / f"{flow_name}_error.png"
            try:
                run.page(run.steps[i]).screenshot(path=str(shot))
            except Exception:
                shot = None
            if isinstance(e, B.Stop):
                run.dir.mkdir(parents=True, exist_ok=True)
                exc = B.unknown_packet(run, i, brain, e)
                return result("failed", message=f"Step {i + 1} ({cards.describe(run.steps[i])}) failed: {run.error_kind} "
                              f"Not repaired: {e}.", exception=exc, screenshot=str(shot) if shot else None)
            return result("failed", message=run.scrub(f"Step {i + 1}: {type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}")[:300],
                          screenshot=str(shot) if shot else None)

        finally:
            context.close()
            browser.close()
