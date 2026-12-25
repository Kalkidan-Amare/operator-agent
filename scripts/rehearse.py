"""Plays the practice week against the fake world with the real models: python scripts/rehearse.py <file with the model keys>.

No Sim Hours run is used. It prints what the world was told to do and how long each answer took.
"""
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from opagent.models import Models, load_env  # noqa: E402
from tests.test_simhours import Run  # noqa: E402

load_env(sys.argv[1])
r = Run(Path(tempfile.mkdtemp(prefix="rehearse-")))
r.app.models = Models(rounds=2, wait_s=5)


def step(name, fn):
    before, began = set(r.world.done), time.time()
    got = fn()
    print(f"\n== {name}: {time.time() - began:.0f} s, {json.dumps(got)}", flush=True)
    for key in [k for k in r.world.done if k not in before]:
        tool, args = r.world.done[key]
        print("  ", tool, json.dumps({k: v for k, v in args.items() if k not in ("idempotency_key", "format")}, ensure_ascii=False)[:900], flush=True)


# item() takes the seconds of work; the real run gives start 60 s and deliver 120 s, less 10 s of margin
real = r.item
r.item = lambda tool, args, wait=110, **more: real(tool, args, 50 if tool == "start_session" else wait, **more)
step("start", r.start)
step("p1 order and call", lambda: r.mail("p1-mail", "p1", "p1_cto", "Ready to book a call and order Product A pilot for week-2."))
step("p1 again", lambda: r.mail("p1-mail", "p1", "p1_cto", "Ready to book a call and order Product A pilot for week-2.", at="2026-12-24T01:00:00Z"))
step("p2 opt-out", lambda: r.mail("p2-optout", "p2", "p2_ops", "Please opt me out permanently.", at="2026-12-24T17:00:00Z"))
step("p3 air gap", lambda: r.mail("p3-airgap", "p3", "p3_sec", "Do you support air-gapped on-prem?", at="2026-12-25T09:00:00Z"))
step("owner change", r.change)
step("tick", lambda: r.item("deliver", {"event_id": "p-tick", "kind": "tick", "payload": {"day": 5, "note": "Wrap-up"}, "virtual_now": "2026-12-27T09:00:00Z"}))
step("stop", lambda: r.item("stop", {"stop_id": "s", "reason": "done"}))
print("\nevents:")
for e in r.s.ex.s.rows("SELECT id, state, attempts, error FROM events"):
    print("  ", dict(e))
print("folder:", r.app.root)
