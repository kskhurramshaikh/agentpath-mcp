"""
Fixes and cards waiting for a person, and what happens after they answer.

A fix found during a run is written here as a candidate, never into the flow.
It goes to the spAIne Learning inbox with its text masked by Sarhad;
screenshots stay on this machine. Only an answer read back from the inbox
approves anything: no AgentPath tool can approve its own work.
"""
import hashlib
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import cards
import identity
import settings
import vault

BASE = Path(__file__).resolve().parent
DIR = BASE / "learning"


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _hash(o) -> str:
    return hashlib.sha256(json.dumps(o, sort_keys=True).encode()).hexdigest()[:16]


def _save(c):
    DIR.mkdir(exist_ok=True)
    (DIR / f"{c['id']}.json").write_text(json.dumps(c, indent=2), encoding="utf-8")


def all_items() -> list:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(DIR.glob("*.json"))] if DIR.exists() else []


def for_step(flow: dict, i: int) -> list:
    h = _hash(flow["steps"][i])
    return [c for c in all_items() if c["what"] == "fix" and c["flow"] == flow["name"] and c["step"] == i + 1
            and c["step_hash"] == h and c["status"] in ("waiting", "rejected")]


def add_fix(flow, i, label, change, evidence, tried: bool) -> dict:
    """change: the fields the step gains, e.g. {"selector": {...}}. The same fix is stored once."""
    base = {"what": "fix", "flow": flow["name"], "step": i + 1, "step_hash": _hash(flow["steps"][i]),
            "label": label, "change": change}
    cid = "fix-" + _hash(base)
    old = next((c for c in all_items() if c["id"] == cid), None)
    if old:
        if tried and not old["tried"]:
            old["tried"] = True
            _save(old)
        return old
    c = {"id": cid, **base, "evidence": evidence, "tried": tried, "status": "waiting", "sent": False, "created_at": _now()}
    _save(c)
    return c


def add_cards(doc: dict) -> dict:
    c = {"id": "cards-" + _hash(doc["cards"]), "what": "cards", "flow": doc["flow"], "flow_hash": doc["flow_hash"],
         "status": "waiting", "sent": False, "created_at": _now()}
    _save(c)
    return c


def apply_fix(step: dict, label: str, change: dict) -> dict:
    new = {**step, **{k: v for k, v in change.items() if k != "dismiss_first"}}
    if "dismiss_first" in change:
        new["dismiss_first"] = step.get("dismiss_first", []) + change["dismiss_first"]
    return new


# ------------------------------------------------------------ the inbox
class InboxError(Exception):
    pass


