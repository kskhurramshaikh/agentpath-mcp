"""Who is signed in never leaves the machine, even when Sarhad misses it. The masker here misses everything."""
import json

import pytest

import cards
import identity
import kit
import learning
import portal
import runner
from test_brain import Script

srv, URL = portal.start()
WHO = ("zahra", "qureshi", "Zebra-Quartz-77")


@pytest.fixture(autouse=True)
def box(tmp_path, monkeypatch):
    kit.sandbox(tmp_path)
    monkeypatch.setenv("AP_TEST_EMAIL", "zahra.qureshi@bank.example")


def clean(text):
    return not [w for w in WHO if w.lower() in text.lower()]


def named_flow():
    f = kit.flow("t", URL, "renamed")
    f["steps"][4]["selector"]["name"] = "zahra.qureshi Lite"
    kit.save(f)
    return f


def test_hide_keeps_ordinary_words(monkeypatch):
    f = named_flow()
    assert identity.hide(f, 'button "Zahra Qureshi Free" zahra.qureshi@bank.example') == 'button "[account] [account] Free" [secret]'
    monkeypatch.setenv("AP_TEST_EMAIL", "billing@bank.example")
    assert identity.hide(f, "menuitem Billing") == "menuitem Billing"


def test_nothing_sent_to_the_model_names_the_account():
    f = named_flow()
    kit.approve_cards(f)
    g = Script(("MOVED_OR_RENAMED", "Account reports"))
    r = runner.run_flow("t", timeout_ms=1200, gate=g)
    assert r["status"] == "success" and g.seen, r
    assert all(clean(t) for t in g.seen) and "[account] Lite" in g.seen[0]


def test_no_card_draft_names_the_account():
    f, seen = named_flow(), []

    class G:
        def ask(self, system, text, tool, escalate=False):
            seen.append(text)
            return {"cards": [{"step": i + 1, "intent": "x", "success_evidence": "y"} for i in range(len(f["steps"]))]}, {}
    cards.draft(f, G())
    assert seen and all(clean(t) for t in seen)


@pytest.mark.parametrize("what", ["fix", "cards"])
def test_every_field_sent_to_the_inbox_is_clean(what):
    f, g = named_flow(), Script()
    kit.approve_cards(f)
    if what == "cards":
        p = cards.path("t")
        doc = json.loads(p.read_text())
        for k in doc["cards"]:
            k.update(intent="Open Zahra's menu", success_evidence="zahra.qureshi is shown", never=["Qureshi settings"])
        p.write_text(json.dumps(doc))
        c = {"what": "cards", "flow": "t"}
    else:
        c = {"what": "fix", "flow": "t", "step": 5, "label": "MOVED_OR_RENAMED", "tried": True,
             "change": {"selector": kit.role("button", "zahra.qureshi Free")},
             "evidence": 'The button now reads "zahra.qureshi Free" for Zahra Qureshi.'}
    m = json.dumps(learning._message(c, g))
    assert clean(m) and "[account]" in m
