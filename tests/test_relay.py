import json
import threading

from opagent.mcpclient import McpDown, mask
from opagent.relay import Log, Relay


class Door:
    """Stands for the relay server: records calls, and fails the first `down` replies."""

    def __init__(self, down=0):
        self.calls, self.down = [], down

    def call(self, name, args):
        self.calls.append((name, args))
        if name == "endpoint_reply" and self.down:
            self.down -= 1
            raise McpDown("503")
        return {"status": "accepted"}

    def sent(self, name):
        return [a for n, a in self.calls if n == name]


def relay(tmp_path, handle, **kw):
    r = Relay("http://127.0.0.1:9/none", "k", handle, Log(tmp_path / "log.jsonl"))
    r.mcp = Door(**kw)
    return r


def test_a_second_copy_during_the_work_is_not_handled_twice(tmp_path):
    began, go, seen = threading.Event(), threading.Event(), []

    def slow(item):
        seen.append(item["message_id"])
        began.set()
        assert go.wait(5)
        return {"status": "handled"}
    r = relay(tmp_path, slow)
    first = threading.Thread(target=r.one, args=({"message_id": "m1"},))
    first.start()
    assert began.wait(5)
    r.one({"message_id": "m1", "delivery": 2})  # returns at once
    assert (seen, r.mcp.sent("endpoint_reply")) == (["m1"], [])
    go.set()
    first.join(5)
    assert r.mcp.sent("endpoint_reply") == [{"message_id": "m1", "output": {"status": "handled"}}]


def test_a_copy_after_the_work_gets_the_same_answer(tmp_path):
    n = []
    r = relay(tmp_path, lambda item: n.append(1) or {"n": len(n)})
    r.one({"message_id": "m1"})
    r.one({"message_id": "m1"})
    assert r.mcp.sent("endpoint_reply") == [{"message_id": "m1", "output": {"n": 1}}] * 2


def test_a_failed_reply_is_sent_again_without_new_work(tmp_path):
    n = []
    r = relay(tmp_path, lambda item: n.append(1) or {}, down=2)
    r.one({"message_id": "m1"})
    assert (len(n), len(r.mcp.sent("endpoint_reply"))) == (1, 3)


def test_a_broken_handler_answers_with_an_error_code(tmp_path):
    r = relay(tmp_path, lambda item: item["tool"])  # a webhook item has no tool
    r.one({"message_id": "m1", "kind": "webhook"})
    assert r.mcp.sent("endpoint_reply") == [{"message_id": "m1", "error": {"code": "internal_error"}}]


def test_secrets_do_not_reach_the_log(tmp_path):
    log = Log(tmp_path / "log.jsonl")
    log("item", item={"world": {"operator_token": "abc-1", "webhook_secret": "abc-2", "mcp_url": "u"}, "note": "Bearer abc-3"})
    text = (tmp_path / "log.jsonl").read_text()
    assert "abc-" not in text and json.loads(text)["item"]["world"]["mcp_url"] == "u"
    assert mask({"headers": {"a": "abc"}}) == {"headers": "***"}
