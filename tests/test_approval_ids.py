"""Two approvals must never share an id: the owner's answer has to reach the right one."""
from tests.fakes import build, mail, say, talk

T = {"product": "delivery-harness", "subject": "A question for {company}", "body": "Hello {name},\n\n{line}\n\nA pilot is 900 USD.",
     "expected_reply_percent": 10, "why": "short"}


def test_two_templates_of_one_product_with_long_names_both_reach_the_owner(tmp_path):
    ex = build(tmp_path, {"template_needed": [say(("propose_template", T)), say(("propose_template", T))]})
    for n in (1, 2):  # the ids differ only after 48 characters
        ex.add_event(f"template-needed:delivery-harness@{n}", "template_needed", None, {"product": "delivery-harness"})
    ex.drain()
    asked = [r["args"]["approval_id"] for r in ex.service.seen("request_approval")]
    assert len(asked) == len(set(asked)) == 2
    assert [e["state"] for e in ex.s.rows("SELECT state FROM events ORDER BY id")] == ["done", "done"]


def test_a_new_draft_after_an_owner_change_asks_the_owner_again(tmp_path):
    ex = build(tmp_path, {"reply": [say(mail()), say(mail("A pilot is 1000 USD now."))],
                          "owner_message": [say(("set_price", {"product": "delivery-harness", "price": "pilot", "amount": 1000}))]})
    talk(ex)
    owner = ex.r.owner()
    ex.r.update("owner", owner["id"], {"rules": owner["rules"] + [{"id": "R13", "text": "I read every mail.", "owner": owner["id"], "scope": "business",
                "since": "2026-12-23", "check": {"type": "needs_approval", "tools": ["send_message"]}}]}, owner["id"], "test")
    ex.drain()
    ex.add_event("o1", "owner_message", None, {"body": "A pilot costs 1000 USD from now on."})
    ex.drain()
    ex.drain()
    asks = [r["args"] for r in ex.service.seen("request_approval")]
    assert [a["details"]["body"] for a in asks] == ["Thanks for your mail. A pilot is 900 USD.", "A pilot is 1000 USD now."]
    ex.add_event("d1", "owner_decision", None, {"approval_id": asks[1]["approval_id"], "decision": "approve"})
    ex.drain()
    assert [r["args"]["body"] for r in ex.service.seen("send_message")] == ["A pilot is 1000 USD now."]
