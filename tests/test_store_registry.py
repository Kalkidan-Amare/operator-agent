import shutil
import threading
import time
from pathlib import Path

import pytest
import yaml

from opagent.registry import Registry, RegistryError
from opagent.store import Store
from tests.fakes import build

ROOT = Path(__file__).resolve().parent.parent
LINE = [{"version": 1, "by": "owner", "why": "first", "at": "2026-12-23"}]
BASE = {"id": "prospect-facing", "version": 1, "abstract": True, "role": "r", "goal": "g",
        "instructions": "Write as a person would, in short sentences.", "model": {"name": "m1"},
        "budget": {"max_turns": 3, "context_tokens": 4000, "usd_per_day": 1}, "tools": {"send_message": "wait"},
        "context": {"parts": [{"source": "offer", "max_tokens": 500, "why": "x"}], "kept_out": ["other prospects"]},
        "memory": {"reads": ["prospect"], "writes": ["prospect"]}, "triggers": [], "evals": [], "lineage": LINE}


@pytest.fixture
def reg(tmp_path):
    shutil.copytree(ROOT / "registry" / "schemas", tmp_path / "schemas")
    for d in ("agents", "owner", "products"):
        (tmp_path / d).mkdir()
    (tmp_path / "agents/prospect-facing.yaml").write_text(yaml.safe_dump(BASE))
    (tmp_path / "agents/outreach.yaml").write_text(yaml.safe_dump(
        {"id": "outreach", "version": 1, "base": "prospect-facing", "model": {"name": "m2"}, "lineage": LINE}))
    return Registry(tmp_path, Store(tmp_path / "s.db"), lambda: "t1")


def test_agent_inherits_and_overrides_only_what_differs(reg):
    a = reg.get("agent", "outreach")
    assert (a["model"]["name"], a["budget"]["max_turns"], "abstract" in a) == ("m2", 3, False)
    assert reg.ids("agent") == ["outreach"]


def test_update_bumps_version_is_live_at_once_and_keeps_history(reg):
    reg.get("agent", "outreach")
    reg.update("agent", "outreach", {"model": {"name": "m3"}}, "owner", "cheaper")
    a = reg.get("agent", "outreach")
    assert (a["model"]["name"], a["version"], a["lineage"][-1]["why"]) == ("m3", 2, "cheaper")
    assert [r["version"] for r in reg.store.rows("SELECT version FROM registry_versions ORDER BY version")] == [1, 2]


def test_bad_entry_is_refused_and_the_old_one_stays(reg):
    with pytest.raises(RegistryError, match="budget/max_turns"):
        reg.update("agent", "outreach", {"budget": {"max_turns": 99}}, "x", "y")
    assert reg.get("agent", "outreach")["version"] == 1


def test_transaction_rolls_back_whole(tmp_path):
    s = Store(tmp_path / "a.db")
    with pytest.raises(ZeroDivisionError):
        with s.tx():
            s.set_meta("a", 1)
            with s.tx():
                s.set_meta("b", 2)
            1 / 0
    assert (s.get_meta("a"), s.get_meta("b")) == (None, None)


def test_a_change_of_an_entry_and_a_transaction_that_reads_it_never_wait_for_each_other(tmp_path):
    ex = build(tmp_path)
    owner, done, inside = ex.r.owner()["id"], [], threading.Event()

    def reader():
        with ex.s.tx():
            inside.set()
            time.sleep(0.3)  # the other thread is in update() now
            done.append(ex.r.owner()["id"])

    def writer():
        inside.wait(2)
        ex.r.update("owner", owner, {"voice": "Plain."}, owner, "test")
        done.append("changed")
    both = [threading.Thread(target=f, daemon=True) for f in (reader, writer)]
    for x in both:
        x.start()
    for x in both:
        x.join(5)
    assert done == [owner, "changed"]
