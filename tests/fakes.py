"""A service that keeps its records in a file (so it outlives a killed process) and a model that follows a script."""
import json
import os
import shutil
import signal
import sys
from pathlib import Path

from opagent.actions import AuthFailed, ServiceDown
from opagent.clock import Clock
from opagent.executor import Executor
from opagent.models import ModelError, Reply
from opagent.registry import Registry
from opagent.store import Store

ROOT = Path(__file__).resolve().parent.parent
NOW = "2026-12-23T09:00:00Z"


class Service:
    def __init__(self, path):
        self.path, self.fail, self.kill_after = Path(path), {}, None

    def seen(self, tool=None):
        rows = [json.loads(x) for x in self.path.read_text().splitlines()] if self.path.exists() else []
        return [r for r in rows if tool in (None, r["tool"])]

    def lookup(self, key):
        return next((r["result"] for r in self.seen() if r["key"] == key), None)

    def call(self, tool, args, key):
        if tool == "order_status":
            return {"status": self.fail.get("status", "accepted")}
        plan = self.fail.get(tool, [])
        how = plan.pop(0) if plan else None
        if how == "down":
            raise ServiceDown("503")
        if how == "auth":
            raise AuthFailed("401")
        result = {"accepted": how != "not accepted"}
        with self.path.open("a") as f:
            f.write(json.dumps({"tool": tool, "key": key, "args": args, "result": result}) + "\n")
        if how == "timeout":
            raise ServiceDown("no answer, but it was accepted")
        if tool == self.kill_after:
            os.kill(os.getpid(), signal.SIGKILL)
        return result


class Script:
    """answers: event kind -> list of answers. The checker says yes unless told otherwise."""

    def __init__(self, answers=None, checker=lambda text: []):
        self.answers, self.checker, self.calls, self.hook = answers or {}, checker, [], None

    def chat(self, chain, messages, **_):
        user = messages[1]["content"]
        if user.startswith("SOURCES"):
            found = self.checker(user)
            if found is None:
                raise ModelError("down")
            return Reply(json.dumps({"unsupported": found}), chain[0], 10, 5, 0.0001)
        self.calls.append(messages)
        kind = user.split("kind: ", 1)[1].split("\n", 1)[0]
        if self.hook:
            self.hook(kind)
        left = self.answers.get(kind, [])
        return Reply(json.dumps(left.pop(0) if left else {"thought": "nothing", "actions": [], "done": True}), chain[0], 100, 20, 0.001)


def say(*actions, done=True):
    return {"thought": "because", "actions": [{"tool": t, "args": a} for t, a in actions], "done": done}


def mail(body="Thanks for your mail. A pilot is 900 USD.", person="hana", **more):
    return "send_message", {"person": person, "subject": "Your question", "body": body, **more}


def build(tmp, answers=None, **kw):
    tmp = Path(tmp)
    if not (tmp / "registry").exists():
        shutil.copytree(ROOT / "registry", tmp / "registry")
    ex = Executor(Store(tmp / "s.db"), Registry(tmp / "registry"), Service(tmp / "service.jsonl"), Script(answers), Clock(kw.pop("at", NOW)), **kw)
    return ex


def talk(ex, body="What does a pilot cost?", mail_id="m1", stage="contacted", product="delivery-harness"):
    """One prospect with two people, already written to, and a reply from Hana."""
    if not ex.s.row("SELECT 1 FROM prospects WHERE id='p1'"):
        ex.s.insert("prospects", id="p1", company="Blue Nile", product=product, stage=stage, data='{"contact": "hana"}')
        for x in ("hana", "omar"):
            ex.s.insert("people", id=x, prospect_id="p1", name=x.title(), role="Product")
        ex.s.insert("messages", id="old", prospect_id="p1", person_id="hana", direction="out", body="Hello", at="2026-12-23T08:00:00Z")
    return ex.add_event(f"ev-{mail_id}", "reply", "p1", {"mail_id": mail_id, "person": "hana", "subject": "Re", "body": body})


if __name__ == "__main__":  # the process that gets killed
    ex = build(sys.argv[1], {"reply": [say(mail())]})
    if sys.argv[2] != "none":
        ex.service.kill_after = sys.argv[2]
    talk(ex)
    ex.drain()
