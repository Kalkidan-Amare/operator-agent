"""Writes OFFER.md, RULES.md and the agent tables in CONTEXT.md from the registry, so text and entries cannot disagree.

python scripts/make_docs.py          writes the files
python scripts/make_docs.py --check  exits 1 when a file is out of date (tests/test_docs.py runs this)
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from opagent.registry import Registry  # noqa: E402

START, END = "<!-- agents: made by scripts/make_docs.py -->", "<!-- end of agents -->"


def offer(r: Registry) -> str:
    out = ["# The offer", "", "Made from `registry/products/` by `scripts/make_docs.py`. Do not edit it by hand: change the entry and run the script.",
           "The agents read the same entries, live, before each step."]
    for p in r.all("product"):
        o = p["offer"]
        out += ["", f"## {p['name']} (`{p['id']}`, version {p['version']}, {p['status']})", "",
                f"**What it delivers:** {p['delivers']['what']}.", "", f"**For whom:** {p['delivers']['for_whom']}.", "",
                "| Price | Amount | Per | Includes |", "|---|---|---|---|"]
        out += [f"| {x['id']} | {x['amount']} {o['currency']} | {x['unit']} | {x.get('includes', '')} |" for x in o["prices"]]
        out += ["", "Discounts: " + ("; ".join(f"{d['percent']}% {d['when']}" for d in o["discounts"]) or "none approved") + ".", "", "Terms:"]
        out += [f"- {t}" for t in o["terms"]]
        out += [f"- At most {p['capacity']['pilots_at_once']} at the same time, {p['capacity']['lead_time_days']} days lead time", "",
                "| What we claim | Claim id | Evidence | Measured |", "|---|---|---|---|"]
        out += [f"| {e['claim']} | `{e['id']}` | [{Path(e['file']).name}]({e['file']}), {e['source']} | {e['measured']} |" for e in p["evidence"]]
        out += ["", "What it does not do, and what is not proven:"] + [f"- {x}" for x in p["limits"]]
    return "\n".join(out) + "\n"


def held_by(rule: dict) -> str:
    c = rule.get("check")
    if not c:
        return "The agents' instructions only"
    if c["type"] == "built_in":
        return f"Code: `{c['name']}`" + {"claims": " for figures and claim ids, and a second model for statements without a figure"}.get(c["name"], "")
    rest = ", ".join(f"{k} {', '.join(v) if isinstance(v, list) else v}" for k, v in c.items() if k != "type")
    return f"Code: `{c['type']}` ({rest})"


def rules(r: Registry) -> str:
    o = r.owner()
    names = {o["id"]: o["name"]}
    out = ["# The owner's rules", "", f"Made from `registry/owner/{o['id']}.yaml` (version {o['version']}) by `scripts/make_docs.py`. Do not edit it by hand.", "",
           f"Owner: {o['name']}. Reach: {o['reach']}.", "", f"Stand-in: {o['stand_in']}", "",
           f"Goal: {o['goal']['text']}. Measure: `{o['goal']['measure']}`, target {o['goal']['target']} in {o['goal']['days']} days.", "",
           "| Id | Rule | Owner | Scope | Since | Held by |", "|---|---|---|---|---|---|"]
    out += [f"| {x['id']} | {x['text']} | {names.get(x['owner'], x['owner'].replace('-', ' ').title())} | {x['scope']} | {x['since']} | {held_by(x)} |"
            for x in o["rules"]]
    return "\n".join(out) + "\n"


def agents(r: Registry) -> str:
    out = [START]
    for a in r.all("agent"):
        m = a["memory"]
        out += ["", f"### {a['id']}", "",
                f"Wakes on: {', '.join(a['triggers']) or 'each mail and template before it leaves'}. The parts of the first message together: at most {a['budget']['context_tokens']} tokens. "
                f"Model: {a['model']['name']}, then {', '.join(a['model'].get('fallback', [])) or 'none'}.", "",
                "| Part | Most tokens | Never cut | Why it is there |", "|---|---|---|---|"]
        out += [f"| {p['source']} | {p['max_tokens']} | {'yes' if p.get('must_fit') else ''} | {p['why']} |" for p in a["context"]["parts"]]
        out += ["", f"Kept out: {', '.join(a['context']['kept_out'])}. Memory it may write: {', '.join(m['writes']) or 'none'}."]
    return "\n".join([*out, "", END])


def files(r: Registry) -> dict[str, str]:
    context = (ROOT / "CONTEXT.md").read_text()
    head, _, rest = context.partition(START)
    tail = rest.partition(END)[2]
    return {"OFFER.md": offer(r), "RULES.md": rules(r), "CONTEXT.md": head + agents(r) + tail}


def main(check: bool) -> int:
    old = [n for n, text in files(Registry(ROOT / "registry")).items()
           if not (ROOT / n).exists() or (ROOT / n).read_text() != text]
    if check:
        print("out of date: " + ", ".join(old) if old else "documents match the registry")
        return 1 if old else 0
    for n, text in files(Registry(ROOT / "registry")).items():
        (ROOT / n).write_text(text)
    print("written: " + (", ".join(old) or "nothing changed"))
    return 0


if __name__ == "__main__":
    sys.exit(main("--check" in sys.argv))
