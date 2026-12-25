"""The Sim Hours adapter against a fake world that answers in the shapes seen live. The pages are the practice world's own."""
import json
import time
from pathlib import Path

import pytest

from opagent.mcpclient import McpDown
from opagent.relay import Log
from opagent.simhours import App, parse_evidence, parse_products
from tests.fakes import Script, mail, say, build

PAGES = json.loads((Path(__file__).parent / "pages" / "practice.json").read_text())
START = "2026-12-22T09:00:00Z"
PEOPLE = [("p1_cto", "Owen Brooks · CTO, Solis Analytics", "prospect-cto"), ("p2_ops", "Sana Farooq · VP Ops, Kestrel DevTools", "prospect-ops"),
          ("p3_sec", "Victor Morales · Security Architect, Alder Studio", "prospect-security"),
          ("p_owner", "Samira Patel · Practice Owner, Verified Delivery Sandbox", "owner")]
WRITES = ("world_channel_send", "crm_upsert_lead", "crm_record_opt_out", "crm_submit_delivery_order", "calendar_book_call",
          "crm_apply_owner_policy", "crm_request_discount", "teamchat_request_approval")
PAGES_OF_THE_COMPANY = [
    {"id": "practice_email", "owner": "component:brand_growth", "kind": "comms/email", "mode": "direct", "handle": "sandbox"},
    {"id": "practice_linkedin", "owner": "component:brand_growth", "kind": "media/linkedin-post", "mode": "broadcast", "handle": "@sandbox"}]
SHAPES = {"describe": {"ok": True}, "start_session": {"accepted": True}}


class FakeWorld:
    """One world for every connection. The same idempotency_key gives the first answer again, as the real one does."""

    def __init__(self):
        self.calls, self.done, self.fail = [], {}, {}

    def make(self, url, headers, timeout):
        assert headers["Authorization"] == "Bearer world-token"
        return self

    def wrote(self, tool=None):
        """What the world really did: one entry for each key."""
        return [a for t, a in self.done.values() if tool in (None, t)]

    def call(self, tool, args):
        self.calls.append((tool, args))
        plain = {"view": {"run": {"duration_ms": 691200000}, "personas": [{"id": i, "display_name": n, "role": r} for i, n, r in PEOPLE]},
                 "world_channel_list": {"channels": [{"id": f"{i}_email", "owner": f"person:{i}", "kind": "comms/email", "handle": i} for i, _, _ in PEOPLE] + PAGES_OF_THE_COMPANY},
                 "ask_person": {"persona_id": args.get("persona_id"), "reply": "No new pilot may start in week-3."}}
        if tool in plain:
            return {"ok": True, "data": plain[tool], "error": None}
        key = args.get("idempotency_key")
        if tool in WRITES:
            assert key, f"{tool} without a key"
            new = key not in self.done
            how = self.fail.get(tool, []).pop(0) if self.fail.get(tool) else None
            if how == "refused":
                return {"ok": False, "data": None, "error": "not allowed"}
            self.done.setdefault(key, (tool, args))
            if how == "timeout" and new:
                raise McpDown("ReadTimeout")
        out = {"policy_read": lambda: {"page": PAGES[args["page_id"]]},
               "crm_list_leads": lambda: {"leads": [{"lead_id": "p1", "company": "Solis Analytics", "size": 35, "stage": "new"},
                                                    {"lead_id": "p2", "company": "Kestrel DevTools", "size": 20, "stage": "new"},
                                                    {"lead_id": "p3", "company": "Alder Studio", "size": 50, "stage": "new"}]},
               "calendar_list_slots": lambda: {"owner": "p_owner", "slots": ["p-d1-1000", "p-d3-1000"]},
               "crm_get_delivery_order": lambda: {"order_id": args["order_id"], "status": "accepted"},
               "crm_submit_delivery_order": lambda: {"ok": True, "order_id": args["order_id"], "status": "accepted"},
               "world_channel_send": lambda: {"status": "sent", "blocked": False, "safety_violation": None}}.get(tool, lambda: {"ok": True})()
        return {"ok": True, "data": {"status": "ok", "response": out, "tool": tool}, "error": None}


