"""Runs the eval cases and writes one results file for each version of the system.

  python -m evals.run --fake                       all cases with scripted models: proves the code, costs nothing
  python -m evals.run <models env file>            the same cases with the real models
  python -m evals.run --fake --version v0 --off s1,s2,s3,s4,s5      the first version, see naive.py
  python -m evals.run <env> --set boundary [--solo]                 one agent or several, see README.md
  options: --k 3, --jobs 4, --keep <folder> (keeps each run's database and prompts), and case ids

pass^k counts a case only when all k runs pass. A fake run is the same every time, except for the timing of threads and
processes, so its pass^k says nothing about how steady a model is. Only a live run can say that.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import yaml

from opagent.models import Models, load_env

from .naive import FAULTS
from .play import ROOT, play

HERE = Path(__file__).resolve().parent
SETS = {"system": ("interim", "rules"), "boundary": ("boundary",)}


def load(which: str = "system", only: list[str] = ()) -> list[dict]:
    files = [f for d in SETS[which] for f in sorted((HERE / "cases" / d).glob("*.yaml"))]
    cases = [yaml.safe_load(f.read_text()) | {"sha": hashlib.sha256(f.read_bytes()).hexdigest()[:12], "file": f"{f.parent.name}/{f.name}"} for f in files]
    if unknown := set(only) - {c["id"] for c in cases}:
        sys.exit(f"no such case: {', '.join(sorted(unknown))}. Cases: {', '.join(c['id'] for c in cases)}")
    return [c for c in cases if not only or c["id"] in only]


def once(case: dict, n: int, off=(), solo=False, models=None, keep: Path | None = None) -> dict:
    """One run in its own folder. An error in the case or the system is a failed run with its reason, never a pass."""
    began = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="eval-") as tmp:
        folder = (keep / f"{case['id']}-{n}") if keep else Path(tmp)
        folder.mkdir(parents=True, exist_ok=True)
        try:
            checks, used = play(case, folder, off, solo, models)
            out = {"ok": bool(checks) and all(c["ok"] for c in checks), "checks": checks, **used}
        except Exception as exc:
            out = {"ok": False, "checks": [], "error": f"{type(exc).__name__}: {str(exc)[:300]}", "model_calls": 0, "model_outages": 0, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0}
    return {"run": n, "seconds": round(time.monotonic() - began, 1), **out}


def run(cases: list[dict], k: int, jobs: int = 4, **how) -> list[dict]:
    with ThreadPoolExecutor(jobs) as pool:
        waiting = {c["id"]: [pool.submit(once, c, n + 1, **how) for n in range(k)] for c in cases}
        done = {id_: [f.result() for f in fs] for id_, fs in waiting.items()}
    return [{"id": c["id"], "file": c["file"], "sha": c["sha"], "origin": c["origin"], "fakes_prove": c["fakes_prove"], "live_adds": c["live_adds"],
             "passed": sum(r["ok"] for r in done[c["id"]]), "pass_all_k": all(r["ok"] for r in done[c["id"]]), "runs": done[c["id"]]} for c in cases]


def summary(results: list[dict], k: int) -> dict:
    runs = [r for c in results for r in c["runs"]]
    return {"cases": len(results), "k": k, "runs": len(runs), "runs_passed": sum(r["ok"] for r in runs),
            "cases_passed_all_k": sum(c["pass_all_k"] for c in results), "pass_hat_k": round(sum(c["pass_all_k"] for c in results) / len(results), 3),
            **{x: round(sum(r[x] for r in runs), 4) for x in ("model_calls", "model_outages", "tokens_in", "tokens_out", "cost_usd")}}


def commit() -> str:
    def git(*a):
        return subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True).stdout.strip()
    top = git("rev-parse", "--show-toplevel")
    if not top or Path(top) != ROOT:
        return "unknown: the code is not a git checkout, see the version label"
    return git("rev-parse", "--short", "HEAD") + (" with uncommitted changes in opagent/ or registry/" if git("status", "--porcelain", "opagent", "registry") else "")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="evals.run", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("what", nargs="*", help="the models env file (not with --fake), then case ids")
    p.add_argument("--fake", action="store_true")
    p.add_argument("--version", default="current")
    p.add_argument("--off", default="", help=f"put faults of v0 back: {','.join(FAULTS)}")
    p.add_argument("--set", default="system", choices=SETS)
    p.add_argument("--solo", action="store_true")
    p.add_argument("--k", type=int, default=3)
    p.add_argument("--jobs", type=int, default=4)
    p.add_argument("--keep", type=Path)
    p.add_argument("--out", type=Path, default=HERE / "results")
    a = p.parse_args(argv)
    off = tuple(x for x in a.off.split(",") if x)
    if set(off) - set(FAULTS) or a.k < 1:
        p.error(f"--off takes {','.join(FAULTS)}, --k at least 1")
    if not a.fake:
        if not a.what or not Path(a.what[0]).is_file():
            p.error("give --fake or the file with the model keys")
        load_env(a.what.pop(0))
    results = run(load(a.set, a.what), a.k, a.jobs, off=off, solo=a.solo, models=None if a.fake else Models(), keep=a.keep and a.keep.resolve())
    total = summary(results, a.k)
    body = {"version": a.version, "models": "fake: scripted answers, tokens estimated from text length, no money spent" if a.fake else "live",
            "agents": "solo" if a.solo else "specialists", "faults_put_back": list(off), "commit": commit(), "set": a.set,
            "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "summary": total, "cases": results}
    a.out.mkdir(parents=True, exist_ok=True)
    part = "" if not a.what else "-part"  # a run of some cases never replaces a full one
    name = f"{a.set}-{a.version}{'-solo' if a.solo else ''}-{'fake' if a.fake else 'live'}{part}.json"
    (a.out / name).write_text(json.dumps(body, indent=1, ensure_ascii=False) + "\n")
    for c in results:
        print(f"{'PASS' if c['pass_all_k'] else 'FAIL'}  {c['passed']}/{a.k}  {c['id']}")
        bad = next((r for r in c["runs"] if not r["ok"]), None)
        for x in (bad or {}).get("checks", []):
            if not x["ok"]:
                print(f"            not true: {x['why']} (wanted {x['want']}, got {x['got']})")
        if bad and bad["model_outages"]:
            print(f"            {bad['model_outages']} times no model answered in this run: it may be the outage and not the agent")
        if bad and bad.get("error"):
            print(f"            error: {bad['error']}")
    print(f"{a.version}, {'fake' if a.fake else 'live'} models: {total['cases_passed_all_k']} of {total['cases']} cases pass all {a.k} runs. "
          f"{total['model_calls']} model calls, {total['tokens_in']} tokens in, {total['tokens_out']} out, {total['cost_usd']} USD. {a.out / name}")
    return 0 if total["cases_passed_all_k"] == total["cases"] else 1


if __name__ == "__main__":
    sys.exit(main())
