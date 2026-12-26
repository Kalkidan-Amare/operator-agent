"""Model calls over OpenAI-compatible chat completions, with a fallback chain, pacing and a price for each call.

Follows the design of the client in our Week 2 harness (harness/models.py) and was written again for this project; a few lines are the same.
No gateway, no keys read at import, short waits.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import httpx
import yaml

SPECS = yaml.safe_load((Path(__file__).resolve().parent.parent / "models.yaml").read_text())
ENDPOINTS = {"nvidia": "https://integrate.api.nvidia.com/v1",
             "gemini": "https://generativelanguage.googleapis.com/v1beta/openai"}


class ModelError(RuntimeError):
    """No model in the chain answered. An outage, not a wrong answer: the event is tried again later."""


@dataclass
class Reply:
    text: str
    model: str
    tokens_in: int
    tokens_out: int
    cost_usd: float


def price(model: str, tin: int, tout: int) -> float:
    s = SPECS.get(model) or {}
    return round((tin * s.get("input", 0) + tout * s.get("output", 0)) / 1e6, 6)


class Models:
    """The one door to a model. Tests pass their own object with the same `chat`."""

    def __init__(self, rounds: int = 2, wait_s: float = 15, sleep=time.sleep, log=lambda kind, **_: None):
        self.rounds, self.wait_s, self.sleep = rounds, wait_s, sleep
        self.log = log
        self.http = httpx.Client(limits=httpx.Limits(keepalive_expiry=120))  # one connection for many calls: a new one can cost seconds
        self._last: dict[str, float] = {}
        self._turn = 0
        self._lock = threading.Lock()

    def _key(self, provider: str) -> str:
        """Read on every call, so a rotated key works without a restart."""
        if provider == "gemini":
            keys = [os.environ[k] for k in sorted(os.environ) if re.fullmatch(r"GEMINI_API_KEY(_\d+)?", k)]
            if keys:
                with self._lock:
                    self._turn += 1
                    return keys[self._turn % len(keys)]
        elif os.environ.get("NVIDIA_API_KEY"):
            return os.environ["NVIDIA_API_KEY"]
        raise ModelError(f"no key set for {provider}")

    def _pace(self, model: str, urgent: bool = True) -> None:
        """Urgent calls queue for the next slots. The others take a slot only when it is free now, so they never hold up a reply."""
        gap = 60.0 / SPECS[model].get("rpm", 10)
        while True:
            with self._lock:
                start = max(time.time(), self._last.get(model, 0) + gap)
                if urgent or start <= time.time():
                    self._last[model] = start
                    break
            self.sleep(0.2)
        self.sleep(max(0.0, start - time.time()))

    def chat(self, chain: list[str], messages: list[dict], *, temperature: float = 0.2, max_tokens: int = 1500,
             urgent: bool = True) -> Reply:
        errors = []
        for rnd in range(self.rounds):
            if rnd:
                self.sleep(self.wait_s)
            for model in chain:
                began = time.time()
                try:
                    reply = self._once(model, messages, temperature, max_tokens, urgent)
                    self.log("model", model=model, urgent=urgent, seconds=round(time.time() - began, 1))
                    return reply
                except (httpx.HTTPError, ValueError, KeyError, IndexError, ModelError) as exc:
                    self.log("model", model=model, urgent=urgent, seconds=round(time.time() - began, 1), failed=f"{type(exc).__name__} {str(exc)[:80]}")
                    errors.append(f"{model}: {type(exc).__name__} {str(exc)[:120]}")
        raise ModelError("; ".join(errors[-len(chain):]))

    def _once(self, model: str, messages: list[dict], temperature: float, max_tokens: int, urgent: bool = True) -> Reply:
        s = SPECS[model]
        key = self._key(s["provider"])
        self._pace(model, urgent)
        body = {"model": s["wire_id"], "messages": messages, "temperature": temperature, "max_tokens": max_tokens,
                "response_format": {"type": "json_object"}, **(s.get("extra_body") or {})}
        if s["provider"] == "gemini":  # hidden thinking counts against max_tokens
            body["reasoning_effort"] = s.get("reasoning_effort", "low")
            body["max_tokens"] = max_tokens + s.get("thinking_headroom", 8000)
        r = self.http.post(f"{ENDPOINTS[s['provider']]}/chat/completions", json=body, timeout=httpx.Timeout(25 if urgent else 90, connect=10),
                       headers={"Authorization": f"Bearer {key}"})
        if r.status_code >= 400:
            raise ValueError(f"status {r.status_code}")  # no body: an error page can echo the request
        data = r.json()
        text = data["choices"][0]["message"].get("content") or ""
        if not text.strip():
            raise ValueError("empty answer")
        u = data.get("usage") or {}
        tin, tout = int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)
        return Reply(text, model, tin, tout, price(model, tin, tout))


def load_env(path: str | Path) -> None:
    """Called by the command line only. Keeps what is already set and never logs a value."""
    for line in Path(path).read_text().splitlines():
        m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$", line)
        if m:
            os.environ.setdefault(m.group(1), m.group(2).strip("\"'"))


def parse_json(text: str) -> dict:
    """The first JSON object in a model's answer."""
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", text):
        try:
            value, _ = dec.raw_decode(text[m.start():])
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    raise ValueError("no JSON object in the answer")