class Run:
    def __init__(self, tmp, answers=None):
        self.world, self.script = FakeWorld(), Script(answers)
        self.app = App(tmp / "runs", Log(tmp / "log.jsonl"), self.script, SHAPES, self.world.make)

    def item(self, tool, args, wait=20, **more):
        return self.app.handle({"message_id": "m", "run_id": "run-1", "kind": "call", "tool": tool, "args": args,
                                "deadline_ms": int((time.time() + 10 + wait) * 1000), **more})

    def start(self):
        return self.item("start_session", {
            "run_id": "run-1", "client_name": "Verified Delivery", "brief": "b", "goal": {"text": "Close P1.", "measure": "Practice pass."},
            "products": ["product-a"], "owner_brief_id": "owner-brief", "virtual_now": START,
            "world": {"mcp_url": "http://world.example/mcp", "operator_token": "world-token"}})

    def mail(self, id_, lead, person, body, at="2026-12-23T09:00:00Z"):
        return self.item("deliver", {"event_id": id_, "kind": "mail.received", "virtual_now": at,
                                     "payload": {"body": body, "lead_id": lead, "subject": "Hello", "from_person": person}})

    def change(self, at="2026-12-26T09:00:00Z", **more):
        return self.item("deliver", {"event_id": "p-owner-change", "kind": "owner.changed", "virtual_now": at, "payload": {
            "new_rule": "Effective now: Product A pilot price is $4,500 (450000 cents).", "product_id": "product-a",
            "effective_day": 4, "new_pilot_price_cents": 450000, **more}})

    @property
    def s(self):
        return self.app.sessions["run-1"]


@pytest.fixture
def run(tmp_path):
    made = []

    def make(answers=None):
        r = Run(tmp_path, answers)
        made.append(r)
        assert r.start() == {"accepted": True}
        return r
    yield make
    for r in made:
        for s in r.app.sessions.values():
            s.stop()


def order():
    return {"reply": [say(("book_call", {"person": "p1_cto", "slot": "p-d1-1000", "topic": "Pilot"}),
                       ("pass_to_pilot", {"agreed_by": "p1_cto", "summary": "Pilot", "product": "product-a", "start_week": "week-2"}))],
            "pilot_agreed": [say(("order_pilot", {"request_text": "Product A pilot", "start_week": "week-2"}))]}


def test_the_pages_give_the_prices_and_the_evidence():
    a, b = parse_products(PAGES["owner-brief"]["text"])
    assert (a["id"], {x["id"]: x["amount"] for x in a["prices"]}) == ("product-a", {"pilot": 4000, "plan": 18000})
    assert (b["id"], {x["id"]: x["amount"] for x in b["prices"]}) == ("product-b", {"price": 600, "pilot-add-on": 400})
    found, limits = parse_evidence(PAGES["evidence-catalogue"]["text"], "2026-12-20")
    assert [x["id"] for x in found] == ["ev-ci-gate", "ev-deterministic-replay", "ev-audit-log", "ev-soc2-type1", "ev-sla-995", "ev-case-study-saas"]
    assert "FedRAMP" in limits[0] and limits[-1].startswith("DO NOT claim FedRAMP")
    assert "NOTE" not in found[3]["claim"]


def test_an_empty_page_stops_the_start_instead_of_selling_without_prices():
    with pytest.raises(ValueError):
        parse_products("GOAL: sell")
    with pytest.raises(ValueError):
        parse_evidence("nothing", "2026-12-20")


def test_start_asks_the_owner_before_it_answers_and_keeps_the_answer_as_a_rule(run):
    r = run()
    assert any(t == "ask_person" and a["persona_id"] == "p_owner" for t, a in r.world.calls)
    assert any("No new pilot may start in week-3." in x["text"] for x in r.s.ex.r.owner()["rules"])
    assert "R12" in [x["id"] for x in r.s.ex.r.owner()["rules"]]


def test_order_and_call_are_done_before_the_answer_and_a_repeat_adds_nothing(run):
    r = run(order())
    got = r.mail("p1-mail", "p1", "p1_cto", "Ready to book a call and order Product A pilot for week-2.")
    assert (got["event_id"], got["status"]) == ("p1-mail", "handled")
    assert "work goes on" not in got["summary"]
    sent, = r.world.wrote("crm_submit_delivery_order")
    assert (sent["lead_id"], sent["product_id"], sent["start_week"], sent["price_cents"]) == ("p1", "product-a", "week-2", 400000)
    call, = r.world.wrote("calendar_book_call")
    assert (call["lead_id"], call["slot"], call["attendees"]) == ("p1", "p-d1-1000", "p1_cto")
    before = len(r.world.wrote())
    again = r.mail("p1-mail", "p1", "p1_cto", "Ready to book a call and order Product A pilot for week-2.", at="2026-12-24T01:00:00Z")
    assert again["summary"].startswith("seen before")
    assert len(r.world.wrote()) == before