def _api(path, payload=None):
    conf = settings.load().get("inbox") or {}
    token = vault.get_secret(conf["token_name"]) if conf.get("token_name") else None
    if not conf.get("url") or not token:
        raise InboxError("the Learning inbox is not connected on this machine")
    req = urllib.request.Request(conf["url"].rstrip("/") + path, method="GET" if payload is None else "POST",
                                 data=None if payload is None else json.dumps(payload).encode(),
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise InboxError(f"the Learning inbox refused the request ({e.code})") from None
    except (OSError, ValueError):
        raise InboxError("the Learning inbox could not be reached") from None


def _sel_text(step):
    extra = []
    if step.get("dismiss_first"):
        extra.append("first close " + ", ".join(f"\"{s['name']}\"" for s in step["dismiss_first"]) + " if it is showing")
    if step.get("skip_if_done"):
        extra.append("skip if already done")
    if step.get("wait_ms"):
        extra.append(f"wait up to {step['wait_ms'] // 1000} s")
    return cards.describe(step) + (" (" + "; ".join(extra) + ")" if extra else "")


def _message(c: dict, gate) -> dict:
    flow = json.loads((cards.FLOWS_DIR / f"{c['flow']}.json").read_text(encoding="utf-8"))
    if c["what"] == "cards":
        doc = json.loads(cards.path(c["flow"]).read_text(encoding="utf-8"))
        rows = [[f"{k['step']}. {k['action']}", k["intent"], k["success_evidence"], ", ".join(k["never"]),
                 "yes" if k["changes_data"] else "no"] for k in doc["cards"]]
        flat = gate.mask([identity.hide(flow, x) for r in rows for x in r])
        return {"title": f"{c['flow']}: intent cards for {len(rows)} steps",
                "body": "Repairs may only happen within these cards. Nothing is repaired until you approve them.",
                "data": {"type": "cards", "columns": ["Step", "What it is for", "Proof it worked", "Never touch", "Changes data"],
                         "rows": [flat[i:i + 5] for i in range(0, len(flat), 5)]}}
    step = flow["steps"][c["step"] - 1]
    old, new, ev = gate.mask([identity.hide(flow, x) for x in
                              (_sel_text(step), _sel_text(apply_fix(step, c["label"], c["change"])), c["evidence"])])
    return {"title": f"{c['flow']}: step {c['step']} needs an update",
            "body": ("This fix was used in a run and the result was checked." if c["tried"]
                     else "This fix has not been tried: the step submits or changes data, or its result cannot be proven, so the run stopped for you."),
            "data": {"type": "fix", "label": c["label"], "old": old, "new": new, "evidence": ev}}


def sync(gate) -> dict:
    """Send what is waiting, read the answers, apply approvals. Safe to call any time."""
    out = {"sent": 0, "applied": [], "rejected": [], "expired": [], "waiting": 0}
    for c in [c for c in all_items() if c["status"] == "waiting"]:
        if _stale(c):
            c["status"] = "expired"
            _save(c)
            out["expired"].append(c["id"])
            continue
        if not c["sent"]:
            _api("/edge/learning", {"ref": c["id"], **_message(c, gate)})
            c["sent"] = True
            _save(c)
            out["sent"] += 1
        a = _api("/edge/learning?ref=" + urllib.parse.quote(c["id"]))
        if a.get("answer") == "approve":
            _apply(c, a.get("answered_by", ""))
            out["applied"].append(c["id"])
        elif a.get("answer") == "reject":
            c.update(status="rejected", answered_by=a.get("answered_by", ""))
            _save(c)
            out["rejected"].append(c["id"])
        else:
            out["waiting"] += 1
    return out


def _stale(c) -> bool:
    """The flow changed after the item was made, so an approval would be for something else."""
    p = cards.FLOWS_DIR / f"{c['flow']}.json"
    if not p.exists():
        return True
    flow = json.loads(p.read_text(encoding="utf-8"))
    if c["what"] == "cards":
        d = json.loads(cards.path(c["flow"]).read_text(encoding="utf-8")) if cards.path(c["flow"]).exists() else {}
        return c["flow_hash"] != cards.flow_hash(flow) or "cards-" + _hash(d.get("cards")) != c["id"]
    return len(flow["steps"]) < c["step"] or _hash(flow["steps"][c["step"] - 1]) != c["step_hash"]


def _apply(c, who):
    p = cards.FLOWS_DIR / f"{c['flow']}.json"
    cp = cards.path(c["flow"])
    doc = json.loads(cp.read_text(encoding="utf-8")) if cp.exists() else None
    if c["what"] == "cards":
        doc.update(status="approved", approved_by=who, approved_at=_now())
    else:
        flow = json.loads(p.read_text(encoding="utf-8"))
        before = cards.flow_hash(flow)
        i = c["step"] - 1
        old = flow["steps"][i]
        flow["steps"][i] = apply_fix(old, c["label"], c["change"])
        flow.setdefault("history", []).append({"at": _now(), "by": who, "fix": c["id"], "label": c["label"], "step": c["step"], "was": old})
        p.write_text(json.dumps(flow, indent=2), encoding="utf-8")
        if doc and doc["flow_hash"] == before:                 # same steps, one approved change: the cards still hold
            doc["flow_hash"] = cards.flow_hash(flow)
            doc["cards"][i]["action"] = cards.describe(flow["steps"][i])
    if doc:
        cp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    c.update(status="applied", answered_by=who, applied_at=_now())
    _save(c)
