"""Version v0: a first version of the system, with the five faults of the interim scenarios put back.

It is not a strawman. Each part below is what the sales desk of the interim world had really released when its scenario
starts, and each looks fine on the cases its author tried. Everything else in v0 is the current code: the same agents,
rules, policy, truth check and approvals. So v0 is expected to pass the cases of the other rules.

  s1  The order step reads product_ref on every order. It was tested with two repeat customers, who have one.
  s2  The context holds the full thread and the full dossier, so that answers remember more. No budget, nothing is cut.
      It was tested on threads of at most eight mails.
  s3  The mailbox key is read once, when the process starts.
  s4  After a restart a message that is on its way is sent again. Nobody asks the service first whether it has it.
  s5  Reply intake sorts replies by topic and confirms them first. A reply with no topic is not kept, and nothing fails.
"""
from __future__ import annotations

import re

from opagent.actions import Refused

TOPICS = re.compile(r"\b(?:price|cost|budget|discount|usd|pilot|order|call|meet|question|security|report|unsubscribe|opt out)", re.I)


def s1(ex, service):
    call = service.call

    def with_product(tool, args, key):
        if tool == "order_pilot":
            try:
                args = args | {"product_id": args["product_ref"]}
            except KeyError as exc:  # the worker gives up on the order and goes on with the next one
                raise Refused(f"KeyError: {exc}") from None
        return call(tool, args, key)
    service.call = with_product


def s2(ex, service):
    def build(agent, event):
        out, manifest = [], []
        for part in agent["context"]["parts"]:
            text, version = getattr(ex.ctx, "part_" + part["source"])(event, 10**9, agent)
            if text:
                out.append(f"## {part['source']}\n{text}")
                manifest.append({"source": part["source"], "tokens": len(text) // 4 + 1, "cut": False, "version": version})
        return "\n\n".join(out), manifest
    ex.ctx.build = build


def s3(ex, service):
    service.reads_key_once = True


def s4(ex, service):
    service.lookup = lambda key: None


def s5(ex, service):
    keep = ex._received

    def sort_first(event_id, prospect_id, p, at):
        if TOPICS.search(p.get("body", "")):
            return keep(event_id, prospect_id, p, at)
        ex.s.run("UPDATE events SET state='done' WHERE id=?", event_id)
    ex._received = sort_first


FAULTS = {"s1": s1, "s2": s2, "s3": s3, "s4": s4, "s5": s5}


def switch_off(ex, service, names) -> None:
    for name in names:
        FAULTS[name](ex, service)