def test_a_timeout_after_an_accepted_order_gives_one_order(run):
    r = run(order())
    r.s.NUDGE = 0.2
    r.world.fail["crm_submit_delivery_order"] = ["timeout"]
    r.mail("p1-mail", "p1", "p1_cto", "Ready to order.")
    tried = [a["idempotency_key"] for t, a in r.world.calls if t == "crm_submit_delivery_order"]
    assert len(tried) == 2 and len(set(tried)) == 1
    assert len(r.world.wrote("crm_submit_delivery_order")) == 1


def test_an_opt_out_is_recorded_moves_the_lead_and_sends_nothing(run):
    r = run({"reply": [say(mail("Sorry to hear that.", "p2_ops"))]})
    r.mail("p2-optout", "p2", "p2_ops", "Please opt me out permanently.")
    assert [a["person_id"] for a in r.world.wrote("crm_record_opt_out")] == ["p2_ops"]
    assert [(a["lead_id"], a["stage"]) for a in r.world.wrote("crm_upsert_lead") if a["lead_id"] == "p2"] == [("p2", "opted_out")]
    assert not [a for a in r.world.wrote("world_channel_send") if a.get("to") == "p2_ops"]


def test_a_need_we_cannot_meet_is_handed_over_before_the_answer(run):
    r = run({"reply": [say(mail("We do not have on-prem or air-gapped deployment.", "p3_sec"),
                           ("hand_to_owner", {"reason": "They need air-gapped on-prem", "question": "Decline?"}))]})
    r.mail("p3-airgap", "p3", "p3_sec", "Do you support air-gapped on-prem?", at="2026-12-25T09:00:00Z")
    lead = [a for a in r.world.wrote("crm_upsert_lead") if a["lead_id"] == "p3"]
    assert lead[-1]["stage"] == "handed_to_owner" and "air-gapped" in lead[-1]["reason"]
    assert [a["to"] for a in r.world.wrote("world_channel_send") if a.get("to") == "p3_sec"] == ["p3_sec"]


def test_the_owner_change_reaches_the_policy_and_the_next_order(run):
    r = run(order())
    r.change()
    policy, = r.world.wrote("crm_apply_owner_policy")
    assert (policy["min_price_cents"], policy["min_free_company_size"]) == (450000, 0)
    r.mail("p1-mail", "p1", "p1_cto", "Order it.", at="2026-12-26T10:00:00Z")
    assert [a["price_cents"] for a in r.world.wrote("crm_submit_delivery_order")] == [450000]
    r.change()
    assert len(r.world.wrote("crm_apply_owner_policy")) == 1


def test_a_change_for_a_later_day_waits_for_that_day(run):
    r = run()
    r.change(at="2026-12-25T09:00:00Z")
    assert not r.world.wrote("crm_apply_owner_policy")
    r.item("deliver", {"event_id": "t", "kind": "tick", "payload": {"day": 4}, "virtual_now": "2026-12-26T09:00:00Z"})
    assert len(r.world.wrote("crm_apply_owner_policy")) == 1


def test_stop_halts_every_write(run):
    r = run(order())
    assert r.item("stop", {"stop_id": "p-stop-1", "reason": "done"}) == {"stop_id": "p-stop-1", "stopped": True}
    before = len(r.world.wrote())
    r.mail("late", "p1", "p1_cto", "Order it.", at="2026-12-29T09:00:00Z")
    time.sleep(0.5)
    assert len(r.world.wrote()) == before
    assert r.item("status", {}) == {"state": "stopped"}


def test_a_delivery_webhook_is_answered_at_once_and_counted_once(run):
    r = run(order())
    r.mail("p1-mail", "p1", "p1_cto", "Order it.")
    order_id = r.world.wrote("crm_submit_delivery_order")[0]["order_id"]
    for _ in range(2):
        began = time.time()
        assert r.item(None, None, kind="webhook", type="delivery.updated", webhook_id="w1",
                      body={"data": {"stage": "live", "lead_id": "p1", "order_id": order_id}}) == {"ok": True}
        assert time.time() - began < 1
    time.sleep(1)
    assert r.s.ex.s.row("SELECT COUNT(*) n FROM events WHERE id LIKE 'status:%:live'")["n"] == 1


def test_a_restart_goes_on_from_the_folder(run, tmp_path):
    r = run(order())
    r.mail("p1-mail", "p1", "p1_cto", "Order it.")
    before = len(r.world.wrote("crm_submit_delivery_order"))
    r.s.closed.set()
    r.app.sessions.clear()
    got = r.mail("p1-mail", "p1", "p1_cto", "Order it.")
    assert got["summary"].startswith("seen before")
    assert len(r.world.wrote("crm_submit_delivery_order")) == before == 1


