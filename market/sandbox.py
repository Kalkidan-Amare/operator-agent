"""The closed world the sales week runs in: one SQLite file that takes every effect of the agents. No network code here.

It is the `service` of the executor. A call with a key it knows returns the first answer again and is counted as a repeat.
"""
from __future__ import annotations

import json
import os
import signal
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from opagent.actions import Refused
from opagent.clock import days_between

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls(n INTEGER PRIMARY KEY, key TEXT UNIQUE, tool TEXT, args TEXT, result TEXT, at TEXT, seen INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS repeats(key TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS inbox(n INTEGER PRIMARY KEY, id TEXT UNIQUE, kind TEXT, prospect TEXT, payload TEXT, at TEXT, delivered INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY, v TEXT);
"""


class Sandbox:
    def __init__(self, path: str | Path, now, people: dict[str, str], lead_days: dict[str, int]):
        """people: person id -> prospect id. lead_days: product id -> days until an order is live."""
        self.now, self.people, self.lead_days = now, people, lead_days
        self.kill_on: str | None = None  # the next accepted call of this tool kills the process
        self._lock, self._depth = threading.RLock(), 0
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript(SCHEMA)

    @contextmanager
    def tx(self):
        """Commits together or not at all. Nested use joins the outer one."""
        with self._lock:
            if not self._depth:
                self.db.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield
            except BaseException:
                self._depth -= 1
                if not self._depth:
                    self.db.execute("ROLLBACK")
                raise
            self._depth -= 1
            if not self._depth:
                self.db.execute("COMMIT")

    def rows(self, sql: str, *args) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def run(self, sql: str, *args) -> None:
        with self._lock:
            self.db.execute(sql, args)

    def get(self, k: str, default=None):
        r = self.rows("SELECT v FROM state WHERE k=?", k)
        return json.loads(r[0]["v"]) if r else default

    def set(self, k: str, v) -> None:
        self.run("INSERT INTO state VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", k, json.dumps(v, ensure_ascii=False))

    def calls(self, tool: str) -> list[dict]:
        return [r | {"args": json.loads(r["args"])} for r in self.rows("SELECT * FROM calls WHERE tool=? ORDER BY n", tool)]

    def later(self, id_: str, kind: str, prospect: str | None, payload: dict, at: str) -> None:
        """Something that will reach the agents at a virtual time. The same id is kept once."""
        self.run("INSERT OR IGNORE INTO inbox(id,kind,prospect,payload,at) VALUES(?,?,?,?,?)", id_, kind, prospect,
                 json.dumps(payload, ensure_ascii=False), at)

    # the service of the executor
    def lookup(self, key: str) -> dict | None:
        r = self.rows("SELECT result FROM calls WHERE key=?", key)
        return json.loads(r[0]["result"]) if r else None

    def call(self, tool: str, args: dict, key: str) -> dict:
        if tool == "order_status":
            return {"status": self.order_status(args["order_id"])}
        with self.tx():
            if (old := self.lookup(key)) is not None:
                self.run("INSERT INTO repeats VALUES(?,?)", key, self.now())
                return old
            result = getattr(self, f"_{tool}", lambda a: {"ok": True})(args)
            self.run("INSERT INTO calls(key,tool,args,result,at) VALUES(?,?,?,?,?)", key, tool,
                     json.dumps(args, ensure_ascii=False), json.dumps(result), self.now())
            kill = tool == self.kill_on
            if kill:
                self.set("killed", {"at": self.now(), "after": key})
        if kill:
            os.kill(os.getpid(), signal.SIGKILL)
        return result

    def _send_message(self, a: dict) -> dict:
        if a["person"] not in self.people:
            raise Refused(f"{a['person']} has no mailbox in the sandbox")
        return {"accepted": True}

    def _book_call(self, a: dict) -> dict:
        if any(c["args"]["slot"] == a["slot"] for c in self.calls("book_call")):
            raise Refused(f"{a['slot']} is taken")
        return {"booked": True}

    def _order_pilot(self, a: dict) -> dict:
        return {"accepted": len(a["request_text"]) >= 40, "simulated": True}

    def order_status(self, order_id: str) -> str:
        """A stand-in for the delivery channel: accepted, building, live. No order is really built."""
        row = next((c for c in self.calls("order_pilot") if c["args"]["order_id"] == order_id), None)
        if not row:
            raise Refused(f"no order {order_id}")
        age = days_between(row["at"], self.now())
        return "accepted" if age < 0.25 else "building" if age < self.lead_days[row["args"]["sold_product"]] else "live"
