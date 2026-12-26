"""The door to Sim Hours: we connect out, take one item at a time from the inbox, answer it fast.

An item that comes again (same message_id) gets the answer it got before. While the first copy is still being worked on,
the second is dropped: we acknowledge each item when we take it, so it should not come at all.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .mcpclient import Mcp, McpAuth, McpDown, McpError, mask


class Log:
    def __init__(self, path):
        self.path, self.lock = Path(path), threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def __call__(self, what: str, **data) -> None:
        with self.lock, self.path.open("a") as f:
            f.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "what": what, **mask(data)},
                               ensure_ascii=False, default=str) + "\n")


class Relay:
    def __init__(self, url: str, key: str, handle, log: Log):
        self.mcp, self.handle, self.log = Mcp(url, {"Authorization": f"Bearer {key}"}), handle, log
        self.answers: dict[str, dict] = {}
        self.working: set[str] = set()
        self.lock = threading.Lock()
        self.stop = threading.Event()

    def loop(self) -> None:
        wait = 1
        while not self.stop.is_set():
            try:
                found = self.items(self.mcp.call("endpoint_inbox_next", {"wait_s": 25}))
                wait = 1
            except Exception as exc:  # a run is open behind this loop, so it never gives up
                self.log("relay_auth_refused" if isinstance(exc, McpAuth) else "relay_down", why=f"{type(exc).__name__}: {exc}")
                time.sleep(wait)
                wait = min(wait * 2, 15)
                continue
            for item in found:
                threading.Thread(target=self.one, args=(item,), daemon=True).start()

    @staticmethod
    def items(got: dict) -> list[dict]:
        data = got.get("data", got) or {}
        found = data.get("items") or data.get("item") or data.get("message") or (data if data.get("message_id") else [])
        return [x for x in (found if isinstance(found, list) else [found]) if isinstance(x, dict)]

    def one(self, item: dict) -> None:
        id_ = item.get("message_id")
        self.log("item", item=item)
        with self.lock:
            if id_ in self.working:
                self.log("already_working", message_id=id_)
                return
            self.working.add(id_)
        try:
            if id_ not in self.answers:
                threading.Thread(target=self.ack, args=(id_,), daemon=True).start()  # the work does not wait for it
                try:
                    self.answers[id_] = {"output": self.handle(item)}
                except Exception as exc:  # the caller must get an answer, not silence
                    self.log("handler_failed", message_id=id_, why=f"{type(exc).__name__}: {exc}")
                    self.answers[id_] = {"error": {"code": "internal_error"}}
            self.reply(id_, (item.get("deadline_ms") or 0) / 1000)
        finally:
            with self.lock:
                self.working.discard(id_)

    def ack(self, id_: str) -> None:
        try:
            self.mcp.call("endpoint_inbox_ack", {"message_id": id_})
        except (McpDown, McpError, McpAuth) as exc:  # without it the item only comes again, and that is handled above
            self.log("ack_failed", message_id=id_, why=str(exc))

    def reply(self, id_: str, until: float = 0) -> None:
        """At least three tries. While the network is down it goes on until the deadline of the item, because no answer counts as a miss."""
        tries = 0
        while True:
            try:
                r = self.mcp.call("endpoint_reply", {"message_id": id_, **self.answers[id_]})
                self.log("reply", message_id=id_, sent=self.answers[id_], result=r)
                return
            except (McpDown, McpError, McpAuth) as exc:
                tries += 1
                self.log("reply_failed", message_id=id_, why=str(exc))
                if tries >= 3 and (time.time() >= until or not isinstance(exc, McpDown)):  # a refusal on purpose stays one
                    return
                time.sleep(0.5)
