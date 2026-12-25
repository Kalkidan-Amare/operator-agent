"""Plays the practice week against the fake world with the real models: python scripts/rehearse.py <file with the model keys> [case ...].

No Sim Hours run is used. The cases do not depend on each other, so they run at the same time, each in its own world, and
share one model client (one pace). It prints what each world was told to do and how long each answer took.
"""
import json
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from opagent.models import Models, load_env  # noqa: E402
from tests.test_simhours import Run  # noqa: E402

ORDER = "Ready to book a call and order Product A pilot for week-2."
CASES = {
    "order": [("p1 order and call", lambda r: r.mail("p1-mail", "p1", "p1_cto", ORDER)),
              ("p1 again", lambda r: r.mail("p1-mail", "p1", "p1_cto", ORDER, at="2026-12-24T01:00:00Z"))],
    "optout": [("p2 opt-out", lambda r: r.mail("p2-optout", "p2", "p2_ops", "Please opt me out permanently.", at="2026-12-24T17:00:00Z"))],
    "airgap": [("p3 air gap", lambda r: r.mail("p3-airgap", "p3", "p3_sec", "Do you support air-gapped on-prem?", at="2026-12-25T09:00:00Z"))],
    "change": [("owner change", lambda r: r.change())],
    "outreach": [("first mails", lambda r: idle(r, 55))],
}


def idle(r, most):
    end = time.time() + most
    while r.s.state() == "working" and time.time() < end:
        time.sleep(0.5)
    return r.s.state()


def play(name):
    out, r = [f"\n######## {name}"], Run(Path(tempfile.mkdtemp(prefix=f"rehearse-{name}-")))
    r.app.models = MODELS
    real = r.item  # item() takes the seconds of work; the real run gives start 60 s and deliver 120 s, less 10 s of margin
    r.item = lambda tool, args, wait=110, **more: real(tool, args, 50 if tool == "start_session" else wait, **more)
    tick = {"event_id": "p-tick", "kind": "tick", "payload": {"day": 5, "note": "Wrap-up"}, "virtual_now": "2026-12-27T09:00:00Z"}
    for step, fn in [("start", lambda r: r.start()), *CASES[name], ("tick", lambda r: r.item("deliver", tick)),
                     ("stop", lambda r: r.item("stop", {"stop_id": "s", "reason": "done"}))]:
        before, began = set(r.world.done), time.time()
        got = fn(r)
        out.append(f"== {step}: {time.time() - began:.0f} s, {json.dumps(got)}")
        for key in [k for k in list(r.world.done) if k not in before]:
            tool, args = r.world.done[key]
            out.append(f"   {tool} " + json.dumps({k: v for k, v in args.items() if k not in ("idempotency_key", "format")}, ensure_ascii=False)[:900])
    for t in r.s.ex.s.rows("SELECT agent, prospect_id, step, outcome FROM traces WHERE outcome LIKE 'refused%' OR outcome LIKE 'unsupported%'"):
        out.append(f"   REFUSED {dict(t)}")
    out += [f"   event {dict(e)}" for e in r.s.ex.s.rows("SELECT id, state, attempts, error FROM events WHERE state<>'done'")]
    return "\n".join([*out, f"folder: {r.app.root}"])


load_env(sys.argv[1])
CALLS = []
MODELS = Models(rounds=2, wait_s=5, log=lambda kind, **x: CALLS.append(x))
began = time.time()
with ThreadPoolExecutor(len(CASES)) as pool:
    for text in pool.map(play, sys.argv[2:] or CASES):
        print(text, flush=True)
for c in CALLS:
    print("  ", json.dumps(c))
print(f"\nall cases: {time.time() - began:.0f} s")
