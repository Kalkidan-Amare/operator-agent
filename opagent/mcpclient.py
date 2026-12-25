"""A small MCP client over Streamable HTTP, and the mask that keeps tokens out of every log."""
from __future__ import annotations

import json
import re
import threading

import httpx

SECRET_KEY = re.compile(r"^(?:headers|authorization|.*token|.*secret|relay_key|api_?key|password)$", re.I)
SECRET_TEXT = re.compile(r"(?:Bearer\s+\S+|\bsw[a-z]*\.v\d+\.\S+|\bwhsec_\S+|\beyJ[\w-]+\.[\w-]+\.[\w-]+)")


def mask(value):
    """The same value without its secrets. Everything that is logged or stored passes through here."""
    if isinstance(value, dict):
        return {k: "***" if SECRET_KEY.match(str(k)) and v else mask(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask(v) for v in value]
    return SECRET_TEXT.sub("***", value) if isinstance(value, str) else value


class McpDown(RuntimeError):
    """No clear answer: network, timeout, 5xx or 429. The call may have worked."""


class McpAuth(RuntimeError):
    """401 or 403."""


class McpError(RuntimeError):
    """The server answered with an error on purpose."""


class Mcp:
    def __init__(self, url: str, headers: dict, timeout: float = 40):
        self.url, self.headers = url, headers
        self.http = httpx.Client(timeout=httpx.Timeout(timeout, connect=10))
        self.session: str | None = None
        self.ready, self.n = False, 0
        self.lock = threading.RLock()

    def _post(self, method: str, params: dict | None, notify: bool = False) -> dict:
        with self.lock:
            self.n += 1
            body = {"jsonrpc": "2.0", "method": method, **({} if notify else {"id": self.n}), **({"params": params} if params is not None else {})}
            head = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", **self.headers}
            if self.session:
                head["Mcp-Session-Id"] = self.session
            if self.ready:
                head["MCP-Protocol-Version"] = "2025-06-18"
        try:
            r = self.http.post(self.url, json=body, headers=head)
        except httpx.HTTPError as exc:
            raise McpDown(type(exc).__name__) from None
        if r.status_code in (401, 403):
            raise McpAuth(f"status {r.status_code}")
        if r.status_code == 404 and self.session:
            self.ready, self.session = False, None
            raise McpDown("the session ended")
        if r.status_code >= 500 or r.status_code == 429:
            raise McpDown(f"status {r.status_code}")
        if r.status_code >= 400:
            raise McpError(f"status {r.status_code}: {mask(r.text[:300])}")
        self.session = r.headers.get("mcp-session-id") or self.session
        if notify or not r.content:
            return {}
        try:
            return self._result(r, body["id"])
        except (ValueError, KeyError, TypeError, AttributeError) as exc:  # a page of a proxy, or half an answer
            raise McpDown(f"no readable answer: {type(exc).__name__}") from None

    @staticmethod
    def _result(r, id_: int) -> dict:
        if "event-stream" in r.headers.get("content-type", ""):
            rows = [json.loads(x[5:]) for x in r.text.splitlines() if x.startswith("data:") and x[5:].strip()]
            out = next((x for x in rows if x.get("id") == id_), None)
            if out is None:
                raise McpDown("the stream ended without an answer")
        else:
            out = r.json()
        if "error" in out:
            raise McpError(str(mask(out["error"]))[:600])
        if not isinstance(out["result"], dict):
            raise McpDown("the result is not an object")
        return out["result"]

    def open(self) -> None:
        with self.lock:
            if self.ready:
                return
            self.info = self._post("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                                  "clientInfo": {"name": "operator-agent", "version": "1.0.0"}})
            self.ready = True
            self._post("notifications/initialized", None, notify=True)

    def tools(self) -> list[dict]:
        self.open()
        out, cursor = [], None
        while True:
            page = self._post("tools/list", {"cursor": cursor} if cursor else {})
            out += page["tools"]
            cursor = page.get("nextCursor")
            if not cursor:
                return out

    def call(self, name: str, args: dict) -> dict:
        """The tool's own result. An error result comes back as {"is_error": True, ...}, never as an exception."""
        self.open()
        r = self._post("tools/call", {"name": name, "arguments": args})
        value = r.get("structuredContent")
        if value is None:
            text = "\n".join(c.get("text", "") for c in r.get("content", []) if c.get("type") == "text")
            try:
                value = json.loads(text)
            except ValueError:
                value = {"text": text}
        if not isinstance(value, dict):
            value = {"result": value}
        return value | {"is_error": True} if r.get("isError") else value
