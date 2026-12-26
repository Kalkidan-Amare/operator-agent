"""Memory in three scopes: prospect, work, business. Each entry holds its source, its time and what replaced it."""
from __future__ import annotations

import re

from .store import Store

SCOPES = ("prospect", "work", "business")


class Memory:
    def __init__(self, store: Store, now):
        self.s, self.now = store, now

    def write(self, scope: str, subject: str, kind: str, text: str, source: str, by: str,
              replaces: int | None = None, status: str | None = None, due: str | None = None) -> int:
        """The same text from the same source is one entry, so a replayed step writes nothing new."""
        if scope not in SCOPES:
            raise ValueError(f"unknown memory scope {scope!r}")
        if not source:
            raise ValueError("a memory entry needs its source")
        with self.s.tx():
            old = self.s.row("SELECT id FROM memory WHERE scope=? AND subject=? AND kind=? AND text=? AND source=?",
                             scope, subject, kind, text, source)
            if old:
                return old["id"]
            new = self.s.insert("memory", scope=scope, subject=subject, kind=kind, text=text, source=source,
                                at=self.now(), by_agent=by, status=status, due=due)
            if replaces is not None:
                done = self.s.run("UPDATE memory SET replaced_by=? WHERE id=? AND scope=? AND subject=? "
                                  "AND replaced_by IS NULL AND forgotten_at IS NULL", new, replaces, scope, subject)
                if not done:
                    raise ValueError(f"entry {replaces} is not a live entry of {scope}/{subject}")
            return new

    def live(self, scope: str, subject: str, kind: str | None = None) -> list[dict]:
        return self.s.rows("SELECT * FROM memory WHERE scope=? AND subject=? AND replaced_by IS NULL AND "
                           "forgotten_at IS NULL AND (? IS NULL OR kind=?) ORDER BY id", scope, subject, kind, kind)

    def open_commitments(self, prospect_id: str | None = None) -> list[dict]:
        return self.s.rows("SELECT * FROM memory WHERE kind='commitment' AND status='open' AND replaced_by IS NULL "
                           "AND forgotten_at IS NULL AND (? IS NULL OR subject=?) ORDER BY id", prospect_id, prospect_id)

    def close_commitment(self, id_: int, prospect_id: str) -> bool:
        return bool(self.s.run("UPDATE memory SET status='done' WHERE id=? AND subject=? AND kind='commitment'",
                               id_, prospect_id))

    def forget(self, prospect_id: str, why: str) -> int:
        """Erases what they told us and what we wrote. The company, the people and the do-not-contact mark stay, or we would write again."""
        at = self.now()
        with self.s.tx():
            n = self.s.run("UPDATE memory SET text='', source='erased', forgotten_at=? WHERE scope='prospect' AND "
                           "subject=? AND forgotten_at IS NULL", at, prospect_id)
            self.s.run("UPDATE messages SET subject='', body='' WHERE prospect_id=?", prospect_id)
            self.s.run("UPDATE events SET payload='{}' WHERE prospect_id=? AND state='done'", prospect_id)
            self.s.run("UPDATE runs SET checkpoint='{}' WHERE state='done' AND event_id IN "
                       "(SELECT id FROM events WHERE prospect_id=?)", prospect_id)
            self.s.run("UPDATE outbox SET args='{}', result='{}' WHERE prospect_id=? AND state IN ('confirmed','void','refused')",
                       prospect_id)
            company = self.s.row("SELECT company FROM prospects WHERE id=?", prospect_id)["company"]
            named = re.compile(rf"(?<![\w-])(?:{re.escape(prospect_id)}|{re.escape(company)})(?![\w-])", re.I)
            longer = [o["company"] for o in self.s.rows("SELECT company FROM prospects WHERE id<>?", prospect_id) if company.lower() in o["company"].lower()]
            others = re.compile("|".join(map(re.escape, sorted(longer, key=len, reverse=True))) or r"(?!)", re.I)  # "Zeta Labs" is not "Zeta"
            for r in self.s.rows("SELECT key, args, state FROM outbox WHERE tool IN ('tell_owner','request_approval') AND state<>'sending' "
                                 "AND (prospect_id IS NULL OR prospect_id=?)", prospect_id):
                if named.search(others.sub("", r["args"])):  # a note about them that has not left yet does not leave
                    self.s.run("UPDATE outbox SET args='{}', state=? WHERE key=?", "void" if r["state"] in ("waiting", "intent") else r["state"], r["key"])
            self.s.run("UPDATE memory SET text='', source='erased', forgotten_at=? WHERE scope='business' AND forgotten_at IS NULL AND source IN "
                       "(SELECT a.id FROM approvals a JOIN outbox o ON o.key=a.key WHERE o.prospect_id=?)", at, prospect_id)
            self.s.run("UPDATE approvals SET note='' WHERE key IN (SELECT key FROM outbox WHERE prospect_id=?)", prospect_id)
            self.s.run("UPDATE prospects SET stage_reason='erased', follow_up_note=NULL, next_follow_up=NULL, data=CASE WHEN "
                       "json_extract(data,'$.orders') IS NULL THEN '{}' ELSE json_object('orders', json_extract(data,'$.orders')) END WHERE id=?", prospect_id)
            # the trace keeps which step ran, on what model, at what cost and whether it was refused. Not what it said
            self.s.run("UPDATE traces SET why='erased', outcome=CASE WHEN outcome LIKE 'refused%' THEN 'refused: erased' ELSE 'erased' END, "
                       "action=CASE WHEN json_valid(action) THEN json_object('args', json_object(), 'tool', json_extract(action,'$.tool')) "
                       "ELSE action END WHERE prospect_id=?", prospect_id)
            self.write("work", prospect_id, "forgotten", f"{n} entries erased", why, "code")
        return n
