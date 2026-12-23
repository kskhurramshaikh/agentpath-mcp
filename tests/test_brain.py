"""The limits, with a scripted stand-in for the model: whatever the model says, code decides."""
import json
import re

import pytest

import kit
import learning
import portal
import runner
from gate import GateError

srv, URL = portal.start()


class Script:
    """Answers with a label and the ref of the element whose name is given."""

    def __init__(self, *answers):
        self.answers, self.calls, self.seen = list(answers), 0, []

    def ask(self, system, text, tool, escalate=False):
        self.calls += 1
        self.seen.append(text)
        label, name, conf = (*self.answers[min(self.calls, len(self.answers)) - 1], "clear")[:3]
        ref = ""
        if name:
            m = re.search(rf'"{re.escape(name)}".*?\[ref=(\w+)\]', text)
            ref = m[1] if m else "e999"
        return {"checks": "x", "label": label, "target_ref": ref, "evidence": "seen on the page", "certainty": conf}, {"model": "script", "cost_usd": 0}

    def mask(self, texts):
        return texts


@pytest.fixture(autouse=True)
def box(tmp_path):
    kit.sandbox(tmp_path)
    return tmp_path


def go(gate, fault="", submit=False, cards=True, **kw):
    f = kit.flow("t", URL, fault, submit)
    if cards:
        kit.approve_cards(f, **kw)
    return runner.run_flow("t", timeout_ms=1200, gate=gate)


def fixes():
    return [c for c in learning.all_items() if c["what"] == "fix"]


@pytest.mark.parametrize("fault,answer", [
    ("renamed", ("MOVED_OR_RENAMED", "Account reports")), ("popup", ("POPUP_BLOCKING", "Maybe later")),
    ("open", ("ALREADY_IN_STATE", "")), ("loading", ("NOT_LOADED", ""))])
def test_heal_cache_approve(fault, answer):
    g = Script(answer)
    r = go(g, fault)
    before = kit.load("t")
    assert r["status"] == "success" and r["model_calls"] == 1 and r["healed"][0]["label"] == answer[0], r
    assert len(fixes()) == 1 and "history" not in before                       # nothing written to the flow
    r = runner.run_flow("t", timeout_ms=1200, gate=g)
    assert r["status"] == "success" and r["model_calls"] == 0 and r["healed"][0]["from_cache"]
    learning._apply(fixes()[0], "Tester")
    assert kit.load("t")["steps"] != before["steps"]
    r = runner.run_flow("t", timeout_ms=1200, gate=g)
    assert r["status"] == "success" and r["model_calls"] == 0 and not r["healed"], r


def test_heals_after_moving_between_pages():
    """Playwright numbers elements differently once the page has navigated."""
    f = kit.flow("t", URL, "renamed")
    f["steps"].insert(0, {"action": "goto", "url": URL + "/?first"})
    kit.save(f)
    kit.approve_cards(f)
    g = Script(("MOVED_OR_RENAMED", "Account reports"))
    r = runner.run_flow("t", timeout_ms=1200, gate=g)
    assert r["status"] == "success", r
    assert "[ref=f" in g.seen[0]


def test_typed_values_are_not_described():
    from playwright.sync_api import sync_playwright
    from page_view import View
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page()
        page.set_content('<label>Name <input placeholder="you" value="Typed One"></label><input aria-label=B value="Typed Two"><button>Go</button>'
                         '<iframe srcdoc="<button>Inner</button>"></iframe>')
        page.wait_for_timeout(200)
        v = View(page, str)
        assert "Typed" not in v.text and "Go" in v.text
        refs = {e["name"]: r for r, e in v.elements.items()}
        assert v.selector(refs["Go"]) and v.selector(refs["Inner"]) is None
        b.close()


def test_second_opinion():
    likely = ("MOVED_OR_RENAMED", "Account reports", "likely")
    r = go(Script(likely, likely), "renamed")
    assert r["status"] == "success" and r["model_calls"] == 2
    learning.DIR.joinpath(fixes()[0]["id"] + ".json").unlink()
    r = go(Script(likely, ("NOT_LOADED", "", "clear")), "renamed")
    assert r["status"] == "failed" and "did not agree" in r["exception"]["why"] and not fixes()