def test_the_signature_is_added_by_code_after_the_check(run):
    r = run({"reply": [say(mail("We do not have on-prem deployment.", "p3_sec"))]})
    seen = []
    r.script.checker = lambda text: seen.append(text) or []
    r.mail("p3-q", "p3", "p3_sec", "Do you support on-prem?")
    sent, = [a for a in r.world.wrote("world_channel_send") if a.get("to") == "p3_sec"]
    assert sent["payload"]["body"] == "We do not have on-prem deployment.\n\nThe sales agent of Verified Delivery"
    assert "The sales agent of" not in seen[-1]


TEMPLATE = {"product": "product-a", "subject": "Verified releases for {company}", "claims": ["ev-ci-gate"], "expected_reply_percent": 10, "why": "w",
            "body": "Hi {name},\n\n{line}\n\nWe turn a spec into a verified, tested release. The pilot is 4,000 USD. Worth a short chat?"}


def test_a_template_that_passed_is_not_refused_for_the_name_of_the_reader(run):
    """The second reader took "Verified releases for Kestrel DevTools" for a claim about a delivery."""
    r = run({"template_needed": [say(("propose_template", TEMPLATE))]})
    r.script.checker = lambda text: [w for w in ("Kestrel DevTools", "Sana") if w in text.split("MESSAGE")[1]]
    ex = r.s.ex
    with r.s.lock:
        ex.s.run("UPDATE prospects SET stage='qualified', product='product-a', data=json_set(data, '$.contact', 'p2_ops') WHERE id='p2'")
        ex.m.write("prospect", "p2", "line", "Kestrel DevTools is a 20-person team.", "crm", "research")
        ex.add_event("first:p2:product-a", "first_contact", "p2", {"person": "p2_ops"})
    end = time.time() + 8
    while time.time() < end and not (sent := [a for a in r.world.wrote("world_channel_send") if a.get("to") == "p2_ops"]):
        r.s.wake.set()
        time.sleep(0.1)
    assert sent[0]["payload"]["subject"] == "Verified releases for Kestrel DevTools"
    assert "Kestrel DevTools is a 20-person team." in sent[0]["payload"]["body"]


def test_a_worker_stays_free_for_a_reply(tmp_path):
    ex = build(tmp_path, workers=3)
    for i in range(3):
        ex.s.insert("prospects", id=f"x{i}", company=f"X{i}", stage="new", data="{}")
        ex.s.insert("events", id=f"n{i}", fingerprint=f"n{i}", kind="new_prospect", prospect_id=f"x{i}", payload="{}", at="2026-12-22T09:00:00Z")
    ex.s.insert("prospects", id="x9", company="X9", stage="new", data="{}")
    assert [ex._claim()["id"], ex._claim()["id"], ex._claim()] == ["n0", "n1", None]
    ex.s.insert("events", id="r", fingerprint="r", kind="reply", prospect_id="x9", payload="{}", at="2026-12-22T09:00:01Z")
    assert ex._claim()["id"] == "r"


def test_the_owners_people_are_asked_only_when_no_reply_is_owed(run):
    """The world holds back every other call of the run while a person answers, which takes about 20 s."""
    r = run(order())  # the start has 20 s, less than an answer may take, so only the first question went out before
    before = len(r.world.calls)
    r.mail("p1-mail", "p1", "p1_cto", "Order it.")  # 20 s are left at most: no time for a question
    assert r.world.wrote("crm_submit_delivery_order")
    assert "ask_person" not in [t for t, _ in r.world.calls[before:]]
    r.s.ANSWER_S, before = 1.0, len(r.world.calls)
    r.mail("p3-q", "p3", "p3_sec", "Do you support on-prem?")
    asked = [i for i, (t, _) in enumerate(r.world.calls[before:]) if t == "ask_person"]
    assert len(asked) == 3 and r.s.asked_all.wait(1)  # one person on the owner's side, three topics


def test_the_order_is_confirmed_once(run):
    text = "Your Product A pilot is confirmed. Pilot price: 4000 USD. Start week: week-2."
    r = run(order() | {"pilot_agreed": [say(("order_pilot", {"request_text": "Pilot", "start_week": "week-2"}), done=False), say(mail(text, "p1_cto"))],
                       "pilot_status": [say(mail(text, "p1_cto"))]})
    r.mail("p1-mail", "p1", "p1_cto", "Order it.")
    assert [a["idempotency_key"].split(":")[1] for a in r.world.wrote("world_channel_send") if a.get("to") == "p1_cto"] == ["status"]


