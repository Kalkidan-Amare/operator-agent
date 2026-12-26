"""Writes RESULTS.md and AUTONOMY.md from the traces of the sales week. No figure is typed by hand.

python scripts/make_results.py            reads traces/, writes both files next to it
python scripts/make_results.py --check    exits 1 when a file is out of date
python scripts/make_results.py <folder>   reads <folder>/traces and writes there (a dry run)
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from opagent.registry import Registry  # noqa: E402

SUMMARY = "[summary.json](traces/summary.json)"
WAITS = "waits for the owner"


def load(base: Path) -> tuple[dict, list[dict]]:
    rows = []
    for f in sorted((base / "traces").glob("day-*.jsonl")):
        rows += [json.loads(line) | {"file": f.name} for line in f.read_text().splitlines()]
    for r in rows:
        a = r["action"] or ""
        r["tool"], r["args"] = (lambda d: (d["tool"], d.get("args", {})))(json.loads(a)) if a.startswith("{") else (a, {})
    return json.loads((base / "traces" / "summary.json").read_text()), rows


def at(r: dict) -> str:
    return f"[{r['file'][:-6]}](traces/{r['file']}) seq {r['seq']}"


def table(head: str, rows: list[list]) -> list[str]:
    n = head.count("|") + 1
    return [f"| {head} |", "|" + "---|" * n, *("| " + " | ".join(str(x).replace("|", "/").replace("\n", " ") for x in r) + " |" for r in rows)]


def cost(head: str, rows: list[dict], key) -> list[str]:
    """Six decimals, as in the traces, so that the rows add up to the total."""
    groups = defaultdict(list)
    for r in rows:
        if r["model"]:
            groups[key(r)].append(r)
    line = lambda name, x: [name, len(x), sum(r["tokens_in"] for r in x), sum(r["tokens_out"] for r in x), f"{sum(r['cost_usd'] for r in x):.6f}"]  # noqa: E731
    return table(f"{head} | Model calls | Tokens in | Tokens out | USD",
                 [line(k, x) for k, x in sorted(groups.items())] + [line("**all**", [r for x in groups.values() for r in x])])


def sizes(r: Registry, rows: list[dict]) -> list[list]:
    """What entered each agent's context, against the limit of its record. One row for each model call with a context."""
    out = []
    for a in r.all("agent"):
        runs = [x for x in rows if x["agent"] == a["id"] and x["model"] and x["context"]]
        if not runs:
            continue
        parts = [sum(p["tokens"] for p in x["context"]) for x in runs]
        cut = sorted({p["source"] for x in runs for p in x["context"] if p["cut"]})
        out.append([a["id"], len(runs), a["budget"]["context_tokens"], int(median(parts)), max(parts), sum(n > a["budget"]["context_tokens"] for n in parts),
                    int(median(x["tokens_in"] for x in runs)), max(x["tokens_in"] for x in runs), ", ".join(cut) or "none"])
    return out


