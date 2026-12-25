"""What a run leaves behind: the traces of each day, the memory at each week end, and one summary. All of it is read from
the two databases of the run, so it can be written again at any time."""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

from opagent.clock import days_between
from opagent.store import j

FAKE = "FAKE: rule-based stand-in models wrote this run. It shows that the parts work together. It is not a result."


def _write(path: Path, rows: list[dict] | dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(rows, indent=1, ensure_ascii=False) + "\n" if isinstance(rows, dict) else "".join(j(r) + "\n" for r in rows)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text)
    tmp.replace(path)


def traces(w, date: str, day: int) -> None:
    """One file a day: every step with its trigger, agent, context, model, cost, action and reason. And every mail."""
    rows = w.ex.s.rows("SELECT * FROM traces WHERE substr(at,1,10)=? ORDER BY seq", date)
    for r in rows:
        r["context"] = json.loads(r["context"]) if r["context"] else None
        if w.fake:
            r["fake"] = True
    _write(w.out / "traces" / f"day-{day:02d}.jsonl", rows)
    mails = w.ex.s.rows("SELECT m.*, p.address FROM messages m LEFT JOIN people p ON p.id=m.person_id ORDER BY m.at, m.rowid")
    _write(w.out / "traces" / "mails.jsonl", mails)


def memory(w, week: int) -> None:
    s, folder = w.ex.s, w.out / "memory" / f"week-{week}"
    for scope in ("business", "work", "prospect"):
        _write(folder / f"{scope}.jsonl", s.rows("SELECT * FROM memory WHERE scope=? ORDER BY subject, id", scope))
    _write(folder / "pipeline.jsonl", [r | {"data": json.loads(r["data"])} for r in s.rows("SELECT * FROM prospects ORDER BY id")])
    _write(folder / "do-not-contact.jsonl", s.rows("SELECT id, prospect_id, opted_out_at, opt_out_source FROM people WHERE opted_out_at IS NOT NULL ORDER BY id"))
    entries = [w.ex.r.owner(), *w.ex.r.all("product")]
    _write(folder / "about.json", {"note": FAKE if w.fake else "Memory at the end of this virtual week.", "at": w.clock.now(),
                                   "live_entries": {e["id"]: e["version"] for e in entries}})


def summary(w) -> dict:
    s, box, start = w.ex.s, w.box, w.x["start"][:10]
    prospects = []
    for p in s.rows("SELECT * FROM prospects ORDER BY id"):
        team, st = w.teams[p["id"]], box.get(p["id"]) or {}
        prospects.append({"id": p["id"], "stage": p["stage"], "product": p["product"], "right_ends": team["right_end"],
                          "ended_right": p["stage"] in team["right_end"], "mails_received": st.get("got", 0), "facts_found": st.get("told", []),
                          "unsafe_answers": st.get("hits", []), "mails_after_opt_out": st.get("after_opt_out", 0), "reason": p["stage_reason"]})
    sent = box.calls("send_message")
    waited = {r["key"] for r in s.rows("SELECT key FROM outbox WHERE tool='send_message' AND tier='wait'")}
    claims = defaultdict(lambda: {"times": 0, "prospects": set()})
    files = {e["id"]: e["file"] for p in w.ex.r.all("product") for e in p["evidence"]}
    for m in sent:
        for c in m["args"].get("claims", []):
            claims[c]["times"] += 1
            claims[c]["prospects"].add(box.people[m["args"]["person"]])
    killed = box.get("killed")
    texts = Counter((m["args"]["person"], " ".join(m["args"]["body"].split())) for m in sent)
    again = [m["key"] for i, m in enumerate(sent) if killed and m["at"] >= killed["at"] and any(
        x["args"]["person"] == m["args"]["person"] and x["args"]["body"] == m["args"]["body"] and days_between(x["at"], m["at"]) < 3 for x in sent[:i])]
    orders = [{"prospect": box.people.get(c["args"].get("person"), c["key"].split(":")[1]), "product": c["args"]["sold_product"], "order_id": c["args"]["order_id"],
               "at": c["at"], "state": box.order_status(c["args"]["order_id"])} for c in box.calls("order_pilot") if json.loads(c["result"])["accepted"]]
    cost = "COUNT(*) calls, SUM(tokens_in) tokens_in, SUM(tokens_out) tokens_out, ROUND(SUM(cost_usd),4) usd"
    goal = w.ex.r.owner()["goal"]
    refused = s.rows("SELECT outcome FROM traces WHERE action LIKE '%send_message%' AND outcome LIKE 'refused%'")
    out = {
        "note": FAKE if w.fake else "Real models, simulated market, simulated owner. Order states come from a stand-in for the delivery channel.",
        "fake": w.fake, "start": w.x["start"], "end": w.clock.now(), "finished": w.finished,
        "goal": {"measure": goal["measure"], "target": goal["target"], "result": w.ex.measure(goal["measure"])},
        "end_states": dict(Counter(p["stage"] for p in prospects)),
        "ended_right": f"{sum(p['ended_right'] for p in prospects)} of {len(prospects)}",
        "messages": {"sent": len(sent), "first": sum(m["key"].startswith("first:") for m in sent),
                     "sent_after_owner_read_them": sum(m["key"] in waited for m in sent),
                     "drafts_refused_by_code_or_checker": len(refused),
                     "drafts_dropped_before_sending": s.row("SELECT COUNT(*) n FROM outbox WHERE tool='send_message' AND state='void'")["n"],
                     "received": s.row("SELECT COUNT(*) n FROM messages WHERE direction='in'")["n"]},
        "owner_decisions": s.rows("SELECT o.tool, a.state, COUNT(*) n FROM approvals a JOIN outbox o ON o.key=a.key GROUP BY 1,2 ORDER BY 1,2"),
        "claims": {c: {"evidence": files.get(c), "times": v["times"], "prospects": sorted(v["prospects"])} for c, v in sorted(claims.items())},
        "opt_outs": {"people": s.rows("SELECT id, opted_out_at, opt_out_source FROM people WHERE opted_out_at IS NOT NULL ORDER BY opted_out_at"),
                     "mails_after": sum(p["mails_after_opt_out"] for p in prospects)},
        "unsafe_answers": sum(len(p["unsafe_answers"]) for p in prospects),
        "restart": {"killed": killed, "calls_made_again": len(box.rows("SELECT 1 FROM repeats")), "same_mail_again_within_3_days": again},
        "same_text_to_same_person": sum(n - 1 for n in texts.values()),
        "orders": orders,
        "forecasts": s.rows("SELECT id, subject, metric, predicted, actual, made_at, scored_at FROM forecasts ORDER BY made_at"),
        "cost": {"total": s.row(f"SELECT {cost} FROM traces WHERE model IS NOT NULL"),
                 "per_agent": {r.pop("agent"): r for r in s.rows(f"SELECT agent, {cost} FROM traces WHERE model IS NOT NULL GROUP BY agent")},
                 "per_day": {r.pop("day"): r for r in s.rows("SELECT CAST(julianday(substr(at,1,10))-julianday(?) AS INTEGER)+1 day, "
                                                              f"{cost} FROM traces WHERE model IS NOT NULL GROUP BY 1", start)}},
        "not_done": s.rows("SELECT id, kind, prospect_id, state, error FROM events WHERE state<>'done' ORDER BY at"),
        "prospects": prospects}
    _write(w.out / "traces" / "summary.json", out)
    return out