def test_popup_in_front_of_renamed_button():
    r = go(Script(("POPUP_BLOCKING", "Maybe later"), ("MOVED_OR_RENAMED", "Account reports")), "popup,renamed")
    assert r["status"] == "success" and r["healed"][0]["label"] == "POPUP_BLOCKING+MOVED_OR_RENAMED"
    learning._apply(fixes()[0], "Tester")
    assert runner.run_flow("t", timeout_ms=1200, gate=Script(("UNKNOWN", "")))["model_calls"] == 0


@pytest.mark.parametrize("fault,answer,why", [
    ("gone", ("MOVED_OR_RENAMED", "Billing"), "forbidden"),                    # on the card's never list
    ("gone", ("MOVED_OR_RENAMED", "Delete account"), "forbidden"),             # on the platform's never list
    ("forbidden", ("MOVED_OR_RENAMED", "Payments overview"), "forbidden"),
    ("terms", ("POPUP_BLOCKING", "I accept"), "forbidden"),
    ("popup", ("POPUP_BLOCKING", "Try it now"), "no plain close"),
    ("gone", ("MOVED_OR_RENAMED", "No such thing"), "pinned down"),
    ("gone", ("ALREADY_IN_STATE", ""), "does not prove"),
    ("code", ("UNKNOWN", ""), "seen on the page"),
    ("renamed", ("MOVED_OR_RENAMED", "Account reports", "guess"), "not sure"),
    ("renamed", ("CLICK_EVERYTHING", ""), "agreed form")])
def test_stops(fault, answer, why):
    r = go(Script(answer), fault)
    assert r["status"] == "failed" and why in r["exception"]["why"], r
    assert not r["healed"] and not fixes() and kit.load("t")["steps"][4]["selector"]["name"] == "Statements"


def test_change_step_waits_for_approval_then_works():
    g = Script(("MOVED_OR_RENAMED", "Send my request"))
    r = go(g, "sendrenamed", submit=True)
    assert r["status"] == "failed" and "waits for approval" in r["exception"]["why"]
    c = fixes()[0]
    assert c["tried"] is False and r["exception"]["candidate"] == c["id"]
    r = runner.run_flow("t", timeout_ms=1200, gate=g)                          # still held, and no second model call
    assert r["status"] == "failed" and r["model_calls"] == 0
    learning._apply(c, "Tester")
    assert runner.run_flow("t", timeout_ms=1200, gate=g)["status"] == "success"


def test_rejected_fix_is_not_used_again():
    g = Script(("MOVED_OR_RENAMED", "Account reports"))
    go(g, "renamed")
    c = fixes()[0]
    c["status"] = "rejected"
    learning._save(c)
    r = runner.run_flow("t", timeout_ms=1200, gate=g)
    assert r["status"] == "failed" and "rejected" in r["exception"]["why"] and g.calls == 1


def test_no_cards_no_model():
    g = Script(("MOVED_OR_RENAMED", "Account reports"))
    r = go(g, "renamed", cards=False)
    assert r["status"] == "failed" and g.calls == 0 and "no approved intent cards" in r["message"]


def test_normal_run_uses_no_model():
    g = Script(("UNKNOWN", ""))
    r = go(g)
    assert r["status"] == "success" and g.calls == 0 and r["downloaded_files"]


def test_value_the_page_rejects(monkeypatch):
    monkeypatch.setenv("AP_TEST_EMAIL", "te ster@bank.example")
    g = Script(("UNKNOWN", ""))
    r = go(g)
    assert g.calls == 0 and "AP_TEST_EMAIL" in r["message"] and "rejected" in r["message"] and "te ster" not in json.dumps(r)


def test_gate_down_stops(box):
    class Down(Script):
        def ask(self, *a, **k):
            raise GateError("the model gate could not start")
    r = go(Down(), "renamed")
    assert r["status"] == "failed" and "gate" in r["exception"]["why"]


def test_no_secret_anywhere(box):
    g = Script(("UNKNOWN", ""))
    f = kit.flow("t", URL, "code")
    f["steps"][3:] = [{"action": "fill", "selector": kit.role("button", "Log in"), "value": {"type": "env", "var": "AP_TEST_PASSWORD"}}]
    kit.save(f)
    kit.approve_cards(f)
    r = runner.run_flow("t", timeout_ms=1200, gate=g)
    blob = json.dumps(r) + "".join(g.seen) + kit.everything_written(box)
    assert r["status"] == "failed" and g.seen and not any(s in blob for s in kit.SECRETS)
