"""
The only way anything from a page can reach a model.

AgentPath holds no model key. It hands text to a separate worker process that
runs in the spAIne edge's own environment, where Sarhad masks the text and
SmartRouter (the only holder of the key) picks the model and makes the call.
If the worker, Sarhad or SmartRouter is unavailable the answer is an error,
never an unmasked call: the caller then stops for a person.
Text only: screenshots are never sent.
"""
import atexit
import json
import os
import subprocess
import threading
from pathlib import Path

import settings


class GateError(Exception):
    pass


class Gate:
    def __init__(self, conf: dict | None = None):
        self.conf = conf if conf is not None else settings.load().get("gate") or {}
        self._p, self._lock = None, threading.Lock()

    def _start(self):
        if not self.conf:
            raise GateError("the model gate is not set up on this machine (agentpath.config.json)")
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "AGENTPATH_GATE": json.dumps(self.conf)}
        self._p = subprocess.Popen(
            [self.conf["python"], str(Path(__file__).with_name("gate_worker.py"))],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=env, cwd=self.conf["edge_dir"], encoding="utf-8",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        atexit.register(self.close)

    def _ask(self, msg: dict) -> dict:
        with self._lock:
            try:
                if self._p is None or self._p.poll() is not None:
                    self._start()
                self._p.stdin.write(json.dumps(msg) + "\n")
                self._p.stdin.flush()
                line = self._p.stdout.readline()
            except (OSError, KeyError) as e:
                raise GateError(f"the model gate could not start ({type(e).__name__})") from None
        if not line:
            raise GateError("the model gate stopped before answering")
        out = json.loads(line)
        if out.get("error"):
            raise GateError(out["error"])
        return out

    def ask(self, system: str, text: str, tool: dict, escalate: bool = False) -> tuple[dict, dict]:
        """-> (the model's structured answer, {"model", "cost_usd"}). One model call."""
        out = self._ask({"op": "ask", "system": system, "text": text, "tool": tool, "escalate": escalate})
        return out["answer"], out["call"]

    def mask(self, texts: list[str]) -> list[str]:
        """Sarhad only, no model: for text that goes to the Learning inbox."""
        return self._ask({"op": "mask", "texts": texts})["texts"]

    def close(self):
        if self._p and self._p.poll() is None:
            self._p.stdin.close()
            try:
                self._p.wait(5)
            except subprocess.TimeoutExpired:
                self._p.kill()


_shared = None


def shared() -> Gate:
    global _shared
    if _shared is None:
        _shared = Gate()
    return _shared