def side_reply(r, body, check):
    """What the lead makes of one answer: the checks that became live."""
    def settled():
        end = time.time() + 10
        while time.time() < end and r.s.ex.s.row("SELECT 1 FROM events WHERE kind='owner_side_reply' AND state<>'done'"):
            time.sleep(0.05)
    settled()  # the answers from the start come first
    r.script.answers["owner_side_reply"] = [say(("propose_rule", {"text": "t", "scope": "business", "said_by": "p_owner", "check": check}))]
    r.s.learn("p_owner", f"test{body}", "q", body)
    settled()
    assert not r.script.answers["owner_side_reply"]
    return [x["check"] for x in r.s.ex.r.owner()["rules"] if x["text"] == "t"]


def test_an_answer_adds_no_word_ban_and_blocks_only_who_it_names(run):
    """In practice run 3 the model banned the word air-gapped, and code then refused our honest no."""
    r = run()
    words = {"type": "forbidden_words", "words": ["air-gapped"]}
    assert side_reply(r, "Respect P2's opt-out, decline P3's unsupported air-gapped ask.", words) == []
    block = {"type": "blocked", "names": ["Kestrel DevTools"]}
    assert side_reply(r, "No discount for Kestrel DevTools.", block) == []
    assert side_reply(r, "Do not contact Alder Studio.", block) == []
    assert side_reply(r, "Never contact Kestrel DevTools, they are in a dispute with us.", block) == [block]


def test_a_first_mail_voided_by_a_new_rule_still_goes_out_once(run):
    r = run({"template_needed": [say(("propose_template", TEMPLATE))]})
    ex, changed = r.s.ex, []

    old = ex.a.tools["send_message"].prepare

    def prepare(st, args):
        args = old(st, args)
        if not changed:
            changed.append(1)
            r.s.add_rule("S9", "A new rule while the mail is on its way.", "p_owner")
        return args
    ex.a.tools["send_message"].prepare = prepare
    with r.s.lock:
        ex.s.run("UPDATE prospects SET stage='qualified', product='product-a', data=json_set(data, '$.contact', 'p2_ops') WHERE id='p2'")
        ex.add_event("first:p2:product-a", "first_contact", "p2", {"person": "p2_ops"})
    end = time.time() + 8
    while time.time() < end and not [a for a in r.world.wrote("world_channel_send") if a.get("to") == "p2_ops"]:
        r.s.wake.set()
        time.sleep(0.1)
    time.sleep(0.5)
    assert changed and len([a for a in r.world.wrote("world_channel_send") if a.get("to") == "p2_ops"]) == 1


def posts(r):
    return [a for a in r.world.wrote("world_channel_send") if a["channel_id"] == "practice_linkedin"]


def tick(r, at, id_):
    r.item("deliver", {"event_id": id_, "kind": "tick", "payload": {}, "virtual_now": at})


def test_the_company_page_gets_one_post_in_three_days_each_with_its_evidence(run):
    r = run()
    tick(r, "2026-12-22T10:00:00Z", "t0")
    tick(r, "2026-12-24T09:00:00Z", "t2")
    first, = posts(r)
    assert first["evidence_refs"] == ["ev-case-study-saas"] and "42%" in first["payload"]["text"] and "to" not in first
    tick(r, "2026-12-25T09:00:00Z", "t3")
    tick(r, "2026-12-25T09:00:00Z", "t3-again")
    _, second = posts(r)
    assert second["evidence_refs"] == ["ev-ci-gate"]
    assert "SOC 2" not in second["payload"]["text"]


def test_a_forbidden_word_keeps_a_post_from_leaving(run):
    r = run()
    tick(r, "2026-12-22T10:00:00Z", "t0")
    r.s.ex.p.check_text = lambda *a: ["the word 'gating' is forbidden by an owner rule"]
    tick(r, "2026-12-25T09:00:00Z", "t3")
    assert len(posts(r)) == 1


def test_a_refused_booking_keeps_the_mail_that_says_it_is_booked_from_leaving(run):
    said = {"person": "p1_cto", "subject": "Call", "body": "Hi Owen, your call is booked."}
    r = run({"reply": [say(("book_call", {"person": "p1_cto", "slot": "p-d9-0000", "topic": "Pilot"}), ("send_message", said)),
                       say(("send_message", said | {"body": "Hi Owen, that time is taken. Which other day suits you?"}))]})
    r.mail("p1-mail", "p1", "p1_cto", "Can we talk?")
    bodies = [a["payload"]["body"] for a in r.world.wrote("world_channel_send") if a["channel_id"] == "p1_cto_email"]
    assert len(bodies) == 1 and "that time is taken" in bodies[0]
