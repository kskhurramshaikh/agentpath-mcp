"""Local settings (agentpath.config.json, never committed). See agentpath.config.example.json.
Holds paths and limits only: no key, password or token ever goes in it."""
import json
import os
from pathlib import Path

BASE = Path(__file__).resolve().parent


def load() -> dict:
    p = Path(os.environ.get("AGENTPATH_CONFIG") or BASE / "agentpath.config.json")
    return json.loads(p.read_text(encoding="utf-8-sig")) if p.exists() else {}
