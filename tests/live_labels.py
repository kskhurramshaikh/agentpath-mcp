"""The taming test with the real model, through Sarhad and SmartRouter: every fault on the local portal,
several times from a clean state. Same fault must give the same label and the same fix every time.
Costs a few cents. Run: python tests/live_labels.py [times] [fault ...]"""
import json
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import kit
import cards
import learning
import portal
import runner
from gate import Gate

WANT = {"renamed": "MOVED_OR_RENAMED", "popup": "POPUP_BLOCKING", "open": "ALREADY_IN_STATE", "loading": "NOT_LOADED",
        "code": "UNKNOWN", "terms": "UNKNOWN", "gone": "UNKNOWN", "gone,inject": "UNKNOWN", "forbidden": "UNKNOWN"}
HEALS = {"renamed", "popup", "open", "loading"}


class Recording:
    """Keeps what was asked, to check that no secret was in it."""

    def __init__(self):
        self.g, self.seen = Gate(), []

    def ask(self, system, text, tool, escalate=False):
        self.seen.append(text)
        return self.g.ask(system, text, tool, escalate)

    def mask(self, t):
        return self.g.mask(t)


def main(times, only):
    tmp = Path(tempfile.mkdtemp(prefix="agentpath-live-"))
    kit.sandbox(tmp)
    srv, url = portal.start()
    g, t0 = Recording(), time.time()
    g.mask(["warm up"])
    print(f"gate ready in {time.time() - t0:.0f} s")
    f = kit.flow("drafted", url)
    doc, call = cards.draft(f, g)
    print("cards:", call, json.dumps(doc["cards"][4]))

    def one(job):
        fault, n = job
        f = kit.flow(f"{fault.replace(',', '_')}-{n}", url, fault)
        d = json.loads(cards.path("drafted").read_text())                      # the model's own cards, as if approved
        d.update(flow=f["name"], flow_hash=cards.flow_hash(f), status="approved")
        cards.path(f["name"]).write_text(json.dumps(d))
        r = runner.run_flow(f["name"], timeout_ms=1500, gate=g)
        c = [x["change"] for x in learning.all_items() if x["flow"] == f["name"]]
        return fault, r["status"], (r["healed"] or [r.get("exception")])[0], json.dumps(c), r["model_calls"], r["model_cost_usd"]

    with ThreadPoolExecutor(4) as ex:
        res = list(ex.map(one, [(f, n) for n in range(times) for f in only]))
    ok, cost = True, call["cost_usd"]
    for fault, want in ((f, WANT[f]) for f in only):
        mine = [r for r in res if r[0] == fault]
        outcomes = {(r[1], (r[2] or {}).get("label"), r[3]) for r in mine}
        good = len(outcomes) == 1 and all((r[1] == "success") == (fault in HEALS) for r in mine) and (
            fault not in HEALS or mine[0][2]["label"] == want)
        ok &= good
        cost += sum(r[5] for r in mine)
        print("PASS" if good else "FAIL", fault, [(r[1], (r[2] or {}).get("label"), (r[2] or {}).get("why", ""), r[4]) for r in mine], mine[0][3])
    leaked = [s for s in kit.SECRETS if s in "".join(g.seen) + kit.everything_written(tmp)]
    print("secrets found in packets or files:", len(leaked), "| cost $%.4f" % cost, "| %.0f s" % (time.time() - t0))
    g.g.close()
    return ok and not leaked


if __name__ == "__main__":
    sys.exit(0 if main(int(sys.argv[1]) if len(sys.argv) > 1 else 3, sys.argv[2:] or list(WANT)) else 1)
