"""One agent instead of five, for the comparison. `python -m evals.solo` prints its record.

The solo record is made from the live specialist records: their instructions word for word, all their tools, triggers and
context parts, the same model and turns. So the only difference is the split itself, and the two sides cannot drift apart.
Its context budget is the sum of its parts, so it is not starved. The second reader of mails stays: it is a check.
"""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

from opagent.policy import strictest
from opagent.registry import Registry

SPLIT = ("lead", "research", "outreach", "conversation", "pilot")


def record(registry: Registry) -> dict:
    base = registry.get("agent", "conversation")
    text, tools, parts, triggers = [], {}, {}, []
    for id_ in SPLIT:
        a = registry.get("agent", id_)
        text.append(f"When you do the work of {id_} ({', '.join(a['triggers'])}): {a['goal']}\n{a['instructions'].strip()}")
        for t, tier in a["tools"].items():
            tools[t] = strictest(tier, tools.get(t, "act"))
        for p in a["context"]["parts"]:
            old = parts.get(p["source"], p)
            parts[p["source"]] = p | {"max_tokens": max(p["max_tokens"], old["max_tokens"]), "must_fit": bool(p.get("must_fit") or old.get("must_fit"))}
        triggers += a["triggers"]
    return {"id": "solo", "version": 1, "role": "the whole sales team in one agent: plan, research, first mails, answers and pilots.",
            "goal": registry.owner()["goal"]["text"], "instructions": "\n\n".join(text), "model": base["model"],
            "budget": {"max_turns": base["budget"]["max_turns"], "context_tokens": sum(p["max_tokens"] for p in parts.values()),
                       "usd_per_day": sum(registry.get("agent", i)["budget"]["usd_per_day"] for i in SPLIT)},
            "tools": tools, "context": {"parts": list(parts.values()), "kept_out": ["keys and passwords"]},
            "memory": {"reads": ["prospect", "work", "business"], "writes": ["prospect", "business"]}, "triggers": triggers,
            "evals": ["boundary"], "lineage": [{"version": 1, "by": "evals", "why": "One side of the comparison", "at": "2026-12-25"}]}


def install(root: Path) -> None:
    """Puts solo in the place of the specialists, in the registry of one case."""
    body = record(Registry(root))
    for id_ in SPLIT:
        (root / "agents" / f"{id_}.yaml").unlink()
    (root / "agents" / "solo.yaml").write_text(yaml.safe_dump(body, sort_keys=False, allow_unicode=True))
    for f in (root / "owner").glob("*.yaml"):  # a rule for one specialist must reach the agent that does the work now
        owner = yaml.safe_load(f.read_text())
        for r in owner["rules"]:
            r["scope"] = "agent:solo" if r["scope"].startswith("agent:") else r["scope"]
        f.write_text(yaml.safe_dump(owner, sort_keys=False, allow_unicode=True))


if __name__ == "__main__":
    yaml.safe_dump(record(Registry(Path(__file__).resolve().parent.parent / "registry")), sys.stdout, sort_keys=False, allow_unicode=True, width=130)