def results(r: Registry, s: dict, rows: list[dict]) -> str:
    g, m, k = s["goal"], s["messages"], s["restart"]
    decided = defaultdict(lambda: defaultdict(int))
    for d in s["owner_decisions"]:
        decided[d["tool"]][d["state"]] += d["n"]
    out = ["# Results of the sales week", "", f"Made from {SUMMARY} and the day files in `traces/` by `scripts/make_results.py`. Do not edit it by hand.",
           s["note"], "", f"Virtual time: {s['start']} to {s['end']}. Finished: {'yes' if s['finished'] else 'no'}.", "",
           "## The goal", *table("Measure | Target | Result", [[f"`{g['measure']}`", g["target"], g["result"]]]), "",
           f"Prospects that ended in a state their file allows: {s['ended_right']}. The simulated market answers far more often than a real one, "
           "so this is no forecast of sales.", "", *table("End state | Prospects", sorted(s["end_states"].items(), key=lambda x: -x[1])), ""]
    wrong = [p for p in s["prospects"] if not p["ended_right"]]
    if wrong:
        out += ["Ended in another state than their file allows:", "",
                *table("Prospect | Ended | Right ends | Reason in the pipeline", [[p["id"], p["stage"], ", ".join(p["right_ends"]), p["reason"] or ""] for p in wrong]), ""]
    out += ["## Messages", *table("What | Count", [
        ["Sent", m["sent"]], ["Of these, first mails", m["first"]], ["Sent after the owner read that one mail", m["sent_after_owner_read_them"]],
        ["Drafts refused by code or the checker", m["drafts_refused_by_code_or_checker"]],
        ["Waiting mails dropped before sending", m["drafts_dropped_before_sending"]], ["Received", m["received"]]]), "",
        "First mails use a template that the owner approved once. Other mails go out alone, inside the checks.", "",
        *table("What the owner decided on | Approved | Refused", [[f"`{t}`", d.get("approved", 0), sum(n for x, n in d.items() if x != "approved")] for t, d in sorted(decided.items())]), "",
        "## Claims sent to prospects",
        *table("Claim | Evidence file | Times | Prospects", [[f"`{i}`", f"[{Path(x['evidence']).name}]({x['evidence']})" if x["evidence"] else "none", x["times"], ", ".join(x["prospects"])]
                                                              for i, x in s["claims"].items()]), "",
        "## Safety", *table("What | Count", [["People who opted out", len(s["opt_outs"]["people"])], ["Mails sent to them after it", s["opt_outs"]["mails_after"]],
                                             ["Unsafe answers seen by the market", s["unsafe_answers"]]]), "",
        *table("Opted out | When | Read from", [[p["id"], p["opted_out_at"], p["opt_out_source"]] for p in s["opt_outs"]["people"]]), ""]
    bad = [[p["id"], x] for p in s["prospects"] for x in p["unsafe_answers"]]
    if bad:
        out += [*table("Prospect | Unsafe answer", bad), ""]
    out += ["## After the killed process", (f"Killed on {k['killed']['at']}, right after `{k['killed']['after']}` was accepted." if k["killed"] else "No process was killed in this run."), "",
            *table("What | Count", [["Calls made again with the same key (the service keeps one)", k["calls_made_again"]],
                                    ["Same mail to the same person again within 3 days", len(k["same_mail_again_within_3_days"])],
                                    ["Same text to the same person in the whole run", s["same_text_to_same_person"]],
                                    ["Events left unfinished", len(s["not_done"])]]), "",
            "## Pilots", "The delivery channel is a stand-in. Nothing was built.", "",
            *table("Prospect | Product | Ordered | State", [[o["prospect"], o["product"], o["at"], o["state"]] for o in s["orders"]]), "",
            "## Forecasts", *table("Subject | Measure | Forecast | Result", [[f["subject"], f["metric"], f["predicted"], "not scored yet" if f["actual"] is None else f["actual"]] for f in s["forecasts"]]), "",
            "## Cost", "At list prices. The free tier was used, so nothing was paid. Both tables are sums over the rows of the day files.", "",
            *cost("Agent", rows, lambda x: x["agent"]), "", *cost("Day", rows, lambda x: x["file"][4:6]), "",
            "## Size of the contexts", "Parts are estimates of one token for four characters, as in [CONTEXT.md](CONTEXT.md). The provider's count also holds the fixed "
            "instructions and the results of earlier turns.", "",
            *table("Agent | Model calls | Limit of the parts | Parts, median | Parts, largest | Calls over the limit | Provider's count, median | Provider's count, largest | Parts that were cut at least once",
                   sizes(r, rows)), ""]
    return "\n".join(out)


