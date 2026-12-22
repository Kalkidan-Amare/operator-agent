"""Run 11 (2026-12-15): nemotron-ultra timed out 4x, the builder raised, and the order went to direct mode
noted as "gate blocked". Now a stage falls back to another provider's model, and the note says why."""
from __future__ import annotations

import pytest

from harness import models, orders


@pytest.fixture()
def fake_wire(monkeypatch):
    calls: list[str] = []
    down: set[str] = set()

    def target(model):
        return ("p-" + model, "http://x", "k", model)

    def stream(url, body, key, idle, wall):
        calls.append(body["model"])
        if body["model"] in down:
            raise TimeoutError("answer still streaming")
        return {"choices": [{"message": {"content": f"from {body['model']}"}}], "usage": {}}

    monkeypatch.setattr(models, "_target", target)
    monkeypatch.setattr(models, "_stream", stream)
    monkeypatch.setattr(models, "_pace", lambda *a: None)
    monkeypatch.setattr(models.time, "sleep", lambda s: None)
    return calls, down


def test_primary_down_uses_fallback_after_two_tries(fake_wire):
    calls, down = fake_wire
    down.add("nemotron-ultra")
    r = models.chat("nemotron-ultra", [{"role": "user", "content": "x"}], fallback="gemini-flash")
    assert r.model == "gemini-flash" and r.text == "from gemini-flash"
    assert calls == ["nemotron-ultra", "nemotron-ultra", "gemini-flash"]


def test_primary_up_never_calls_fallback(fake_wire):
    calls, _ = fake_wire
    r = models.chat("nemotron-ultra", [{"role": "user", "content": "x"}], fallback="gemini-flash")
    assert r.model == "nemotron-ultra" and calls == ["nemotron-ultra"]


def test_whole_chain_down_raises_model_error_after_its_rounds(fake_wire):
    calls, down = fake_wire
    down.update({"nemotron-ultra", "gemini-flash"})
    with pytest.raises(models.ModelError, match="all of .* failed over 2 round"):
        models.chat("nemotron-ultra", [{"role": "user", "content": "x"}], fallback="gemini-flash", tries=2,
                    outage_s=models.OUTAGE_WAIT_S)
    assert calls == ["nemotron-ultra", "nemotron-ultra", "gemini-flash", "gemini-flash"] * 2


def test_chain_walks_to_third_model_across_providers(fake_wire):
    """Run 12: nemotron-ultra silent and gemini-flash 503 together; the third model answers."""
    calls, down = fake_wire
    down.update({"nemotron-ultra", "gemini-flash"})
    r = models.chat("nemotron-ultra", [{"role": "user", "content": "x"}],
                    fallback=["gemini-flash", "nemotron-super"], outage_s=0)
    assert r.model == "nemotron-super"
    assert calls == ["nemotron-ultra", "nemotron-ultra", "gemini-flash", "gemini-flash", "nemotron-super"]


def test_short_outage_is_waited_out_not_failed(fake_wire, monkeypatch):
    """Every model down for one round, back in the next: the call succeeds after one wait."""
    calls, down = fake_wire
    down.update({"nemotron-ultra", "gemini-flash"})
    waits: list[float] = []

    def sleep(s):
        waits.append(s)
        if s == models.OUTAGE_WAIT_S:
            down.discard("gemini-flash")

    monkeypatch.setattr(models.time, "sleep", sleep)
    r = models.chat("nemotron-ultra", [{"role": "user", "content": "x"}], fallback="gemini-flash")
    assert r.model == "gemini-flash" and waits.count(models.OUTAGE_WAIT_S) == 1


def test_primary_idle_timeout_is_capped_fallbacks_keep_theirs(monkeypatch):
    idles: dict[str, float] = {}

    def stream(url, body, key, idle, wall):
        idles.setdefault(body["model"], idle)
        if body["model"] == "a":
            raise TimeoutError("silent")
        return {"choices": [{"message": {"content": "ok"}}], "usage": {}}

    monkeypatch.setattr(models, "_target", lambda m: ("p", "http://x", "k", m))
    monkeypatch.setattr(models, "_stream", stream)
    monkeypatch.setattr(models, "_pace", lambda *a: None)
    monkeypatch.setattr(models.time, "sleep", lambda s: None)
    models.chat("a", [{"role": "user", "content": "x"}], fallback=["b"], timeout=240)
    assert idles == {"a": models.PRIMARY_IDLE_S, "b": 240}


def test_every_stage_chain_alternates_providers_and_models_exist():
    from harness import config
    for stage, chain in config.FALLBACK.items():
        full = [config.route(stage)["model"]] + chain
        assert all(m in models.PRICES for m in full), stage
        provs = [models.PRICES[m]["provider"] for m in full]
        assert len(set(provs)) == 2 and all(a != b for a, b in zip(provs, provs[1:])), (stage, provs)


def test_direct_reason_names_the_outage_not_the_gate():
    assert orders._why_direct(models.ModelError("x timed out")).startswith("builder models unavailable")
    assert orders._why_direct(RuntimeError("gate still blocked after 3 repairs: ...")).startswith("gate blocked")
    assert orders._why_direct(RuntimeError("builder could not produce an importable logic.py")).startswith(
        "build failed")


def test_empty_reply_cut_by_length_is_a_failure_not_an_answer(monkeypatch):
    """Run 13: nemotron-super spent 16000 tokens reasoning and returned '' with finish_reason=length."""
    class Resp:
        status_code = 200
        def iter_lines(self):
            yield 'data: {"choices": [{"delta": {"content": ""}, "finish_reason": "length"}]}'
            yield "data: [DONE]"
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(models.httpx, "stream", lambda *a, **k: Resp())
    with pytest.raises(ValueError, match="no answer"):
        models._stream("http://x", {"model": "m"}, "k", idle=5, wall=5)


def test_model_extra_body_reaches_the_wire(monkeypatch):
    bodies = []
    monkeypatch.setattr(models, "_target", lambda m: ("nvidia", "http://x", "k", m))
    monkeypatch.setattr(models, "_pace", lambda *a: None)
    monkeypatch.setattr(models, "_stream", lambda url, body, key, idle, wall: bodies.append(body) or
                        {"choices": [{"message": {"content": "ok"}}], "usage": {}})
    models.chat("nemotron-super", [{"role": "user", "content": "x"}])
    assert bodies[0]["chat_template_kwargs"] == {"enable_thinking": False}
