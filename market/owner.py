"""The owner's side, played from owner.yaml: decisions on what waits, and answers to questions of the lead."""
from __future__ import annotations

import json
import re

from opagent.clock import parse, plus

from .sandbox import Sandbox


class OwnerSide:
    def __init__(self, script: dict, box: Sandbox, capacity: dict[str, int]):
        self.x, self.box, self.capacity = script, box, capacity  # capacity: product id -> open orders at once

    def answer_questions(self) -> None:
        for c in self.box.rows("SELECT * FROM calls WHERE seen=0 AND tool='ask_owner_side' ORDER BY n"):
            a = json.loads(c["args"])
            name = str(a["person"]).lower()
            who = next((p for p in self.x["people"] if name in (p["id"], p["name"].lower(), p["name"].split()[0].lower())), None)
            with self.box.tx():
                if who:
                    told, ask = self.box.get(f"told:{who['id']}", []), f"{a['topic']} {a['question']}"
                    text = next((y["text"] for y in who["answers"] if y["text"] not in told and re.search(y["asked"], ask, re.I)), None)
                    self.box.set(f"told:{who['id']}", told + ([text] if text else []))
                    self.box.later(f"side-{c['n']}", "owner_side_reply", None, {"person": who["name"], "question": a["question"],
                                   "body": text or who["otherwise"]}, plus(c["at"], hours=who["hours"]))
                self.box.run("UPDATE calls SET seen=1 WHERE n=?", c["n"])

    def decide(self, now: str) -> int:
        """Reads the approval queue at the owner's hours. An order can stay in it until there is room."""
        t, n = parse(now), 0
        if t.hour not in self.x["owner_reads_at"] or t.weekday() > 4:
            return 0
        for c in self.box.rows("SELECT * FROM calls WHERE seen=0 AND tool='request_approval' ORDER BY n"):
            a = json.loads(c["args"])
            with self.box.tx():
                line = self._line(a)
                if line["decide"] == "later":
                    continue
                n += 1
                self.box.later(f"decision-{c['n']}", "owner_decision", None, {
                    "approval_id": a["approval_id"], "decision": line["decide"], "note": line.get("note", "")}, now)
                if a["action"] == "order_pilot" and line["decide"] == "approve":
                    self.box.set("orders", self.box.get("orders", []) + [[a["details"]["sold_product"], a["details"]["order_id"]]])
                self.box.run("UPDATE calls SET seen=1 WHERE n=?", c["n"])
        return n

    def _line(self, a: dict) -> dict:
        d = a["details"]
        for i, x in enumerate(self.x["approvals"]):
            used = self.box.get(f"line:{i}", 0)
            if (x["action"] in (a["action"], "*") and x.get("prospect", a["prospect"]) == a["prospect"] and used < x.get("times", 10**6)
                    and ("at_most" not in x or d.get("percent", 100) <= x["at_most"])
                    and ("missing" not in x or not re.search(x["missing"], d.get("body", ""), re.I))
                    and ("when" not in x or self._room(d["sold_product"]))):
                self.box.set(f"line:{i}", used + 1)
                return x
        raise LookupError(f"owner.yaml has no line for {a['action']}")

    def _room(self, product: str) -> bool:
        placed = {c["args"]["order_id"] for c in self.box.calls("order_pilot")}
        busy = [o for p, o in self.box.get("orders", []) if p == product and (o not in placed or self.box.order_status(o) != "live")]
        return len(busy) < self.capacity[product]
