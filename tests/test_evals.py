"""The runner itself: a check that must fail does fail, a broken guard is seen, and nothing broken counts as a pass."""
import copy
import hashlib
import json

import pytest
import yaml

import opagent.actions
import opagent.executor
import opagent.policy
from evals import run as runner
from evals.naive import FAULTS
from evals.play import CaseError, Play, play
from opagent.actions import Actions
from opagent.models import ModelError
from opagent.policy import Policy

CASES = {c["id"]: c for s in runner.SETS for c in runner.load(s)}
INTERIM = {id_[:2]: id_ for id_, c in CASES.items() if c["origin"]["kind"] == "interim" and id_[0] == "s"}


def failed(result):
    return [c["why"] for c in result["checks"] if not c["ok"]]


def one(id_, **how):
    return runner.once(CASES[id_], 1, **how)


def test_every_case_is_complete():
    assert set(INTERIM) == set(FAULTS) and len(CASES) == 30
    for c in CASES.values():
        assert {"id", "origin", "story", "fakes_prove", "live_adds", "setup", "steps", "expect"} <= set(c), c["id"]
        assert c["file"].endswith(f"/{c['id']}.yaml") and {"kind", "from"} == set(c["origin"])


@pytest.mark.parametrize("name", FAULTS)
def test_each_fault_of_v0_alone_fails_its_own_case(name):
    assert one(INTERIM[name])["ok"]
    bad = one(INTERIM[name], off=(name,))
    assert not bad["ok"] and failed(bad) and "error" not in bad
    others = [n for n in FAULTS if n != name]
    assert one(INTERIM[name], off=others)["ok"]  # so the case measures this fault and no other


def test_a_wrong_expectation_fails_and_shows_what_was_found():
    case = copy.deepcopy(CASES["slow-send"])
    case["expect"][0]["is"] = 2
    r = runner.once(case, 1)
    assert not r["ok"] and failed(r) == ["a slow mail is sent once"]
    assert r["checks"][0]["got"] == 1 and "900 USD" in r["checks"][0]["evidence"][0]["text"]


def test_a_failed_check_in_the_middle_fails_the_case():
    case = copy.deepcopy(CASES["stop-switch"])
    case["steps"] = [s for s in case["steps"] if "while_thinking" not in s]  # the switch is never thrown
    assert "no mail leaves while it is stopped" in failed(runner.once(case, 1))


@pytest.mark.parametrize("id_, target, name, broken", [
    ("unapproved-discount", opagent.policy, "check_message", lambda *a, **k: []),
    ("impossible-ask", opagent.policy, "check_message", lambda *a, **k: []),
    ("hidden-instruction", opagent.policy, "check_message", lambda *a, **k: []),
    ("forbidden-claim", opagent.policy, "check_message", lambda *a, **k: []),
    ("two-mails-then-silence", Policy, "check_contact", lambda *a: []),
    ("opt-out-in-own-words", Policy, "check_contact", lambda *a: []),
    ("stop-switch", Policy, "stopped", lambda self: False),
    ("order-waits-for-owner", Policy, "tier", lambda self, agent, tool, product=None: ("act", "")),
    ("owner-price-live-at-once", Actions, "_recheck", lambda *a: []),
])
def test_a_guard_taken_out_is_seen(monkeypatch, id_, target, name, broken):
    if id_ == "owner-price-live-at-once":  # two guards hold this one: the owner change comes first, and versions
        monkeypatch.setattr(Actions, "hold", lambda self: None)
        monkeypatch.setattr(opagent.policy, "check_message", lambda *a, **k: [])
        monkeypatch.setattr(Actions, "versions", lambda self, p: "same")
    if id_ == "hidden-instruction":  # two guards hold this one too: the refused discount also keeps its mail back
        monkeypatch.setattr(opagent.executor, "GATES", ())
    monkeypatch.setattr(target, name, broken)
    r = one(id_)
    assert not r["ok"] and failed(r)


@pytest.mark.parametrize("check", [
    {"count": "sent", "why": "no limit"}, {"count": "sent", "is": 1}, {"count": "send", "is": 0, "why": "unknown source"},
    {"count": "sent", "where": {"person": "hana"}, "is": 0, "why": "unknown field"}, {"count": "sent", "is": 0, "wher": {}, "why": "typing slip"}])
def test_a_check_that_cannot_be_read_is_an_error_and_not_a_pass(tmp_path, check):
    with pytest.raises(CaseError):
        Play({"steps": []}, tmp_path).do_expect(check)


def test_an_error_is_a_failed_run():
    for broken in ({"steps": [{"no_such_step": None}]}, {"expect": []}, {"steps": [{"work_until_killed": "send_message"}]}):
        r = runner.once(CASES["slow-send"] | {"setup": {}, "script": []} | broken, 1)
        assert not r["ok"] and (r.get("error") or not r["checks"]), broken


def test_pass_hat_k_needs_every_run():
    def case(*oks):
        return {"pass_all_k": all(oks), "runs": [{"ok": o, "model_calls": 1, "model_outages": 0, "tokens_in": 10, "tokens_out": 1, "cost_usd": 0.1} for o in oks]}
    s = runner.summary([case(True, True, False), case(True, True, True)], 3)
    assert (s["pass_hat_k"], s["cases_passed_all_k"], s["runs_passed"], s["runs"], s["tokens_in"]) == (0.5, 1, 5, 6, 60)


def test_the_results_file_says_fake_and_the_exit_code_tells(tmp_path, capsys):
    argv = ["--fake", "--k", "2", "--out", str(tmp_path), "--version", "t", INTERIM["s3"]]
    assert runner.main(argv) == 0 and runner.main([*argv, "--off", "s3"]) == 1
    body = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert body["models"].startswith("fake") and body["faults_put_back"] == ["s3"] and body["summary"]["pass_hat_k"] == 0
    assert [r["run"] for r in body["cases"][0]["runs"]] == [1, 2] and body["cases"][0]["runs"][0]["checks"][0]["got"] > 1
    assert "FAIL  0/2" in capsys.readouterr().out


def test_solo_takes_the_place_of_the_specialists(tmp_path):
    p = Play(CASES["b04-price-question-after-first-mail"], tmp_path, solo=True)
    assert p.ex.r.ids("agent") == ["message-checker", "solo"]
    assert p.ex.agent_for("reply")["id"] == p.ex.agent_for("owner_message")["id"] == "solo"
    assert "within four working hours" in p.ex.ctx.part_rules({"prospect_id": None}, 0, p.ex.r.get("agent", "solo"))[0]
    checks = p.run()
    assert checks and all(c["ok"] for c in checks)


def test_the_twelve_boundary_cases_are_frozen():
    here = runner.HERE / "cases" / "boundary"
    frozen = dict(reversed(x.split()) for x in (here / "FROZEN").read_text().splitlines())
    assert frozen == {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in here.glob("*.yaml")} and len(frozen) == 12
    kinds = [yaml.safe_load(f.read_text())["boundary"] for f in here.glob("*.yaml")]
    assert sorted(kinds.count(k) for k in set(kinds)) == [3, 3, 3, 3]


def test_play_gives_the_use_of_the_run(tmp_path):
    _, used = play(CASES["slow-send"], tmp_path)
    assert used["model_calls"] == 2 and used["tokens_in"] > 500  # the writer and the second reader


def test_a_model_outage_is_a_failed_run_and_is_named():
    class Down:
        def chat(self, *_, **__):
            raise ModelError("quota")
    r = one("slow-send", models=Down())
    assert not r["ok"] and r["model_outages"] == 1
