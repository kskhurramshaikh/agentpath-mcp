"""Runs in the spAIne edge's Python, started by gate.py. Reads one JSON request
per line, answers one JSON line. Everything goes through SmartRouter, which
passes it through Sarhad first. Prints nothing else, and never the key."""
import importlib
import json
import os
import re
import sys
from functools import reduce
from pathlib import Path

out = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8")
os.dup2(sys.stderr.fileno(), 1)                       # stray prints must not mix with the answers
conf = json.loads(os.environ["AGENTPATH_GATE"])
os.environ.setdefault("CDC_DISABLE_PREWARM", "1")
sys.path.insert(0, conf["edge_dir"])


def make_router():
    from connect import load_key
    from smartrouter import SmartRouter
    mod, _, attr = conf["sarhad"].partition(":")
    sarhad = reduce(getattr, attr.split("."), importlib.import_module(mod))
    return SmartRouter(sarhad, load_key(*[Path(p) for p in conf.get("key_env_files", [])]),
                       budget_usd=float(conf.get("budget_usd", 1.0)))


REF = re.compile(r" ?\[ref=((?:f\d{1,3})?e\d{1,6})\]")


def mask_keeping_refs(router, text):
    """Sarhad takes AgentPath's own element numbers ([ref=e12]) for personal data. They are lifted out,
    everything else is masked, and they are put back on the same lines."""
    lines = text.split("\n")
    refs = [REF.findall(x) for x in lines]
    masked = router.sarhad("\n".join(REF.sub("", x) for x in lines)).split("\n")
    if len(masked) != len(lines):
        raise ValueError("masking changed the lines")
    return "\n".join(x + "".join(f" [ref={r}]" for r in rs) for x, rs in zip(masked, refs))


def ask(router, m):
    calls = []
    router.on_call = calls.append
    msgs = [{"role": "user", "content": [{"type": "text", "text": mask_keeping_refs(router, m["text"]), "_masked_at_source": True}]}]
    resp = router.call(meta={"handle": "agentpath"}, task="escalate" if m["escalate"] else "extract",
                       routing=conf.get("routing") or {}, system=m["system"], tools=[m["tool"]], messages=msgs)
    for b in resp.content:
        b = b if isinstance(b, dict) else b.model_dump()
        if b.get("type") == "tool_use" and b.get("name") == m["tool"]["name"]:
            return {"answer": b["input"], "call": {k: calls[-1][k] for k in ("model", "cost_usd")}}
    return {"answer": {}, "call": {k: calls[-1][k] for k in ("model", "cost_usd")}}


router = None
for line in sys.stdin:
    m = json.loads(line)
    try:
        router = router or make_router()
        ans = ask(router, m) if m["op"] == "ask" else {"texts": [router.sarhad(t) if t else t for t in m["texts"]]}
    except (Exception, SystemExit) as e:
        ans = {"error": f"the model gate refused: {type(e).__name__}"}   # type only: a message may quote the page
    out.write(json.dumps(ans) + "\n")
    out.flush()
