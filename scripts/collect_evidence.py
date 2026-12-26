"""Copies the harness files our claims cite, at a fixed commit, and writes a short summary of the two graded runs.

Run: python scripts/collect_evidence.py <path to the Week 2 harness repo> <commit>
The raw debriefs are git-ignored in that repo, so only the figures we quote are kept, with its hash.
"""
import hashlib
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

FILES = ["tests/test_auth.py", "tests/test_direct.py", "tests/test_direct_money.py", "tests/test_model_fallback.py",
         "CLAIMS.md", "RESULTS.md", "RELEASES.md", "releases.jsonl"]
OUT = Path(__file__).resolve().parent.parent / "evidence" / "delivery-harness"


def main(repo: Path, commit: str) -> None:
    full = subprocess.check_output(["git", "-C", str(repo), "rev-parse", commit], text=True).strip()
    for name in FILES:
        body = subprocess.check_output(["git", "-C", str(repo), "show", f"{full}:{name}"])
        path = OUT / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    for source, name in (("var/run-larkspur1-debrief.json", "earlier-run-summary.json"), ("var/run-larkspur2-debrief.json", "graded-run-summary.json")):
        raw = (repo / source).read_bytes()
        grade = json.loads(raw)["grade"]
        phases = [{"phase": p["phase"], "axes": p["axes"], "misses": p["misses"]} for p in grade["phases"]]
        (OUT / name).write_text(json.dumps(
            {"run_id": grade["run_id"], "composite": grade["composite"], "axes": grade["axes"], "phases": phases,
             "source": f"{source} (not in git)", "sha256": hashlib.sha256(raw).hexdigest()}, indent=1))
    rel = [json.loads(x) for x in (OUT / "releases.jsonl").read_text().splitlines() if x.strip()]
    count = Counter(f"{r['kind']}, {'local practice' if r['run_id'].startswith('run-') else 'Sim Hours'}" for r in rel)
    (OUT / "release-counts.json").write_text(json.dumps({"from": "releases.jsonl", "counts": dict(count)}, indent=1))
    (OUT / "SOURCE.md").write_text(f"Copied from the Week 2 delivery harness, commit `{full}`, "
                                   "by `scripts/collect_evidence.py`. Do not edit here.\n")
    print(full, dict(count))


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), sys.argv[2])
