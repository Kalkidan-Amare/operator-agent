"""How long each model takes for a short answer, 4 times each: python scripts/speed.py <file with the model keys>."""
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from opagent.models import SPECS, Models, load_env  # noqa: E402

load_env(sys.argv[1])
m = Models(rounds=1)
ask = [{"role": "system", "content": "Answer with one JSON object. " + "Rule: be brief. " * 400},
       {"role": "user", "content": 'Write {"thought": "<two sentences on why a sales mail should be short>", "actions": [], "done": true}'}]


def one(model):
    out = []
    for _ in range(4):
        began = time.time()
        try:
            r = m._once(model, ask, 0.2, 800)
            out.append(f"{time.time() - began:.1f}s/{r.tokens_out}t")
        except Exception as exc:
            out.append(f"{time.time() - began:.1f}s {type(exc).__name__} {str(exc)[:60]}")
    return model, out


with ThreadPoolExecutor(8) as p:
    for name, out in p.map(one, SPECS):
        print(name, out)
