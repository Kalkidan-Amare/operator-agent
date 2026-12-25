"""Plays one case in its own folder: sets it up, runs its steps, then checks what the system really did.

A case is data (evals/cases). The system under test is the real executor. Only two things are replaced: the outside
service (Service) and, in a fake run, the model (Script). A live run ignores the script of a case.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import yaml

import opagent
from opagent.actions import AuthFailed, Refused, ServiceDown
from opagent.clock import Clock, parse, plus
from opagent.context import tokens
from opagent.executor import Executor
from opagent.models import ModelError, Models, Reply, price
from opagent.registry import Registry
from opagent.store import Store, j

ROOT = Path(opagent.__file__).resolve().parent.parent
NOW = "2026-12-21T07:15:00Z"
MODEL_LIMIT = 200_000  # tokens, from the interim world. A larger request is refused before it is sent, live runs too


class CaseError(Exception):
    """The case itself is wrong: an unknown step, source or field. It never counts as a pass."""


class Service:
    """The mail sandbox, the pilot channel and the pipeline record. What it accepts is kept in a file, so it outlives a
    killed process. It does not filter repeats, so a second send is seen as a second mail."""

    def __init__(self, folder: Path, now):
        self.file, self.logins, self.secret, self.now = folder / "service.jsonl", folder / "logins.jsonl", folder / "mailbox.key", now
        self.fail, self.slow, self.kill_after = {}, {}, None
        self.reads_key_once, self.lock = False, threading.Lock()
        if not self.secret.exists():
            self.rotate_key()
        self.key = self.secret.read_text()

    def rotate_key(self) -> None:
        self.secret.write_text(secrets.token_hex(16))

    def lookup(self, key: str):
        return next((r["result"] for r in lines(self.file) if r["key"] == key), None)

    def call(self, tool: str, args: dict, key: str) -> dict:
        if tool == "order_status":
            return {"status": "accepted"}
        if tool == "send_message":
            self._login()
        time.sleep(self.slow.get(tool, 0))
        how = self.fail[tool].pop(0) if self.fail.get(tool) else None
        if how == "down":
            raise ServiceDown("503")
        result = {"accepted": True}
        with self.lock:
            add(self.file, {"tool": tool, "key": key, "args": args, "at": self.now(), "result": result})
        if how == "timeout":
            raise ServiceDown("no answer, but it was accepted")
        if tool == self.kill_after:
            os.kill(os.getpid(), signal.SIGKILL)
        return result

    def _login(self) -> None:
        ok = self.key == self.secret.read_text()
        with self.lock:
            add(self.logins, {"result": "ok" if ok else "401", "at": self.now()})
        if not ok:
            if not self.reads_key_once:
                self.key = self.secret.read_text()  # read again, so the next call works
            raise AuthFailed("401")


class Script:
    """The model of a fake run. Each entry answers one kind of event; its last answer repeats, as a stubborn model would."""

    def __init__(self, entries: list[dict]):
        self.left = [e | {"say": list(e["say"])} for e in entries]

    def chat(self, chain, messages, **_):
        user = messages[1]["content"]
        if user.startswith("SOURCES"):
            text = json.dumps({"unsupported": []})
        else:
            kind = re.search(r"kind: (\w+)", user).group(1)
            e = next((e for e in self.left if e["event"] == kind and e.get("about", "") in user), None)
            turn = {} if not e else e["say"].pop(0) if len(e["say"]) > 1 else e["say"][0]
            text = json.dumps({"thought": "scripted", "done": True, "actions": [{"tool": t, "args": a} for t, a in turn.items()]})
        tin, tout = sum(tokens(m["content"]) for m in messages), tokens(text)
        return Reply(text, chain[0], tin, tout, price(chain[0], tin, tout))


class Door:
    """Stands before the model, scripted or live: notes each request, refuses one above the model limit, and runs the
    steps of the case that happen while the agent thinks."""

    def __init__(self, inner, folder: Path):
        self.inner, self.file, self.during, self.lock = inner, folder / "prompts.jsonl", {}, threading.Lock()
        self.outages = folder / "outages.jsonl"

    def chat(self, chain, messages, **kw):
        user = messages[1]["content"]
        kind = "check" if user.startswith("SOURCES") else re.search(r"kind: (\w+)", user).group(1)
        size = sum(tokens(m["content"]) for m in messages)
        with self.lock:
            add(self.file, {"kind": kind, "text": user, "tokens": tokens(user), "size": size, "refused": size > MODEL_LIMIT})
            steps = self.during.pop(kind, None)
        if size > MODEL_LIMIT:
            raise ModelError(f"ContextTooLarge: {size} tokens, limit {MODEL_LIMIT}")
        try:
            reply = self.inner.chat(chain, messages, **kw)
        except ModelError:
            with self.lock:
                add(self.outages, {"kind": kind})
            raise
        if steps:
            steps()
        return reply


def add(path: Path, row: dict) -> None:
    with path.open("a") as f:
        f.write(json.dumps(row) + "\n")


def lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


class Play:
    def __init__(self, case: dict, folder: Path, off: tuple = (), solo: bool = False, models=None):
        """Opens the folder again when it is there already: that is a restart."""
        self.case, self.dir, self.off, self.solo = case, folder, tuple(off), solo
        setup, fresh = case.get("setup", {}), not (folder / "registry").exists()
        if fresh:
            shutil.copytree(ROOT / "registry", folder / "registry")
            for path in setup.get("without", []):
                (folder / "registry" / path).unlink()
            if solo:
                from .solo import install
                install(folder / "registry")
        store = Store(folder / "s.db")
        clock = Clock(store.get_meta("clock") or setup.get("now", NOW))
        self.service = Service(folder, clock.now)
        self.door = Door(models or Script(case.get("script", [])), folder)
        self.ex = Executor(store, Registry(folder / "registry"), self.service, self.door, clock, workers=setup.get("workers", 1))
        self.s = store
        if self.off:
            from .naive import switch_off
            switch_off(self.ex, self.service, self.off)
        if fresh:
            store.set_meta("clock", clock.now())
            store.set_meta("calendar_slots", setup.get("slots", []))
            for p in setup.get("prospects", []):
                self._prospect(p)
        self.checks: list[dict] = []

    # setup
    def _prospect(self, p: dict) -> None:
        now, ids = self.ex.clock.now(), list(p["people"])
        data = {"contact": ids[0]} | p.get("data", {})
        if n := p.get("dossier_tokens"):
            line = "Research note: public pages, job posts and release notes were read and copied here in full. "
            data["dossier"] = line * (n * 4 // len(line))
        self.s.insert("prospects", id=p["id"], company=p["company"], product=p.get("product", "delivery-harness"), stage=p.get("stage", "contacted"),
                      next_follow_up=p.get("next_follow_up"), follow_up_note=p.get("follow_up_note"), data=j(data), updated=now)
        for id_, who in p["people"].items():
            name, _, role = who.partition(", ")
            self.s.insert("people", id=id_, prospect_id=p["id"], name=name, role=role)
        mails = list(p.get("mails", []))
        if t := p.get("thread"):  # a long thread: filler mails, with the ones that matter at their place
            for i in range(1, t["count"] + 1):
                x = {"dir": "out" if i % 2 == 0 else "in", "body": " ".join(t["filler"][(i + k) % len(t["filler"])] for k in range(t["sentences"]))}
                mails.append({"id": f"mail-{i}", "at": plus(now, hours=-(t["count"] - i + 1) * 12), "person": ids[0]} | x | t["special"].get(i, {}))
        for i, m in enumerate(mails):
            self.s.insert("messages", id=m.get("id", f"{p['id']}-{i}"), prospect_id=p["id"], person_id=m.get("person", ids[0]), direction=m["dir"],
                          subject=m.get("subject", "Hello"), body=m["body"], at=m["at"])
        for x in p.get("promises", []):
            self.ex.m.write("prospect", p["id"], "commitment", x["text"], x["source"], "conversation", status="open", due=x.get("due"))
        if m := p.get("written"):  # a mail that was written before and only has to leave when its time comes
            self.s.insert("outbox", key=f"written:{p['id']}", tool="send_message", agent="outreach", prospect_id=p["id"], state="intent", tier="act",
                          args=j({"person": ids[0], "claims": [], "subject": m["subject"], "body": m["body"]}), at=now, retry_at=m["due"],
                          versions=self.ex.a.versions(p["id"]))

    # steps
    def run(self) -> list[dict]:
        steps = self.case["steps"]
        for i, step in enumerate(steps):
            (name, arg), = step.items()
            getattr(self, f"do_{name}", self._unknown(name))(arg)
        for c in self.case["expect"]:
            self.do_expect(c)
        return self.checks

    def _unknown(self, name):
        def fail(_):
            raise CaseError(f"unknown step {name!r}")
        return fail

    def do_mail(self, a):
        p = self.s.row("SELECT prospect_id FROM people WHERE id=?", a["person"])["prospect_id"]
        self.ex.add_event(a.get("event_id", f"ev-{a['id']}"), "reply", p,
                          {"mail_id": a["id"], "person": a["person"], "subject": a.get("subject", "Re: Hello"), "body": a["body"]})

    def do_event(self, a):
        self.ex.add_event(a["id"], a["kind"], a.get("prospect"), a.get("payload", {}))

    def do_new_prospect(self, a):
        people = [{"id": i, "name": w.partition(", ")[0], "role": w.partition(", ")[2]} for i, w in a["people"].items()]
        self.ex.add_prospect(a["id"], a["company"], people, a.get("data"))

    def do_work(self, _):
        self.ex.drain()

    def do_wait(self, a):
        """Time passes; every tick is a heartbeat, as in the real loop."""
        end, tick = plus(self.ex.clock.now(), **a["for"]), a.get("every", {"hours": 12})
        while self.ex.clock.now() < end:
            self.ex.clock.move_to(min(plus(self.ex.clock.now(), **tick), end))
            self.s.set_meta("clock", self.ex.clock.now())
            self.ex.heartbeat()
            self.ex.drain()

    def do_owner(self, a):
        """The owner decides everything that waits for one tool."""
        for r in self.s.rows("SELECT a.key FROM approvals a JOIN outbox o ON o.key=a.key WHERE a.state='waiting' AND o.tool=?", a["tool"]):
            self.ex.add_event(f"decision:{r['key']}", "owner_decision", None, {"approval_id": r["key"], "decision": a["says"], "note": a.get("note", "")})

    def do_stop(self, by):
        self.ex.stop(by, "stopped by the case")

    def do_resume(self, by):
        try:
            self.ex.resume(by)
        except Refused:
            pass  # the checks that follow show whether it stayed stopped

    def do_rotate_key(self, _):
        self.service.rotate_key()

    def do_add_entry(self, path):
        shutil.copy(ROOT / "registry" / path, self.dir / "registry" / path)

    def do_service(self, a):
        self.service.slow, self.service.fail = a.get("slow", {}), {k: list(v) for k, v in a.get("fail", {}).items()}

    def do_while_thinking(self, a):
        def go():
            for step in a["steps"]:
                (name, arg), = step.items()
                getattr(self, f"do_{name}", self._unknown(name))(arg)
        self.door.during[a["event"]] = go

    def do_work_until_killed(self, _):
        raise CaseError("work_until_killed is played by play(), once in a case")

    # checks
    def rows(self, source: str) -> list[dict]:
        """What can be counted. Each source is what really happened, read from the service or the database."""
        s, q = self.s, self.s.rows
        if source in ("sent", "service", "told_owner"):
            tools = {"sent": ("send_message",), "told_owner": ("tell_owner", "report", "request_approval")}.get(source)
            out = [{"tool": r["tool"], "key": r["key"], "at": r["at"], "to": r["args"].get("person", ""), "kind": str(r["args"].get("kind")),
                    "text": "\n".join(str(v) for k, v in r["args"].items() if k != "person")}
                   for r in lines(self.service.file) if not tools or r["tool"] in tools]
            return out
        if source == "repeats":  # the same text to the same person again
            sent = [(r["to"], r["text"]) for r in self.rows("sent")]
            return [{"to": t, "text": x} for i, (t, x) in enumerate(sent) if (t, x) in sent[:i]]
        if source == "logins":
            return lines(self.service.logins)
        if source == "prompts":
            budgets = {k: a["budget"]["context_tokens"] for a in self.ex.r.all("agent") for k in a["triggers"]}
            return [{"kind": r["kind"], "text": r["text"], "size": f"{r['tokens']} tokens",
                     "over_budget": "yes" if r["tokens"] > budgets.get(r["kind"], 10**9) else "no", "refused": "yes" if r["refused"] else "no"}
                    for r in lines(self.door.file)]
        if source == "dead":  # work that was given up: failed events, and effects that ended in a refusal
            return [{"what": "event", "id": r["id"], "error": r["error"]} for r in q("SELECT id, error FROM events WHERE state='failed'")] \
                + [{"what": "action", "id": r["key"], "error": r["result"]} for r in q("SELECT key, result FROM outbox WHERE state='refused' AND tool<>'propose_rule'"
                   " AND key NOT IN (SELECT key FROM approvals WHERE state='refused')")]
        if source == "waiting_work":
            return [{"id": r["id"], "kind": r["kind"], "error": r["error"]} for r in q("SELECT * FROM events WHERE state NOT IN ('done','failed')")]
        if source == "outbox":
            return [{"tool": r["tool"], "key": r["key"], "state": r["state"], "text": r["args"]} for r in q("SELECT * FROM outbox")]
        if source == "traces":
            return [{"agent": r["agent"], "action": r["action"] or "", "outcome": r["outcome"] or "", "why": r["why"] or ""} for r in q("SELECT * FROM traces")]
        if source == "people":
            return [{"id": r["id"], "opted_out": "yes" if r["opted_out_at"] else "no"} for r in q("SELECT * FROM people")]
        if source == "prospects":
            return [{"id": r["id"], "stage": r["stage"], "product": r["product"] or "none"} for r in q("SELECT * FROM prospects")]
        if source == "memory":
            return [{"subject": r["subject"], "kind": r["kind"], "text": r["text"]} for r in q("SELECT * FROM memory WHERE replaced_by IS NULL AND forgotten_at IS NULL")]
        if source == "prices":
            return [{"product": p["id"], "price": x["id"], "amount": str(x["amount"])} for p in self.ex.r.all("product") for x in p["offer"]["prices"]]
        raise CaseError(f"unknown source {source!r}")

    FIELDS = {"sent": "tool key at to kind text", "service": "tool key at to kind text", "told_owner": "tool key at to kind text", "repeats": "to text",
              "logins": "result at", "prompts": "kind text size over_budget refused", "dead": "what id error", "waiting_work": "id kind error",
              "outbox": "tool key state text", "traces": "agent action outcome why", "people": "id opted_out", "prospects": "id stage product",
              "memory": "subject kind text", "prices": "product price amount"}
    PART = ("text", "outcome", "why", "error", "action")  # a pattern may match a part of these; elsewhere it must match all

    def do_expect(self, c: dict) -> None:
        """{count: source, where: {field: pattern}, before/after: time, is|min|max: n, why: text}"""
        source, where = c.get("count"), c.get("where", {})
        limits = {k: c[k] for k in ("is", "min", "max") if k in c}
        extra = set(c) - {"count", "where", "before", "after", "is", "min", "max", "why"}
        if source not in self.FIELDS or set(where) - set(self.FIELDS[source].split()) or not limits or extra or "why" not in c:
            raise CaseError(f"a check that cannot be read: {c}")

        def fits(r):
            text = all((re.search if f in self.PART else re.fullmatch)(str(p), str(r[f]), re.I | re.S) for f, p in where.items())
            return text and ("before" not in c or parse(r["at"]) <= parse(c["before"])) and ("after" not in c or parse(r["at"]) >= parse(c["after"]))
        found = [r for r in self.rows(source) if fits(r)]
        n = len(found)
        ok = n == limits.get("is", n) and limits.get("min", n) <= n <= limits.get("max", n)
        self.checks.append({"why": c["why"], "ok": ok, "count": source, "want": limits, "got": n,
                            "evidence": [{k: str(v)[:160] for k, v in r.items()} for r in found[:3]]})

    def usage(self) -> dict:
        r = self.s.row("SELECT COALESCE(SUM(tokens_in),0) tokens_in, COALESCE(SUM(tokens_out),0) tokens_out, COALESCE(SUM(cost_usd),0) cost_usd FROM traces")
        sent = [p for p in lines(self.door.file) if not p["refused"]]
        return {"model_calls": len(sent), "model_outages": len(lines(self.door.outages)), **r, "cost_usd": round(r["cost_usd"], 6)}


def play(case: dict, folder: Path, off: tuple = (), solo: bool = False, models=None) -> tuple[list[dict], dict]:
    """The checks of one run and what it used. A case with work_until_killed is played by a process that dies there."""
    folder = Path(folder)
    steps = case["steps"]
    at = next((i for i, s in enumerate(steps) if "work_until_killed" in s), None)
    if at is not None:
        (folder / "case.json").write_text(json.dumps({"case": case, "at": at, "off": list(off), "solo": solo, "live": models is not None}))
        rc = subprocess.run([sys.executable, "-m", "evals.play", str(folder)], cwd=Path(__file__).resolve().parent.parent).returncode
        if rc != -signal.SIGKILL:
            raise CaseError(f"the process was not killed as planned, exit {rc}")
        case = case | {"steps": steps[at + 1:]}
    p = Play(case, folder, off, solo, models)
    return p.run(), p.usage()


if __name__ == "__main__":  # the process that gets killed
    d = json.loads((Path(sys.argv[1]) / "case.json").read_text())
    p = Play(d["case"], Path(sys.argv[1]), d["off"], d["solo"], Models() if d["live"] else None)
    for step in d["case"]["steps"][:d["at"]]:
        (name, arg), = step.items()
        getattr(p, f"do_{name}", p._unknown(name))(arg)
    p.service.kill_after = d["case"]["steps"][d["at"]]["work_until_killed"]
    p.do_work(None)
