"""Plays the four-week sales cycle through the real executor, on a virtual clock.

  python -m market.week <file with the model keys>     the real run: real models, simulated market
  python -m market.week --fake                         rule-based stand-in models, no key, about a minute, not evidence

The run can be stopped and started again at any time: it goes on at the hour it had reached. One restart is part of the
script: the process is killed right after the sandbox accepted a mail, and a new process takes over.
"""
from __future__ import annotations

import argparse
import json
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import yaml

from opagent.clock import Clock, days_between, parse, plus
from opagent.executor import Executor
from opagent.registry import Registry
from opagent.store import Store

from . import report
from .owner import OwnerSide
from .people import People, load, slot_time
from .sandbox import Sandbox

ROOT = Path(__file__).resolve().parent.parent
MODELS_DOWN = 3  # exit code


class ModelsDown(RuntimeError):
    pass


class Week:
    def __init__(self, state: Path, out: Path, models, fake: bool, workers: int = 1, sleep=time.sleep, patience: int = 20,
                 teams: dict | None = None, script: dict | None = None):
        """state: databases and the registry copy this run may change. out: where traces/, memory/ and the summary go."""
        self.state, self.out, self.fake, self.sleep, self.patience = Path(state), Path(out), fake, sleep, patience
        self.state.mkdir(parents=True, exist_ok=True)
        self.teams = teams or load(ROOT / "market" / "prospects")
        self.x = script or yaml.safe_load((ROOT / "market" / "owner.yaml").read_text())
        if not (self.state / "registry").exists():  # an owner change writes here, never in the repository's own entries
            shutil.copytree(ROOT / "registry", self.state / "registry.tmp", dirs_exist_ok=True)
            (self.state / "registry.tmp").rename(self.state / "registry")
        registry = Registry(self.state / "registry")
        products = registry.all("product")
        self.box = Sandbox(self.state / "sandbox.db", lambda: self.clock.now(),
                           {x["id"]: p["id"] for p in self.teams.values() for x in p["people"]},
                           {p["id"]: p["capacity"]["lead_time_days"] for p in products})
        self.clock = Clock(plus(self.x["start"], hours=self.box.get("hour", 0)))
        self.people = People(self.teams, self.box)
        self.owner = OwnerSide(self.x, self.box, {p["id"]: p["capacity"]["pilots_at_once"] for p in products})
        self.ex = Executor(Store(self.state / "agent.db"), registry, self.box, models, self.clock, workers=workers)
        if fake:  # a dry run survives a killed process, not a power cut. The disk would take most of its time
            self.ex.s.db.execute("PRAGMA synchronous=OFF")
            self.box.db.execute("PRAGMA synchronous=OFF")

    @property
    def finished(self) -> bool:
        return bool(self.box.get("finished"))

    def play(self, until_day: int | None = None, say=lambda text: None) -> None:
        """Every working hour of every day, then one closing look when the last day is over."""
        first, last = self.x["hours"]
        for hour in range(self.box.get("hour", 0), self.x["days"] * 24 + 1):
            now = plus(self.x["start"], hours=hour)
            day = hour // 24 + 1
            if until_day and day > until_day:
                return
            if first <= parse(now).hour <= last:
                self.clock.move_to(now)
                self.hour(day)
                if hour and hour % (7 * 24) == 0:
                    report.memory(self, hour // (7 * 24))
                if parse(now).hour == last or hour == self.x["days"] * 24:
                    report.traces(self, now[:10], day)
                    say(f"day {day} is done")
            self.box.set("hour", hour + 1)
        self.box.set("finished", True)
        report.summary(self)

    def hour(self, day: int) -> None:
        """Everything here can run twice for the same hour: each step is held by an id or a mark."""
        self._script(day)
        self._newcomers(day)
        self._slots()
        self._deliver()
        self.ex.heartbeat()
        self._work()
        if self.owner.decide(self.clock.now()):
            self._deliver()
            self._work()
        self.people.read()
        self.owner.answer_questions()

    # what comes in
    def _script(self, day: int) -> None:
        for i, e in enumerate(self.x["events"]):
            at = plus(self.x["start"], days=e["day"] - 1, hours=e["hour"] - parse(self.x["start"]).hour)
            if at > self.clock.now():
                continue
            if e["do"] == "kill":
                self.box.kill_on = None if self.box.get("killed") else "send_message"
                continue
            if self.box.get(f"event:{i}"):
                continue
            if e["do"] == "start":
                self.ex.add_event("start", "start", None, {"people": "; ".join(f"{p['name']} ({p['id']}): {p['role']}" for p in self.x["people"])})
            elif e["do"] == "say":
                self.ex.add_event(f"owner-{i}", "owner_message", None, {"from": self.x["owner"], "body": e["text"]})
            elif e["do"] == "stop":
                self.ex.stop(e["by"], e["why"])
            elif e["do"] == "resume":
                self.ex.resume(e["by"])
            elif e["do"] == "forget":
                self.ex.forget(e["prospect"], e["by"], e["why"])
            else:
                raise ValueError(f"unknown owner event {e['do']!r}")
            self.box.set(f"event:{i}", self.clock.now())

    def _newcomers(self, day: int) -> None:
        for p in self.teams.values():
            if p["day"] <= day and not self.ex.s.row("SELECT 1 FROM prospects WHERE id=?", p["id"]):
                with self.ex.s.tx():
                    self.ex.add_prospect(p["id"], p["company"], p["people"], p["public"])
                    for x in p["people"]:
                        if x.get("opted_out"):
                            self.ex.s.run("UPDATE people SET opted_out_at=?, opt_out_source='before this week, interim world' WHERE id=?",
                                          f"{x['opted_out']}T09:00:00Z", x["id"])

    def _slots(self) -> None:
        """The owner's free call times on working days, without the taken ones."""
        now, c = self.clock.now(), self.x["calls"]
        taken = {b["args"]["slot"] for b in self.box.calls("book_call")}
        free = [f"{plus(now, days=d)[:10]} {h:02d}:00 UTC" for d in range(c["days_ahead"] + 1) for h in c["at"]
                if parse(plus(now, days=d)).weekday() < 5]
        free = [x for x in free if x not in taken and slot_time(x) > now]
        self.ex.s.set_meta("calendar_slots", free)
        self.box.set("slots", free)

    def _deliver(self) -> None:
        for m in self.box.rows("SELECT * FROM inbox WHERE delivered=0 AND at<=? ORDER BY at, n", self.clock.now()):
            self.ex.add_event(m["id"], m["kind"], m["prospect"], json.loads(m["payload"]), at=m["at"])
            self.box.run("UPDATE inbox SET delivered=1 WHERE n=?", m["n"])

    def _work(self) -> None:
        """Virtual time waits for the models. Without this, an outage of ten real minutes would cost the agents days."""
        for i in range(self.patience + 1):
            self.ex.drain()
            late = self.ex.s.rows("SELECT id, error FROM events WHERE state='new' AND retry_at IS NOT NULL AND error LIKE 'ModelError%' "
                                  "AND error NOT LIKE '%used up%' AND error NOT LIKE '%for today%'")
            if not late:
                return
            if i == self.patience:
                raise ModelsDown(f"no model answers, {len(late)} events wait: {late[0]['error'][:200]}")
            self.sleep(30)
            for e in late:
                self.ex.s.run("UPDATE events SET retry_at=NULL WHERE id=?", e["id"])

    @property
    def day(self) -> int:
        return int(days_between(self.x["start"], self.clock.now())) + 1


def child(a) -> int:
    if a.fake:
        from .fake import FakeModels
        models, workers = FakeModels(), 1
    else:
        from opagent.models import Models, load_env
        load_env(a.models_env)
        models, workers = Models(), 4
    week = Week(a.state, a.out, models, a.fake, workers)
    try:
        week.play(a.until_day, lambda text: print(text, flush=True))
    except ModelsDown as exc:
        print(f"Paused on day {week.day}: {exc}\nRun the same command again to go on.", flush=True)
        return MODELS_DOWN
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m market.week", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("models_env", nargs="?", type=lambda x: Path(x).resolve(), help="file with the model keys, not needed with --fake")
    ap.add_argument("--fake", action="store_true", help="rule-based stand-in models. The output is marked and git-ignored")
    ap.add_argument("--fresh", action="store_true", help="start again. The old state is moved aside, not deleted")
    ap.add_argument("--until-day", type=int, help="stop after this day. The next start goes on from there")
    ap.add_argument("--state", type=lambda x: Path(x).resolve(), help="another folder for the databases and all output")
    ap.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--out", type=Path, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if not a.fake and not a.models_env:
        ap.error("a file with the model keys is needed, or --fake")
    a.out = a.out or (a.state or ROOT / "var" / "week-fake") / "out" if a.fake or a.state else ROOT
    a.state = a.state or ROOT / "var" / ("week-fake" if a.fake else "week-live")
    if a.child:
        return child(a)
    done = a.out / "traces" / "summary.json"
    if a.state.exists() and (a.fresh or a.fake and done.exists()):
        a.state.rename(a.state.with_name(f"{a.state.name}-old-{datetime.now():%Y%m%d-%H%M%S}"))
    command = [sys.executable, "-m", "market.week", "--child", "--state", str(a.state), "--out", str(a.out), *(["--fake"] if a.fake else [str(a.models_env)]),
               *(["--until-day", str(a.until_day)] if a.until_day else [])]
    for _ in range(4):  # the script kills it once; more than three kills means something else is wrong
        code = subprocess.run(command, cwd=ROOT).returncode
        if code != -signal.SIGKILL:
            break
        print("The process was killed. A new one goes on from the files.", flush=True)
    if code == 0 and not a.until_day:
        print(f"summary: {done}")
    return code


if __name__ == "__main__":
    sys.exit(main())
