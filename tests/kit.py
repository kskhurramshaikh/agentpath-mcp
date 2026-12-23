"""Shared by the tests: a private copy of AgentPath's folders, a recorded flow on the test portal, approved cards."""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
import cards  # noqa: E402
import learning  # noqa: E402
import runner  # noqa: E402

os.environ["AP_TEST_EMAIL"] = "tester@bank.example"
os.environ["AP_TEST_PASSWORD"] = "Zebra-Quartz-77"
SECRETS = (os.environ["AP_TEST_EMAIL"], os.environ["AP_TEST_PASSWORD"])


def _offline(path, payload=None):
    """Tests must never reach a real Learning inbox, even on a machine that is connected to one."""
    raise learning.InboxError("tests do not use the Learning inbox")


learning._api = _offline                                       # at import, so no test can forget it


def sandbox(tmp: Path):
    for name in ("flows", "downloads", "runs", "learning"):
        (tmp / name).mkdir(exist_ok=True)
    runner.FLOWS_DIR = cards.FLOWS_DIR = tmp / "flows"
    runner.DOWNLOADS_DIR, runner.RUNS_DIR, learning.DIR = tmp / "downloads", tmp / "runs", tmp / "learning"


def role(r, n):
    return {"kind": "role", "role": r, "name": n}


def flow(name, url, fault="", submit=False):
    steps = [{"action": "goto", "url": f"{url}/?fault={fault}"},
             {"action": "fill", "selector": role("textbox", "Email"), "value": {"type": "env", "var": "AP_TEST_EMAIL"}},
             {"action": "fill", "selector": role("textbox", "Password"), "value": {"type": "env", "var": "AP_TEST_PASSWORD"}},
             {"action": "click", "selector": role("button", "Log in")},
             {"action": "click", "selector": role("button", "Statements")},
             {"action": "click", "selector": role("menuitem", "June 2026")},
             {"action": "click", "selector": role("button", "Submit request")} if submit
             else {"action": "download", "selector": role("button", "Download statement")}]
    f = {"name": name, "start_url": url, "created_at": "test", "secret_env_vars": [], "steps": steps}
    save(f)
    return f


def save(f):
    (cards.FLOWS_DIR / f"{f['name']}.json").write_text(json.dumps(f, indent=2), encoding="utf-8")


def load(name):
    return json.loads((cards.FLOWS_DIR / f"{name}.json").read_text(encoding="utf-8"))


INTENT = {4: ("Sign in", "The account home page is shown"), 5: ("Open the list of statements", "The list of statement months is shown"),
          6: ("Choose the June 2026 statement", "The download control for June is shown"), 7: ("Finish", "It is done")}


def approve_cards(f, never=("billing", "settings")):
    out = []
    for i, s in enumerate(f["steps"]):
        intent, ev = INTENT.get(i + 1, ("Go to the sign-in page and enter the details", "The field is filled"))
        c = {"step": i + 1, "action": cards.describe(s), "intent": intent, "success_evidence": ev,
             "check": cards.evidence_check(f["steps"], i), "allowed": sorted(cards.FAMILY), "never": list(never), "changes_data": False}
        out.append({**c, "changes_data": cards.changes_data(s, c)})
    cards.path(f["name"]).write_text(json.dumps({"flow": f["name"], "flow_hash": cards.flow_hash(f), "status": "approved", "cards": out}))


def everything_written(tmp: Path) -> str:
    return "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in tmp.rglob("*.json"))