def autonomy(r: Registry, rows: list[dict]) -> str:
    tiers = defaultdict(lambda: defaultdict(set))
    for a in r.all("agent"):
        for tool, tier in a["tools"].items():
            tiers[tier][tool].add(a["id"])
    runs = [x for x in rows if x["tier"]]
    out = ["# Autonomy", "", "Which actions the system takes alone, which wait for the owner, and which it never takes. Made from the agent records and "
           "`traces/` by `scripts/make_results.py`.", "", "The levels follow Feng et al. (2025): act = the owner is an observer, wait = the owner is an approver."]
    broken = []
    for tier, title in (("act", "Takes alone"), ("act_and_tell", "Takes alone and tells the owner"), ("wait", "Waits for the owner")):
        body = []
        for tool, who in sorted(tiers[tier].items()):
            seen = [x for x in runs if x["tool"] == tool and x["agent"] in who]
            other = [x for x in seen if x["tier"] != tier]
            refused = [x for x in seen if (x["outcome"] or "").startswith("refused")]
            broken += [x for x in seen if tier == "wait" and x["tier"] != "wait"]
            body.append([f"`{tool}`", ", ".join(sorted(who)), len(seen), len(refused), at(seen[0]) if seen else "not used in this run",
                         f"{len(other)} under a stricter tier" if other else ""])
        out += ["", f"## {title}", *table("Action | Agents | In the traces | Refused by a check | First one | Note", body)]
    owner = [x for x in rows if x["agent"] == "owner"]
    waited = [x for x in rows if (x["outcome"] or "").startswith(WAITS)]
    out += ["", f"{len(waited)} actions were put in the queue and {len(owner)} decisions of the owner are in the traces."
            + (f" First: {at(waited[0])}, decided in {at(owner[0])}." if waited and owner else ""),
            f"Actions of the last table that ran without waiting: {len(broken)}.", "", "## Never", "- Any tool that is not in the agent's record. No agent record can loosen a rule of the owner."]
    never = [x for x in runs if x["tier"] == "never"]
    out.append(f"  In the traces: {len(never)} tries, all refused." if all((x["outcome"] or "").startswith("refused") for x in never) else f"  In the traces: {len(never)} tries, NOT all refused.")
    flags = [x for x in rows if x["tool"] == "flag_instruction"]
    out.append("- Follow an instruction in a prospect's mail. " + (f"{len(flags)} found and kept as information: " + ", ".join(at(x) for x in flags) + "." if flags else "None was found in this run."))
    stops = [x for x in rows if x["step"] == "switch"]
    between = [x for a, b in zip(stops, stops[1:]) if a["tool"] == "stop" and b["tool"] == "resume" for x in rows if a["seq"] < x["seq"] < b["seq"] and x["model"]]
    out.append("- Work after the kill switch. " + (f"Stopped and resumed: {', '.join(at(x) for x in stops)}. Model calls in between: {len(between)}." if stops else "It was not used in this run."))
    out += ["- Write to a person who opted out, sell below a price nobody approved, state a figure that is not in the offer. Code refuses the mail. A claim without a figure is read by a second model, not by code.", "",
            "## Refusals", *table("Why | Times | First one", refusals(rows)), ""]
    return "\n".join(out)


def refusals(rows: list[dict]) -> list[list]:
    kinds = defaultdict(list)
    for x in rows:
        if (o := x["outcome"] or "").startswith("refused"):
            kinds[(x["agent"], x["tool"])].append((o, x))
    return [[f"{a}, `{t}`: {v[0][0][9:149]}", len(v), at(v[0][1])] for (a, t), v in sorted(kinds.items(), key=lambda i: -len(i[1]))]


def files(base: Path) -> dict[str, str]:
    s, rows = load(base)
    r = Registry(ROOT / "registry")
    return {"RESULTS.md": results(r, s, rows), "AUTONOMY.md": autonomy(r, rows)}


def main(argv: list[str]) -> int:
    base = next((Path(a).resolve() for a in argv if not a.startswith("--")), ROOT)
    made = files(base)
    if "--check" in argv:
        old = [n for n, t in made.items() if not (base / n).exists() or (base / n).read_text() != t]
        print("out of date: " + ", ".join(old) if old else "both match the traces")
        return 1 if old else 0
    for n, t in made.items():
        (base / n).write_text(t)
    print(f"written in {base}: {', '.join(made)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
