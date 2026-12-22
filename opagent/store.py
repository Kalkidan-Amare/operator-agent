"""Runtime state in one SQLite file: events, runs (checkpoints), outbox, approvals, memory, messages, traces."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, fingerprint TEXT UNIQUE, kind TEXT, prospect_id TEXT,
  payload TEXT, at TEXT, state TEXT DEFAULT 'new', attempts INTEGER DEFAULT 0, retry_at TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS prospects(id TEXT PRIMARY KEY, company TEXT, product TEXT, stage TEXT DEFAULT 'new',
  stage_reason TEXT, next_follow_up TEXT, follow_up_note TEXT, updated TEXT, data TEXT DEFAULT '{}');
CREATE TABLE IF NOT EXISTS people(id TEXT PRIMARY KEY, prospect_id TEXT, name TEXT, role TEXT, address TEXT,
  opted_out_at TEXT, opt_out_source TEXT);
CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY, prospect_id TEXT, person_id TEXT, direction TEXT, subject TEXT,
  body TEXT, at TEXT, agent TEXT, product_version TEXT, owner_version TEXT, claims TEXT DEFAULT '[]');
CREATE TABLE IF NOT EXISTS outbox(key TEXT PRIMARY KEY, tool TEXT, agent TEXT, prospect_id TEXT, args TEXT,
  state TEXT, tier TEXT, result TEXT, at TEXT, done_at TEXT, tries INTEGER DEFAULT 0, retry_at TEXT, versions TEXT, event_id TEXT);
CREATE TABLE IF NOT EXISTS approvals(id TEXT PRIMARY KEY, key TEXT UNIQUE, state TEXT DEFAULT 'waiting', why TEXT,
  note TEXT, at TEXT, decided_at TEXT);
CREATE TABLE IF NOT EXISTS memory(id INTEGER PRIMARY KEY, scope TEXT, subject TEXT, kind TEXT, text TEXT, source TEXT,
  at TEXT, by_agent TEXT, replaced_by INTEGER, forgotten_at TEXT, status TEXT, due TEXT);
CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, event_id TEXT UNIQUE, agent TEXT, agent_version TEXT, state TEXT,
  turn INTEGER DEFAULT 0, checkpoint TEXT DEFAULT '{}', started TEXT, ended TEXT);
CREATE TABLE IF NOT EXISTS traces(seq INTEGER PRIMARY KEY, at TEXT, run_id TEXT, event_id TEXT, trigger TEXT, agent TEXT,
  prospect_id TEXT, step TEXT, context TEXT, model TEXT, tokens_in INTEGER DEFAULT 0, tokens_out INTEGER DEFAULT 0,
  cost_usd REAL DEFAULT 0, action TEXT, tier TEXT, outcome TEXT, why TEXT);
CREATE TABLE IF NOT EXISTS forecasts(id TEXT PRIMARY KEY, subject TEXT, metric TEXT, predicted REAL, actual REAL,
  made_at TEXT, due TEXT, scored_at TEXT, change TEXT);
CREATE TABLE IF NOT EXISTS registry_versions(kind TEXT, id TEXT, version INTEGER, hash TEXT, body TEXT, at TEXT,
  PRIMARY KEY(kind, id, version, hash));
CREATE INDEX IF NOT EXISTS i_mem ON memory(scope, subject);
CREATE INDEX IF NOT EXISTS i_msg ON messages(prospect_id, at);
"""


def j(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._depth = 0
        self.db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")  # a send record must survive a power cut
        self.db.executescript(SCHEMA)

    @contextmanager
    def tx(self):
        """All writes inside commit together or not at all. Nested use joins the outer one."""
        with self._lock:
            if self._depth == 0:
                self.db.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield self
            except BaseException:
                self._depth -= 1
                if self._depth == 0:
                    self.db.execute("ROLLBACK")
                raise
            self._depth -= 1
            if self._depth == 0:
                self.db.execute("COMMIT")

    def run(self, sql: str, *args) -> int:
        with self._lock:
            return self.db.execute(sql, args).rowcount

    def rows(self, sql: str, *args) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def row(self, sql: str, *args) -> dict | None:
        found = self.rows(sql, *args)
        return found[0] if found else None

    def insert(self, table: str, _ignore: bool = False, **cols) -> int | None:
        """Returns the row id, or None when _ignore is set and the row was already there."""
        names = ",".join(cols)
        with self._lock:
            cur = self.db.execute(f"INSERT {'OR IGNORE ' if _ignore else ''}INTO {table}({names}) "
                                  f"VALUES ({','.join('?' * len(cols))})", tuple(cols.values()))
            return cur.lastrowid if cur.rowcount else None

    def get_meta(self, k: str, default=None):
        r = self.row("SELECT v FROM meta WHERE k=?", k)
        return json.loads(r["v"]) if r else default

    def set_meta(self, k: str, v) -> None:
        self.run("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", k, j(v))
