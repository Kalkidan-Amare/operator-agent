"""Plays Sim Hours runs: python -m opagent.play <file with the model keys>. Runs until it is stopped."""
import json
import sys

from .models import Models, load_env
from .relay import Log, Relay
from .simhours import ROOT, App

RELAY = "https://simhours.10academy.org/api/mcp/relay"

if __name__ == "__main__":
    load_env(sys.argv[1])
    var = ROOT / "var"
    log = Log(var / "play.jsonl")
    app = App(var / "runs", log, Models(rounds=2, wait_s=5, log=log), json.loads((ROOT / "opagent" / "shapes.json").read_text()))
    Relay(RELAY, (var / "relay.key").read_text().strip(), app.handle, log).loop()
