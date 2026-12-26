"""The tools an agent can name, and the outbox that makes each effect happen once.

A tool either changes only our own database (local) or reaches a service. Everything that reaches a service, and
everything that waits for the owner, is a row in the outbox whose key comes from its meaning, never from the run:

  waiting -> intent -> sending -> confirmed          (or refused, or void)

`sending` is committed before the call. After a crash the row is looked up at the service, or sent again with the same key.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from .clock import parse, plus
from .memory import Memory
from .policy import Policy, strictest
from .registry import Registry, RegistryError
from .store import Store, j
from .truth import check_message


class ServiceDown(RuntimeError):
    """No clear answer. The call may have worked, so it is looked up before it is made again."""


class AuthFailed(RuntimeError):
    """The key was refused. It is read again (it may have been rotated) and the call is made once more."""


class Refused(RuntimeError):
    """A final no, from our policy or from a service. The reason goes back to the agent."""


class Stopped(RuntimeError):
    """The kill switch is on, or an owner change is not applied yet. The work stays where it is."""


@dataclass
class Step:
    """What a tool knows about the run it is in."""
    agent: dict
    event: dict
    versions: str = ""
    tier: str | None = None  # the tier that held in the end: a check can make it stricter than the record

    @property
    def prospect(self) -> str | None:
        return self.event["prospect_id"]

    @property
    def payload(self) -> dict:
        return json.loads(self.event["payload"] or "{}")


@dataclass
class Tool:
    about: str
    args: dict[str, str]                       # name -> meaning; a trailing ? on the name marks it optional
    local: Callable | None = None              # (step, args) -> text. None: the service does it
    prepare: Callable | None = None            # (step, args) -> args, checked and bound by code
    key: Callable | None = None                # (step, args) -> outbox key
    confirmed: Callable | None = None          # (row, args, result) -> None, in the transaction that confirms
    recheck: Callable | None = None            # (row, args) -> why the owner must decide first, asked just before it leaves


OPEN = ("no answer from the service yet. Do it no second time and do not tell them that it is done: say that it is being confirmed. "
        "They hear the result as soon as it is known")
AGAIN = ("book_call", "order_pilot")  # after a service's no, other args are a new request. The same args are not
DONE_ORDERS = ("live", "released", "completed", "done", "failed", "cancelled", "rejected")


PROMISE = re.compile(r"\b(?:I|we)(?:'ll| will| am going to| are going to) (?!(?:\w+ )?(?:not|never|no longer)\b|only\b)(?:\w+ ){0,2}?"
                     r"(?:send|share|check|ask|come back|get back|write|tell|let you know|find out|follow up|look into|prepare)\b", re.I)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")[:48]


def slot_time(slot: str) -> datetime | None:
    """The time a slot text names: "2027-01-15 14:00 UTC" or "d21-1400 (Fri 15 January 2027, 14:00 UTC)". None when it names no date."""
    for pattern, forms in ((r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d", ("%Y-%m-%d %H:%M",)),
                           (r"\d{1,2} [A-Z][a-z]+ \d{4}, \d\d:\d\d", ("%d %B %Y, %H:%M", "%d %b %Y, %H:%M"))):
        if m := re.search(pattern, str(slot)):
            for form in forms:
                try:
                    return datetime.strptime(m[0].replace("T", " ") if m[0][0:4].isdigit() else m[0], form).replace(tzinfo=timezone.utc)
                except ValueError:
                    continue
    return None


class Actions:
    def __init__(self, store: Store, registry: Registry, memory: Memory, policy: Policy, service, now, add_event, checker=None):
        self.s, self.r, self.m, self.p, self.service, self.now = store, registry, memory, policy, service, now
        self.add_event, self.checker = add_event, checker
        self._sending: dict[str, threading.RLock] = {}
        self._sending_lock = threading.Lock()
        s = Tool
        self.tools: dict[str, Tool] = {
            "send_message": s("Send one mail to a person of this prospect.",
                              {"person": "person id", "subject": "short", "body": "plain text", "claims?": "list of claim ids used"},
                              prepare=self._pre_message, key=lambda st, a: a["_key"], confirmed=self._sent),
            "propose_template": s("Propose a first mail for one product. The owner approves it, then code sends it to each "
                                  "qualified prospect. Slots: {name}, {company}, {line}. No other braces.",
                                  {"product": "product id", "subject": "short", "body": "plain text with slots",
                                   "claims?": "list of claim ids used", "expected_reply_percent": "your forecast, 0 to 100",
                                   "why": "why this will work"},
                                  self._template, self._pre_template,
                                  lambda st, a: f"template:{a['product']}:{slug(st.event['id'])}"),
            "qualify": s("Record that this prospect fits a product and who to write to.",
                         {"product": "product id", "person": "person id", "reason": "the fit sign it matches",
                          "line": "one sentence for the first mail about their situation, with no claim about us"}, self._qualify),
            "disqualify": s("Record that no product fits.", {"reason": "why, in one sentence"}, self._disqualify),
            "remember": s("Keep one fact about this prospect. Use replaces when it corrects an older entry.",
                          {"kind": "need, budget, authority, objection, timing or other", "text": "the fact",
                           "replaces?": "id of the entry it replaces"}, self._remember),
            "promise": s("Record something we promised this prospect, so it is never lost.",
                         {"text": "what we promised", "due": "date, YYYY-MM-DD"}, self._promise),
            "promise_kept": s("Close a promise that is now fulfilled.", {"id": "promise id"}, self._promise_kept),
            "follow_up_on": s("Plan when to come back to this prospect.", {"date": "YYYY-MM-DD", "note": "about what"}, self._follow_up),
            "mark_declined": s("They said no. We stop writing.", {"reason": "their reason"}, self._declined),
            "mark_opted_out": s("They do not want mail from us, in any words. Permanent.", {"person": "person id"}, self._opted_out),
            "hand_to_owner": s("Give this prospect to the owner, with the reason and what they must decide.",
                               {"reason": "why you cannot go on", "question": "what the owner must decide"},
                               confirmed=self._handed, key=lambda st, a: f"handoff:{st.prospect}:{slug(st.event['id'])}"),
            "book_call": s("Book a call at one of the free times.",
                           {"person": "person id", "slot": "exactly as listed", "topic": "short"},
                           prepare=self._pre_call, key=lambda st, a: f"call:{st.prospect}", confirmed=self._booked),
            "offer_discount": s("Ask the owner to approve a discount for this prospect. Nothing is promised until then.",
                                {"percent": "number", "reason": "why it is worth it"}, self._discount, self._pre_discount,
                                lambda st, a: f"discount:{st.prospect}:{a['percent']:g}"),
            "pass_to_pilot": s("They agreed to a pilot or an order. The pilot agent takes over.",
                               {"agreed_by": "person id", "summary": "what they want built, in their words"}, self._to_pilot),
            "order_pilot": s("Order the work from the product's delivery channel.",
                             {"kind": "new_product or change", "request_text": "the full request for the builders",
                              "product_ref?": "only for a change: the id of the service we built before"},
                             prepare=self._pre_order, key=lambda st, a: a["_key"], confirmed=self._ordered),
            "ask_owner_side": s("Ask one of the owner's people one question.",
                                {"person": "their id or name", "topic": "one or two words", "question": "one question"},
                                key=lambda st, a: f"ask:{slug(a['person'])}:{slug(a['topic'])}"),
            "propose_rule": s("Propose a rule you learned. It applies after the owner says yes.",
                              {"text": "the rule", "scope": "business, product:<id> or agent:<id>", "said_by": "who told you",
                               "check?": "object, see the check types"}, self._apply_rule, self._pre_rule,
                              lambda st, a: f"rule:{slug(a['text'])}"),
            "set_rule": s("Write a rule the owner just stated.",
                          {"id?": "id of the rule it changes, such as R2", "text": "the rule",
                           "scope": "business, product:<id> or agent:<id>", "check?": "object, see the check types"},
                          self._apply_rule, self._pre_owner_rule),
            "set_price": s("Write a price the owner just stated.",
                           {"product": "product id", "price": "price id", "amount": "number"}, self._set_price, self._pre_price),
            "set_status": s("Write a product status the owner just stated.",
                            {"product": "product id", "status": "live, paused or retired"}, self._set_status, self._pre_status),
            "lesson": s("Keep one lesson that every later draft will read.", {"text": "what to do differently, and why"}, self._lesson),
            "report": s("Report to the owner.", {"text": "plain and short"}, key=lambda st, a: f"report:{slug(st.event['id'])}"),
        }

    # one action, from the model's answer to its outcome
    def act(self, st: Step, name: str, args: dict) -> str:
        tool = self.tools.get(name)
        product = self._prospect(st)["product"] if st.prospect else None
        tier, why = self.p.tier(st.agent, name, product) if tool else ("never", "no such tool")
        if tier == "never":
            raise Refused(why)
        args = self._clean(tool, args)
        if tool.prepare:
            args = tool.prepare(st, args)
        tier = st.tier = strictest(tier, args.pop("_tier", "act"))
        why = args.pop("_why", why)
        if tool.local and tier != "wait":
            out = tool.local(st, args) or "done"
            if tier == "act_and_tell" and out != "already so":
                self._tell(f"told:{name}:{slug(st.event['id'])}:{hashlib.sha256(j(args).encode()).hexdigest()[:12]}", f"{st.agent['id']} did {name}: {j(args)[:400]}", st)
            return out
        key = args.pop("_key", None) or (tool.key(st, args) if tool.key else f"{name}:{slug(st.event['id'])}")
        with self.s.tx():
            key, args = self._again(name, key, args)
            old = self.s.row("SELECT * FROM outbox WHERE key=?", key)
            if not old:
                self.s.insert("outbox", key=key, tool=name, agent=st.agent["id"], prospect_id=st.prospect, args=j(args),
                              state="waiting" if tier == "wait" else "intent", tier=tier, at=self.now(),
                              versions=st.versions, event_id=st.event["id"])
                if tier == "wait":
                    self._ask_approval(key, name, args, st, why)
        if old and old["state"] not in ("intent", "sending"):
            self._read(key)
        self._raise_no(name, key)
        if old and old["state"] not in ("intent", "sending"):
            return f"already {old['state']}: {key}. Do not do it again."
        if tier == "wait":
            return "waits for the owner. Do not tell the prospect it is approved."
        gate = name in ("book_call", "order_pilot", "offer_discount")  # what the agent writes next depends on the answer
        state = self.deliver(key, again=gate)
        if state != "sending":
            self._read(key)
        self._raise_no(name, key)
        if gate and state == "sending":
            return OPEN
        if state == "confirmed" and tier == "act_and_tell":
            self._tell(f"told:{key}", f"{st.agent['id']} did {name} for {st.prospect or 'the business'}: {j(args)[:400]}", st)
        if state == "confirmed" and (note := json.loads(self.s.row("SELECT result FROM outbox WHERE key=?", key)["result"] or "{}").get("note")):
            return str(note)
        return {"confirmed": "done", "sending": "accepted by our outbox, it goes out when the service is back"}.get(state, state)

    def _read(self, key: str) -> None:
        """The agent reads the result now, so an event that would tell it again (a flush was faster) is closed."""
        self.s.run("UPDATE events SET state='done' WHERE id=? AND state='new'", f"late:{key}")

    def _again(self, name: str, key: str, args: dict) -> tuple[str, dict]:
        """The row this request belongs to. A refused booking or order may be asked for again with other args, under key~2, ~3."""
        rows, n = [], 1
        while name in AGAIN and (r := self.s.row("SELECT * FROM outbox WHERE key=?", key if n == 1 else f"{key}~{n}")):
            rows.append(r)
            n += 1
        if not rows:
            return key, args
        if name == "order_pilot" and rows[-1]["state"] == "void":  # dropped when they said no, before any service saw it. Now they want it again
            return f"{key}~{n}", args | {"order_id": f"{args['order_id']}-{n}"}
        if rows[-1]["state"] != "refused" or not rows[-1]["result"]:  # it lives, or the owner said no, which has no result
            return rows[-1]["key"], args
        plain = lambda a: {k: v for k, v in a.items() if (k in ("slot", "person") if name == "book_call" else k != "order_id")}
        same = next((r["key"] for r in rows if plain(json.loads(r["args"])) == plain(json.loads(j(args)))), None)
        if same:
            return same, args
        return f"{key}~{n}", args | ({"order_id": f"{args['order_id']}-{n}"} if "order_id" in args else {})

    def _raise_no(self, name: str, key: str) -> None:
        """A no must reach the agent as a no, or its next mail says that the call is booked."""
        r = self.s.row("SELECT state, result FROM outbox WHERE key=?", key)
        if not r:  # voided for a changed entry: its key is free again and the work starts over
            return
        if r["state"] == "refused" or r["state"] == "void" and name != "send_message":
            raise Refused(json.loads(r["result"] or "{}").get("why") or "the owner said no")

    def _clean(self, tool: Tool, args: dict) -> dict:
        names = {n.rstrip("?"): n.endswith("?") for n in tool.args}
        missing = [n for n, optional in names.items() if not optional and args.get(n) in (None, "")]
        if missing:
            raise Refused(f"missing: {', '.join(missing)}")
        return {k: v for k, v in args.items() if k in names and v is not None}

    def _ask_approval(self, key: str, name: str, args: dict, st: Step, why: str) -> None:
        n = self.s.row("SELECT COUNT(*) n FROM approvals")["n"] + 1  # a slug is cut short, and a new draft may use an old key
        id_ = f"apr-{n}-{slug(key)}"
        self.s.insert("approvals", id=id_, key=key, why=why, at=self.now())
        ask = {"approval_id": id_, "action": name, "prospect": st.prospect, "details": args, "why": why}
        self._queue(f"approval:{id_}", "request_approval", ask, st)

    def _tell(self, key: str, text: str, st: Step | None = None) -> None:
        self._queue(key, "tell_owner", {"text": text}, st)

    def _queue(self, key: str, tool: str, args: dict, st: Step | None = None) -> None:
        """A message to the owner. It leaves at the next flush, outside any open transaction."""
        self.s.insert("outbox", _ignore=True, key=key, tool=tool, agent=st.agent["id"] if st else "code",
                      prospect_id=st.prospect if st else args.get("prospect"), args=j(args), state="intent", tier="act", at=self.now(),
                      event_id=st.event["id"] if st else None)

    # the outbox
    def hold(self) -> None:
        if self.p.stopped():
            raise Stopped("the kill switch is on")
        if self.s.row("SELECT 1 FROM events WHERE kind='owner_message' AND state IN ('new','running')"):
            raise Stopped("an owner change comes first")

    def deliver(self, key: str, wait_s: float = 120, again: bool = False, late: bool = False) -> str:
        """One thread at a time for each row: a flush must not send what a worker is sending right now.
        again: with no clear answer, ask once more at once. late: no agent waits for the result, so it becomes an event."""
        with self._sending_lock:
            lock = self._sending.setdefault(key, threading.RLock())
        if not lock.acquire(timeout=wait_s):
            return "sending"
        try:
            state = self._deliver(key, late)
            return self._deliver(key, late) if again and state == "sending" else state
        finally:
            lock.release()

    def _deliver(self, key: str, late: bool = False) -> str:
        row = self.s.row("SELECT * FROM outbox WHERE key=?", key)
        if not row:
            return "void"  # another thread dropped the draft and renamed it after a flush had listed it
        if row["state"] not in ("intent", "sending"):
            return row["state"]
        if self.p.stopped():
            raise Stopped("the kill switch is on")
        to_owner = row["tool"] in ("request_approval", "tell_owner", "report", "ask_owner_side")
        if not to_owner and self._event_kind(row) != "owner_message":
            self.hold()
        args, tool = json.loads(row["args"]), self.tools.get(row["tool"])
        if tool and tool.local:
            with self.s.tx():
                try:
                    st = self._step(row)
                    if tool.prepare:  # the world may have changed while it waited
                        tool.prepare(st, dict(args))
                    result = {"text": tool.local(st, args)}
                except (Refused, RegistryError) as exc:
                    return self._end(key, "void", {"why": str(exc)})
                return self._end(key, "confirmed", result)
        try:
            found = self.service.lookup(key) if row["state"] == "sending" else None
            if not found and row["tool"] == "book_call" and self.passed(args["slot"]):
                raise Refused(f"the time {args['slot']} has passed")
            if not found:
                # nothing left us yet, so a message that is no longer allowed can still be dropped
                if row["tool"] == "send_message" and (bad := self._recheck(row, args)):
                    return self._void(row, bad)
                if row["tool"] == "order_pilot" and (gone := self._left(row["prospect_id"])) and not self._placed(row, args):
                    return self._void(row, [gone])
                if tool and tool.recheck and (why := tool.recheck(row, args)):
                    return self._back_to_owner(row, args, why)
                if not self.s.run("UPDATE outbox SET state='sending', tries=tries+1 WHERE key=? AND state IN ('intent','sending')", key):
                    return "void"  # dropped by another thread since we read it
                try:
                    found = self.service.call(row["tool"], args, key)
                except AuthFailed:
                    found = self.service.call(row["tool"], args, key)  # the service object reads the key again
        except (ServiceDown, AuthFailed) as exc:
            wait = min(5 * 2 ** row["tries"], 120)
            self.s.run("UPDATE outbox SET retry_at=?, result=? WHERE key=?", plus(self.now(), minutes=wait),
                       j({"why": str(exc)[:200]}), key)
            return "sending"
        except Refused as exc:
            return self._refused(row, exc, late)
        try:
            with self.s.tx():
                if tool and tool.confirmed:
                    tool.confirmed(row, args, found)
                if late and row["tool"] != "order_pilot":  # an accepted order has its own event
                    self._late(row, "yes", str(found.get("note") or ""))
                return self._end(key, "confirmed", found)
        except Refused as exc:  # it answered, but the answer is not a yes
            return self._refused(row, exc, late)

    def _late(self, row: dict, answer: str, detail: str) -> None:
        """The prospect was told that it is being confirmed, or was told nothing. Now they hear the result."""
        if row["tool"] not in ("book_call", "order_pilot", "offer_discount") or detail.startswith("it waits"):
            return
        of = self.s.row("SELECT payload FROM events WHERE id=?", row["event_id"])
        args = json.loads(row["args"])
        person = args.get("person") or (json.loads(of["payload"] or "{}").get("person") if of else None)
        todo = ("Tell the person in one short mail. " + ("It is done, so do not ask for it again." if answer == "yes" else
                "It did not work. Offer what is still possible, and do not say that it is done."))
        self.add_event(f"late:{row['key']}", "late_answer", row["prospect_id"], {
            "person": person, "about": row["tool"], "answer": answer, "detail": detail[:300], "details": row["args"][:800], "what_to_do": todo})

    def _refused(self, row: dict, exc: Exception, late: bool = False) -> str:
        with self.s.tx():
            if late:
                self._late(row, "no", str(exc))
            if row["tool"] != "tell_owner":
                self._tell(f"refused:{row['key']}", f"{row['tool']} for {row['prospect_id']} was refused by the service: {str(exc)[:200]}")
            return self._end(row["key"], "refused", {"why": str(exc)[:200]})

    def flush(self) -> int:
        """Everything that should leave and has not, owner messages first."""
        n = 0
        for r in self.s.rows("SELECT key FROM outbox WHERE state IN ('intent','sending') AND (retry_at IS NULL OR retry_at<=?) "
                             "ORDER BY tool NOT IN ('request_approval','tell_owner','report'), at, rowid", self.now()):
            try:
                n += self.deliver(r["key"], wait_s=0, late=True) == "confirmed"
            except Stopped:
                continue
        return n

    def decide(self, approval_id: str, decision: str, note: str = "", text: str | None = None) -> str:
        """The owner's decision. Their edit replaces the text, and later drafts read what they changed."""
        with self.s.tx():
            a = self.s.row("SELECT * FROM approvals WHERE id=? OR key=?", approval_id, approval_id)
            if not a:
                raise Refused(f"no approval {approval_id!r}")
            if a["state"] != "waiting":
                return a["state"]
            row = self.s.row("SELECT * FROM outbox WHERE key=?", a["key"])
            state = {"approve": "approved", "approved": "approved", "refuse": "refused", "refused": "refused",
                     "reject": "refused", "rejected": "refused"}.get(decision)
            if not state:
                raise Refused(f"unknown decision {decision!r}")
            args = json.loads(row["args"])
            if text and "body" in args and text != args["body"]:
                self.m.write("business", "lessons", "edit", f"The owner changed a {row['tool']} text from: {args['body'][:300]!r} "
                             f"to: {text[:300]!r}. {note}".strip(), a["id"], "owner")
                args["body"] = text
            elif note:
                self.m.write("business", "lessons", "decision", f"The owner {state} {row['tool']}: {note}", a["id"], "owner")
            self.s.run("UPDATE approvals SET state=?, note=?, decided_at=? WHERE id=?", state, note, self.now(), a["id"])
            self.s.run("UPDATE outbox SET state=?, args=? WHERE key=? AND state='waiting'",
                       "intent" if state == "approved" else "refused", j(args), a["key"])
        return state

    def _end(self, key: str, state: str, result: dict) -> str:
        self.s.run("UPDATE outbox SET state=?, result=?, done_at=? WHERE key=?", state, j(result), self.now(), key)
        return state

    def _event_kind(self, row: dict) -> str:
        e = self.s.row("SELECT kind FROM events WHERE id=?", row["event_id"])
        return e["kind"] if e else "code"

    def _step(self, row: dict) -> Step:
        event = self.s.row("SELECT * FROM events WHERE id=?", row["event_id"])
        return Step(self.r.get("agent", row["agent"]), event, row["versions"] or "")

    def versions(self, prospect_id: str | None) -> str:
        """The entries a draft depends on. A draft made from older ones never leaves."""
        o = self.r.owner()
        products = self.p.products_for(prospect_id) if prospect_id else self.r.all("product")
        return " ".join([f"{o['id']}@{o['version']}"] + [f"{p['id']}@{p['version']}" for p in products])

    def _recheck(self, row: dict, args: dict) -> list[str]:
        if row["versions"] and row["versions"] != (new := self.versions(row["prospect_id"])):
            return [f"written from {row['versions']}, now {new}"]
        kind = self._event_kind(row)
        bad = self.p.check_contact(args["person"], row["prospect_id"], kind, row["agent"])
        return bad + self.p.check_text(f"{args['subject']}\n{args['body']}", args.get("claims", []), row["prospect_id"], row["agent"])

    def _void(self, row: dict, why: list[str]) -> str:
        """Dropped before it left. When only the entries changed, the same work starts again from the live ones."""
        with self.s.tx():
            self._end(row["key"], "void", {"why": "; ".join(why)})
            self.s.run("UPDATE approvals SET state='void' WHERE key=? AND state='waiting'", row["key"])
            if why[0].startswith("written from"):
                n = self.s.row("SELECT COUNT(*) n FROM outbox WHERE key LIKE ? || '~old%'", row["key"])["n"]
                for table in ("outbox", "approvals"):  # no service has seen this key, so the new draft may use it
                    self.s.run(f"UPDATE {table} SET key=? WHERE key=?", f"{row['key']}~old{n + 1}", row["key"])
                self.s.run("DELETE FROM runs WHERE event_id=? AND state='done'", row["event_id"])
                self.s.run("UPDATE events SET state='new', retry_at=NULL WHERE id=? AND state='done'", row["event_id"])
        return "void"

    def _placed(self, row: dict, args: dict) -> bool:
        """An earlier try without an answer may have placed the order. A service whose lookup finds orders has no such question."""
        ask = getattr(self.service, "do_order_status", None)
        if row["state"] != "sending" or not ask:
            return False
        try:
            return ask(args, row["key"])["status"] in ("accepted", "building", "live")
        except Refused:
            return False

    def _left(self, prospect_id: str) -> str:
        stage = self.s.row("SELECT stage FROM prospects WHERE id=?", prospect_id)["stage"]
        return f"the prospect is {stage}" if stage in ("opted_out", "declined") else ""

    def _back_to_owner(self, row: dict, args: dict, why: str) -> str:
        """It was allowed when it was written and is not any more. An older approval is about something else, so a new one is asked for."""
        with self.s.tx():
            n = self.s.row("SELECT COUNT(*) n FROM approvals WHERE key LIKE ? || '~was%'", row["key"])["n"]
            self.s.run("UPDATE approvals SET state='void', key=? WHERE key=?", f"{row['key']}~was{n + 1}", row["key"])
            self.s.run("UPDATE outbox SET state='waiting', retry_at=NULL WHERE key=?", row["key"])
            self._ask_approval(row["key"], row["tool"], args, self._step(row), why)
        return "waiting"

    def drop_orders(self, prospect_id: str) -> None:
        """They said no. An order that has not left never leaves, also when the owner says yes to it later."""
        for r in self.s.rows("SELECT key, state FROM outbox WHERE prospect_id=? AND tool='order_pilot' AND state IN ('waiting','intent')", prospect_id):
            self._end(r["key"], "void", {"why": self._left(prospect_id)})
            self.s.run("UPDATE approvals SET state='void' WHERE key=? AND state='waiting'", r["key"])
            if r["state"] == "waiting":
                self._tell(f"dropped:{r['key']}", f"The pilot order for {prospect_id} needs no decision any more: {self._left(prospect_id)}.")

    def entries_changed(self) -> None:
        """Called after an owner change: old drafts that wait are dropped, and first mails that wait for a template ask again."""
        for r in self.s.rows("SELECT * FROM outbox WHERE tool='send_message' AND state IN ('waiting','intent')"):
            if r["versions"] != (new := self.versions(r["prospect_id"])):
                self._void(r, [f"written from {r['versions']}, now {new}"])
        self.s.run("UPDATE events SET state='new', retry_at=NULL WHERE kind='first_contact' AND state='parked'")
        live = {f"{p['id']}@{p['version']}" for p in self.r.all("product")}
        for m in self.s.rows("SELECT id, text FROM memory WHERE kind='approved_terms' AND forgotten_at IS NULL"):
            if not live & set(re.findall(r"[\w-]+@\d+", m["text"])):  # a discount on a price that is gone
                self.s.run("UPDATE memory SET forgotten_at=? WHERE id=?", self.now(), m["id"])

    # prospects
    def _prospect(self, st: Step) -> dict:
        p = self.s.row("SELECT * FROM prospects WHERE id=?", st.prospect)
        if not p:
            raise Refused("this event has no prospect")
        return p

    def stage(self, prospect_id: str, stage: str, reason: str) -> None:
        old = self.s.row("SELECT stage FROM prospects WHERE id=?", prospect_id)
        if not old or old["stage"] == stage:
            return
        if old["stage"] == "opted_out" and stage in ("declined", "disqualified", "with_owner", "silent"):
            last = self.s.row("SELECT p.opted_out_at o FROM messages m JOIN people p ON p.id=m.person_id WHERE m.prospect_id=? "
                              "AND m.direction='in' ORDER BY m.at DESC, m.rowid DESC LIMIT 1", prospect_id)
            if not last or last["o"]:  # nobody has written since, so the opt-out stays the last word
                return
        self.s.run("UPDATE prospects SET stage=?, stage_reason=?, updated=? WHERE id=?", stage, reason[:300], self.now(), prospect_id)
        n = self.s.row("SELECT COUNT(*) n FROM outbox WHERE tool='update_record' AND prospect_id=?", prospect_id)["n"]
        self.s.insert("outbox", key=f"record:{prospect_id}:{n + 1}", tool="update_record", agent="code", prospect_id=prospect_id,
                      args=j({"prospect": prospect_id, "stage": stage, "reason": reason[:300]}), state="intent", tier="act", at=self.now())

    def data(self, prospect_id: str, **more) -> None:
        old = json.loads(self.s.row("SELECT data FROM prospects WHERE id=?", prospect_id)["data"])
        self.s.run("UPDATE prospects SET data=? WHERE id=?", j(old | more), prospect_id)

    def _qualify(self, st, a):
        self._prospect(st)
        product = self._product(a["product"], live=True)
        person = self._person(st, a["person"])
        self.s.run("UPDATE prospects SET product=? WHERE id=?", product["id"], st.prospect)
        self.data(st.prospect, contact=person["id"])
        self.m.write("prospect", st.prospect, "line", a["line"], st.event["id"], st.agent["id"])
        self.stage(st.prospect, "qualified", a["reason"])
        self.add_event(f"first:{st.prospect}:{product['id']}", "first_contact", st.prospect, {"person": person["id"]})

    def _disqualify(self, st, a):
        self._prospect(st)
        self.stage(st.prospect, "disqualified", a["reason"])

    def _declined(self, st, a):
        self._prospect(st)
        self.stage(st.prospect, "declined", a["reason"])
        if self._left(st.prospect):
            self.drop_orders(st.prospect)
        self.s.run("UPDATE prospects SET next_follow_up=NULL WHERE id=?", st.prospect)

    def _opted_out(self, st, a):
        self.opt_out(st.prospect, [self._person(st, a["person"])["id"]], st.event["id"])

    def opt_out(self, prospect_id: str, people: list[str], source: str) -> None:
        """Permanent. Waiting mail to them is dropped in the same transaction."""
        with self.s.tx():
            for person in people:
                self.s.run("UPDATE people SET opted_out_at=?, opt_out_source=? WHERE id=? AND opted_out_at IS NULL",
                           self.now(), source, person)
                self._queue(f"opt-out:{person}", "record_opt_out", {"prospect": prospect_id, "person": person,
                                                                    "reason": f"Asked to be left alone, in {source}."})
                for r in self.s.rows("SELECT * FROM outbox WHERE prospect_id=? AND state IN ('waiting','intent') "
                                     "AND tool IN ('send_message','book_call')", prospect_id):
                    if json.loads(r["args"]).get("person") == person:
                        self._end(r["key"], "void", {"why": "the person opted out"})
                        self.s.run("UPDATE approvals SET state='void' WHERE key=? AND state='waiting'", r["key"])
            left = self.s.row("SELECT COUNT(*) n FROM people WHERE prospect_id=? AND opted_out_at IS NULL", prospect_id)["n"]
            contact = json.loads(self.s.row("SELECT data FROM prospects WHERE id=?", prospect_id)["data"]).get("contact")
            talks = self.s.row("SELECT 1 FROM people p JOIN messages m ON m.person_id=p.id AND m.direction='in' WHERE p.prospect_id=? "
                               "AND p.opted_out_at IS NULL", prospect_id)  # a colleague of theirs is still in talks with us
            if not left or contact in people or not contact and not talks:
                self.stage(prospect_id, "opted_out", "asked to be left alone")
                self.drop_orders(prospect_id)
                self.s.run("UPDATE prospects SET next_follow_up=NULL WHERE id=?", prospect_id)

    def _person(self, st: Step, id_: str) -> dict:
        x = self.s.row("SELECT * FROM people WHERE id=? AND prospect_id=?", id_, st.prospect)
        if not x:
            ids = [r["id"] for r in self.s.rows("SELECT id FROM people WHERE prospect_id=?", st.prospect)]
            raise Refused(f"{id_!r} is not a person of this prospect. People: {', '.join(ids)}")
        return x

    def _product(self, id_: str, live: bool = False) -> dict:
        try:
            p = self.r.get("product", id_)
        except RegistryError:
            raise Refused(f"no product {id_!r}. Products: {', '.join(self.r.ids('product'))}") from None
        if live and p["status"] != "live":
            raise Refused(f"{id_} is {p['status']}, not live")
        return p

    # messages
    def _pre_message(self, st, a):
        person = self._person(st, a["person"])
        if st.event["kind"] == "pilot_agreed" and self.s.row("SELECT 1 FROM outbox WHERE tool='order_pilot' AND event_id=? AND "
                                                             "state NOT IN ('refused','void')", st.event["id"]):
            raise Refused("the order is written and they hear from you when it is accepted, so send nothing here. You are finished")
        a["claims"] = [str(c) for c in a.get("claims") or []]
        a["_key"] = (f"first:{person['id']}:{self._prospect(st)['product']}" if st.event["kind"] == "first_contact"
                     else f"msg:{st.event['id']}:{person['id']}")
        done = self.s.row("SELECT state FROM outbox WHERE key=?", a["_key"])
        if done:
            if done["state"] in ("void", "refused"):
                raise Refused(f"a mail for this event was {done['state']} already")
            return a  # act() answers for it
        text = f"{a['subject']}\n{a['body']}"
        bad = self.p.check_contact(person["id"], st.prospect, st.event["kind"], st.agent["id"])
        bad += self.p.check_text(text, a["claims"], st.prospect, st.agent["id"])
        if re.search(r"\{\w*\}|\[(?:name|company|your [^\]]*)\]", text, re.I):
            bad.append("an empty slot is left in the text")
        if bad:
            raise Refused("; ".join(bad))
        others = self.s.row("SELECT 1 FROM people WHERE prospect_id=? AND opted_out_at IS NOT NULL", st.prospect)
        wrote = self.s.row("SELECT 1 FROM messages WHERE person_id=? AND direction='in'", person["id"])
        first = not self.s.row("SELECT 1 FROM messages WHERE person_id=?", person["id"])
        if first and st.event["kind"] != "first_contact":
            a["_tier"] = "wait"  # a first mail that is not the approved template
        if others and not wrote:
            a["_tier"] = "wait"  # a colleague asked us to stop: the owner decides on writing to someone new there
        if self.checker:
            ok, found = self.checker(st, text, self.p.products_for(st.prospect), a["claims"], self.p.terms(st.prospect))
            if ok is None:
                a["_tier"] = "wait"  # no second reader now, so a person reads it
            elif not ok:
                raise Refused("not supported by the product entry: " + "; ".join(found))
        return a

    def _sent(self, row, a, result):
        o = self.r.owner()
        product = self.s.row("SELECT product FROM prospects WHERE id=?", row["prospect_id"])["product"]
        version = f"{product}@{self.r.get('product', product)['version']}" if product else None
        self.s.insert("messages", _ignore=True, id=f"out:{row['key']}", prospect_id=row["prospect_id"], person_id=a["person"],
                      direction="out", subject=a["subject"], body=a["body"], at=self.now(), agent=row["agent"],
                      product_version=version, owner_version=f"{o['id']}@{o['version']}", claims=j(a.get("claims", [])))
        self._kept_promises(row, a["body"])
        p = self.s.row("SELECT stage, next_follow_up FROM prospects WHERE id=?", row["prospect_id"])
        if p["stage"] in ("new", "qualified"):
            self.stage(row["prospect_id"], "contacted", "first mail sent")
        if p["stage"] in ("new", "qualified", "contacted", "in_talks") and not p["next_follow_up"]:
            gap = max(self.p._values("min_gap_days", "value", row["agent"], product) or [3])
            self.s.run("UPDATE prospects SET next_follow_up=?, follow_up_note='no answer yet' WHERE id=?",
                       plus(self.now(), days=gap + 1), row["prospect_id"])

    def _kept_promises(self, row, body: str) -> None:
        """A promise the agent wrote but did not record. It is kept without a date: agents see it, and it wakes nobody."""
        ev = self.s.row("SELECT id, payload FROM events WHERE id=?", row["event_id"])
        source = (json.loads(ev["payload"] or "{}").get("mail_id") or ev["id"]) if ev else ""
        if self.s.row("SELECT 1 FROM memory WHERE scope='prospect' AND subject=? AND kind='commitment' AND source=? AND by_agent<>'code'",
                      row["prospect_id"], source):
            return
        for x in re.split(r"(?<=[.!?])\s+|\n+", body):
            if PROMISE.search(x) and not x.rstrip().endswith("?"):
                mine = [m["id"] for m in self.m.open_commitments(row["prospect_id"]) if m["by_agent"] == "code"]
                self.m.write("prospect", row["prospect_id"], "commitment", x.strip()[:160], f"out:{row['key']}", "code", status="open",
                             replaces=mine[0] if len(mine) >= 3 else None)  # the part of the promises is never cut, so it must stay small
                return

    # templates: the owner approves the text once, code fills it for each prospect
    def _pre_template(self, st, a):
        product = self._product(a["product"], live=True)
        a["claims"] = [str(c) for c in a.get("claims") or []]
        try:
            a["expected_reply_percent"] = float(str(a["expected_reply_percent"]).rstrip("% "))
        except ValueError:
            raise Refused("expected_reply_percent must be a number") from None
        text = f"{a['subject']}\n{a['body']}"
        slots = set(re.findall(r"\{(.*?)\}", text))
        bad = [f"unknown slot {{{x}}}" for x in slots - {"name", "company", "line"}]
        words = [w for ws in self.p._values("forbidden_words", "words", st.agent["id"], product["id"]) for w in ws]
        bad += check_message(text, [product], a["claims"], forbidden=words)
        if not bad and self.checker:
            ok, found = self.checker(st, text, [product], a["claims"], [])
            bad += [] if ok is not False else ["not supported by the product entry: " + "; ".join(found)]
        if bad:
            raise Refused("; ".join(bad))
        return a

    def _template(self, st, a):
        product = self._product(a["product"], live=True)
        for old in self.m.live("business", "templates", a["product"]):
            self.s.run("UPDATE memory SET status='replaced' WHERE id=?", old["id"])
        self.m.write("business", "templates", a["product"], j({k: a[k] for k in ("subject", "body", "claims")}),
                     f"{product['id']}@{product['version']}", st.agent["id"], status="approved")
        self.s.insert("forecasts", _ignore=True, id=f"template:{product['id']}:{slug(st.event['id'])}", subject=product["id"],
                      metric="reply_percent", predicted=a["expected_reply_percent"], made_at=self.now(), due=plus(self.now(), days=7))
        self.s.run("UPDATE events SET state='new', retry_at=NULL WHERE kind='first_contact' AND state='parked'")

    def template(self, product_id: str) -> dict | None:
        """The approved first mail, if it was approved for the entry that is live now."""
        live = f"{product_id}@{self.r.get('product', product_id)['version']}"
        rows = [m for m in self.m.live("business", "templates", product_id) if m["status"] == "approved" and m["source"] == live]
        return json.loads(rows[-1]["text"]) if rows else None

    # memory
    def _remember(self, st, a):
        self._prospect(st)
        try:
            replaces = int(a["replaces"]) if a.get("replaces") else None
            self.m.write("prospect", st.prospect, slug(a["kind"]) or "other", str(a["text"]),
                         st.payload.get("mail_id") or st.event["id"], st.agent["id"], replaces)
        except ValueError as exc:
            raise Refused(str(exc)) from None

    def _date(self, text: str) -> str:
        m = re.match(r"\d{4}-\d{2}-\d{2}", str(text))
        if not m or m.group(0) < self.now()[:10]:
            raise Refused("the date must be YYYY-MM-DD and not in the past")
        return m.group(0) + "T09:00:00Z"

    def _promise(self, st, a):
        self._prospect(st)
        sent = {f"out:{r['key']}" for r in self.s.rows("SELECT key FROM outbox WHERE event_id=? AND tool='send_message'", st.event["id"])}
        mine = next((m["id"] for m in self.m.open_commitments(st.prospect) if m["by_agent"] == "code" and m["source"] in sent), None)
        self.m.write("prospect", st.prospect, "commitment", str(a["text"]), st.payload.get("mail_id") or st.event["id"],
                     st.agent["id"], status="open", due=self._date(a["due"]), replaces=mine)  # the agent's own words, with a date, win

    def _promise_kept(self, st, a):
        if not self.m.close_commitment(a["id"], st.prospect):
            raise Refused(f"no promise {a['id']} here")

    def _follow_up(self, st, a):
        self._prospect(st)
        self.s.run("UPDATE prospects SET next_follow_up=?, follow_up_note=? WHERE id=?", self._date(a["date"]), a["note"][:300], st.prospect)

    def _lesson(self, st, a):
        self.m.write("business", "lessons", "lesson", str(a["text"])[:400], st.event["id"], st.agent["id"])

    # calls, terms and pilots
    def passed(self, slot: str) -> bool:
        at = slot_time(slot)
        return at is not None and at <= parse(self.now())

    def _pre_call(self, st, a):
        person = self._person(st, a["person"])
        if person["opted_out_at"]:
            raise Refused(f"{person['name']} asked to be left alone (rule R1)")
        slots = [str(x) for x in self.s.get_meta("calendar_slots", []) if not self.passed(x)]
        if a["slot"] not in slots and not self.s.row("SELECT 1 FROM outbox WHERE tool='book_call' AND prospect_id=? AND state NOT IN "
                                                     "('refused','void')", st.prospect):
            raise Refused(f"that time is not free. Free: {', '.join(slots) or 'none'}")
        return a

    def _booked(self, row, a, result):
        self.s.set_meta("calendar_slots", [x for x in self.s.get_meta("calendar_slots", []) if str(x) != a["slot"]])
        self.data(row["prospect_id"], call=f"{a['slot']} with {a['person']}: {a['topic']}")
        self.stage(row["prospect_id"], "call_booked", f"call at {a['slot']}")
        self.s.run("UPDATE prospects SET next_follow_up=NULL WHERE id=?", row["prospect_id"])

    def _pre_discount(self, st, a):
        self._prospect(st)
        try:
            a["percent"] = float(str(a["percent"]).rstrip("% "))
        except ValueError:
            raise Refused("percent must be a number") from None
        if not 0 < a["percent"] <= 100:
            raise Refused("percent must be between 0 and 100")
        return a

    def _discount(self, st, a):
        p = self._prospect(st)
        product = self._product(p["product"] or "", live=True)
        lines = [f"{x['id']}: {round(x['amount'] * (1 - a['percent'] / 100), 2):g} {product['offer']['currency']} per {x['unit']}"
                 for x in product["offer"]["prices"]]
        self.m.write("prospect", st.prospect, "approved_terms", f"The owner approved a {a['percent']:g}% discount on "
                     f"{product['id']}@{product['version']}: {'; '.join(lines)}", f"approval of {st.event['id']}", "owner")

    def _to_pilot(self, st, a):
        product = self._prospect(st)["product"]
        self._person(st, a["agreed_by"])
        self.stage(st.prospect, "pilot_agreed", a["summary"])
        self.add_event(f"agreed:{st.event['id']}:{product or 'open'}", "pilot_agreed", st.prospect,  # one mail may order two products
                       {"person": a["agreed_by"], "summary": a["summary"], "mail_id": st.payload.get("mail_id"), "product": product})

    def _pre_order(self, st, a):
        p = self._prospect(st)
        product = self._product(p["product"] or "", live=True)
        orders = json.loads(p["data"]).get("orders", {})
        if a["kind"] not in ("new_product", "change"):
            raise Refused("kind must be new_product or change")
        if a["kind"] == "change":
            if not a.get("product_ref"):
                raise Refused("a change needs product_ref, the service we built before. A first order is new_product")
            a["_key"] = f"change:{st.prospect}:{slug(st.event['id'])}"
        else:
            if a.pop("product_ref", None):
                raise Refused("a new_product order has no product_ref")
            a["_key"] = f"pilot:{st.prospect}:{product['id']}"
            if self.s.row("SELECT 1 FROM outbox WHERE key=?", a["_key"]) is None:
                busy = self._open_pilots(product["id"])
                if busy >= product["capacity"]["pilots_at_once"]:
                    a["note"] = f"{busy} pilot already open, the entry allows {product['capacity']['pilots_at_once']} at once"
        a.update(channel=product["delivery_channel"]["kind"], sold_product=product["id"], client_name=p["company"],
                 order_id=f"ord-{slug(st.prospect)}-{slug(a['_key'].split(':')[-1])}")
        return a

    def _open_pilots(self, product_id: str) -> int:
        n = 0
        for r in self.s.rows("SELECT o.key, o.state, p.data FROM outbox o JOIN prospects p ON p.id=o.prospect_id WHERE "
                             "o.key LIKE 'pilot:%' AND p.product=? AND o.state NOT IN ('refused','void')", product_id):
            n += json.loads(r["data"]).get("orders", {}).get(r["key"], "open") not in DONE_ORDERS
        return n

    def _ordered(self, row, a, result):
        if result.get("accepted") is not True:
            raise Refused(f"the delivery service did not accept it: {str(result)[:150]}")
        orders = json.loads(self.s.row("SELECT data FROM prospects WHERE id=?", row["prospect_id"])["data"]).get("orders", {})
        self.data(row["prospect_id"], orders=orders | {row["key"]: "accepted"})
        self.stage(row["prospect_id"], "pilot_ordered", f"order {a['order_id']}")
        self.add_event(f"status:{row['key']}:accepted", "pilot_status", row["prospect_id"],
                       {"order": row["key"], "status": "accepted", "request": a["request_text"],
                        "means": "Every approval it needed is given and the work can start. Nothing waits for the owner any more."})

    def _handed(self, row, a, result):
        self.stage(row["prospect_id"], "with_owner", a["reason"])

    # registry changes
    def _owner_said(self, st, *figures):
        if st.event["kind"] != "owner_message":
            raise Refused("only the owner's own message can change an entry")
        text = st.payload.get("body", "").replace(",", "")
        for f in figures:
            if not re.search(rf"(?<![\d.]){re.escape(f'{float(f):g}')}(?:\.0+)?(?![\d]|\.\d)", text):
                raise Refused(f"the owner's message does not say {f}")

    def _pre_price(self, st, a):
        try:
            a["amount"] = float(a["amount"])
        except (TypeError, ValueError):
            raise Refused("amount must be a number") from None
        self._owner_said(st, a["amount"])
        ids = [x["id"] for x in self._product(a["product"])["offer"]["prices"]]
        if a["price"] not in ids:
            raise Refused(f"no price {a['price']!r}. Prices: {', '.join(ids)}")
        return a

    def _set_price(self, st, a):
        p = self._product(a["product"])
        amount = int(a["amount"]) if a["amount"] == int(a["amount"]) else a["amount"]
        if any(x["id"] == a["price"] and x["amount"] == amount for x in p["offer"]["prices"]):
            return "already so"  # a replayed step
        prices = [x | {"amount": amount} if x["id"] == a["price"] else x for x in p["offer"]["prices"]]
        new = self.r.update("product", p["id"], {"offer": {"prices": prices}}, self.r.owner()["id"], st.payload.get("body", "")[:200])
        return f"{p['id']} is now version {new['version']}"

    def _pre_status(self, st, a):
        self._owner_said(st)
        if self._product(a["product"])["status"] == a["status"]:
            raise Refused("already so")
        return a

    def _set_status(self, st, a):
        try:
            self.r.update("product", a["product"], {"status": a["status"]}, self.r.owner()["id"], st.payload.get("body", "")[:200])
        except RegistryError as exc:
            raise Refused(str(exc)) from None

    def _pre_owner_rule(self, st, a):
        self._owner_said(st)
        c = a.get("check") or {}
        self._owner_said(st, *[c[k] for k in ("value", "usd") if isinstance(c.get(k), (int, float))])
        return self._pre_rule(st, a)

    def _pre_rule(self, st, a):
        """Fails now when the entry would fail its schema, so the owner never approves a rule that cannot be stored."""
        if isinstance(a.get("check"), dict) and a["check"].get("type") == "built_in":
            raise Refused("a built_in check cannot be added")
        self._rules_with(a)
        return a

    def _rules_with(self, a) -> tuple[list[dict], str]:
        o = self.r.owner()
        known = {r["id"]: r for r in o["rules"]}
        id_ = a.get("id") or f"R{max([int(m.group(1)) for r in known if (m := re.match(r'R(\d+)$', r))] or [0]) + 1}"
        if a.get("id") and id_ not in known:
            raise Refused(f"no rule {id_!r}")
        if known.get(id_, {}).get("check", {}).get("type") == "built_in":
            raise Refused(f"{id_} is held in code and cannot be changed")
        rule = {"id": id_, "text": a["text"], "owner": o["id"], "scope": a["scope"], "since": self.now()[:10]}
        if a.get("check"):
            rule["check"] = a["check"]
        rules = [rule if r["id"] == id_ else r for r in o["rules"]] + ([] if id_ in known else [rule])
        try:
            self.r.check("owner", o | {"rules": rules})
        except RegistryError as exc:
            raise Refused(str(exc)) from None
        return rules, id_

    def _apply_rule(self, st, a):
        with self.r.changing():
            return self._write_rule(a)

    def _write_rule(self, a):
        o = self.r.owner()
        if any(r["text"] == a["text"] and r["scope"] == a["scope"] and r.get("check") == (a.get("check") or None) for r in o["rules"]):
            return "already so"  # a replayed step
        rules, id_ = self._rules_with(a)
        self.r.update("owner", o["id"], {"rules": rules}, o["id"], f"{id_}, said by {a.get('said_by', o['name'])}")
        return f"rule {id_} is live"
