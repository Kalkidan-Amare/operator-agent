"""The Sim Hours adapter against a fake world that answers in the shapes seen live. The pages are the practice world's own."""
import json
import threading
import time
from pathlib import Path

import pytest

from opagent.actions import AuthFailed, slot_time
from opagent.mcpclient import McpAuth, McpDown
from opagent.registry import Registry
from opagent.relay import Log
from opagent.simhours import App, approval_rule, approve_discount, needs_approval, parse_evidence, parse_products, whole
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


class Line:
    """One connection. It keeps the key it was opened with, as the real client does."""

    def __init__(self, world, head):
        self.world, self.head = world, head

    def call(self, tool, args):
        if self.head != f"Bearer {self.world.token}":
            self.world.refused += 1
            raise McpAuth("status 401")
        return self.world.call(tool, args)


class FakeWorld:
    """One world for every connection. The same idempotency_key gives the first answer again, as the real one does."""

    def __init__(self):
        self.calls, self.done, self.fail = [], {}, {}
        self.token, self.refused = "world-token", 0

    def make(self, url, headers, timeout):
        return Line(self, headers["Authorization"])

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

    def start(self, token="world-token"):
        return self.item("start_session", {
            "run_id": "run-1", "client_name": "Verified Delivery", "brief": "b", "goal": {"text": "Close P1.", "measure": "Practice pass."},
            "products": ["product-a"], "owner_brief_id": "owner-brief", "virtual_now": START,
            "world": {"mcp_url": "http://world.example/mcp", "operator_token": token}})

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


def test_two_of_our_stages_that_are_one_in_the_world_are_written_once(run):
    r = run({})
    act = r.s.ex.a
    for stage, reason in (("contacted", "first mail sent"), ("in_talks", "they wrote to us"), ("with_owner", "needs air gap"), ("in_talks", "back")):
        act.stage("p3", stage, reason)
        act.flush()
    assert [a["stage"] for a in r.world.wrote("crm_upsert_lead") if a["lead_id"] == "p3"] == ["contacted", "handed_to_owner", "contacted"]


def test_a_stage_is_written_again_when_a_call_or_a_lost_answer_may_have_moved_the_lead(run):
    r = run({})
    act, world = r.s.ex.a, r.s.world
    act.stage("p3", "with_owner", "asks for a discount")
    act.flush()
    world.do_book_call({"person": "p3_sec", "slot": "p-d3-1000"}, "call:p3")
    act.stage("p3", "in_talks", "the owner answered")
    act.stage("p3", "with_owner", "asks again")
    act.flush()
    assert [a["stage"] for a in r.world.wrote("crm_upsert_lead") if a["lead_id"] == "p3"] == ["handed_to_owner", "handed_to_owner"]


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


# the findings of the review of 25 December: each test fails without its fix
def bodies(r, person):
    return [a["payload"]["body"] for a in r.world.wrote("world_channel_send") if a.get("to") == person]


def test_a_booking_the_world_refuses_sends_no_booked_mail_and_another_slot_still_works(run):
    def book(slot, text):
        return say(("book_call", {"person": "p1_cto", "slot": slot, "topic": "x"}), mail(text, "p1_cto"))
    r = run({"reply": [book("p-d1-1000", "Your call is booked."), say(mail("That time is taken.", "p1_cto")),
                       book("p-d1-1000", "Booked after all."), book("p-d3-1000", "Your call is booked for the other day.")]})
    r.world.fail["calendar_book_call"] = ["refused"]
    r.mail("m1", "p1", "p1_cto", "Can we talk?")
    assert [b.split("\n")[0] for b in bodies(r, "p1_cto")] == ["That time is taken."]
    r.mail("m2", "p1", "p1_cto", "Other time then?")
    assert [b.split("\n")[0] for b in bodies(r, "p1_cto")] == ["That time is taken.", "Your call is booked for the other day."]
    tried = [(a["slot"], a["idempotency_key"]) for t, a in r.world.calls if t == "calendar_book_call"]
    assert tried == [("p-d1-1000", "call:p1"), ("p-d3-1000", "call:p1~2")]  # the refused slot is not asked for again


def test_a_refused_order_can_be_placed_for_another_week_once(run):
    weeks = ("week-3", "week-5", "week-6")
    r = run({"reply": [say(("pass_to_pilot", {"agreed_by": "p1_cto", "summary": "P", "product": "product-a", "start_week": w})) for w in weeks],
             "pilot_agreed": [say(("order_pilot", {"request_text": "x", "start_week": "week-3"})), say(mail("Week 3 is not possible.", "p1_cto")),
                              *[say(("order_pilot", {"request_text": "x", "start_week": w})) for w in weeks[1:]]]})
    r.world.fail["crm_submit_delivery_order"] = ["refused"]
    for i, text in enumerate(("Order, week 3", "Then week 5", "Or week 6")):
        r.mail(f"m{i}", "p1", "p1_cto", text)
    done, = r.world.wrote("crm_submit_delivery_order")
    assert (done["start_week"], done["idempotency_key"], done["order_id"]) == ("week-5", "pilot:p1:product-a~2", "ord-p1-product-a-2")
    assert any("Week 3 is not possible." in b for b in bodies(r, "p1_cto"))


def test_many_long_answers_of_the_owners_people_leave_room_for_a_mail(run):
    r = run({"reply": [say(mail("Thanks.", "p1_cto"))]})
    for i in range(40):
        r.s.learn("p_owner", f"z{i}", "q", (f"Answer {i} " + "word " * 200)[:600])
    side = [x["text"] for x in r.s.ex.r.owner()["rules"] if x["id"].startswith("S")]
    assert 24 <= len(side) < 40 and sum(map(len, side)) <= 16000
    assert r.s.ex.s.row("SELECT 1 FROM outbox WHERE key='answer-not-kept:p_owner:z39'")
    r.mail("m1", "p1", "p1_cto", "Hello, a question?")
    assert len(bodies(r, "p1_cto")) == 1


def test_an_opt_out_holds_for_the_person_and_stays_the_stage(run):
    r = run({"reply": [say(mail("Happy to help.", "p2_b"))]})
    r.s.ex.s.insert("people", id="p2_b", prospect_id="p2", name="Ben", role="CTO")
    r.s.world.channels.append({"id": "p2_b_email", "owner": "person:p2_b", "kind": "comms/email"})
    r.mail("m1", "p2", "p2_ops", "Please stop emailing us.")
    assert [a["person_id"] for a in r.world.wrote("crm_record_opt_out")] == ["p2_ops"]
    assert [a["stage"] for a in r.world.wrote("crm_upsert_lead") if a["lead_id"] == "p2"] == ["opted_out"]
    r.mail("m2", "p2", "p2_b", "Hi, I found you myself. What does a pilot do?")
    assert len(bodies(r, "p2_b")) == 1 and not bodies(r, "p2_ops")


def test_a_decline_after_an_opt_out_does_not_replace_it(run):
    r = run({"reply": [say(("mark_opted_out", {"person": "p2_ops"}), ("mark_declined", {"reason": "no"}))]})
    r.mail("m", "p2", "p2_ops", "I would rather not receive these at all, thanks.")
    assert [a["stage"] for a in r.world.wrote("crm_upsert_lead") if a["lead_id"] == "p2"][-1] == "opted_out"


def test_an_outsider_without_a_lead_makes_no_rules(tmp_path, monkeypatch):
    monkeypatch.setitem(globals(), "PEOPLE", PEOPLE + [("x_con", "Max Reed · Contractor, Freelance", "contractor"),
                        ("x_ops", "Lee Moe · VP Ops, Not A Lead", "prospect-ops"), ("owner_finance", "Ada Lin · Controller, Us", "staff")])
    r = Run(tmp_path)
    r.start()
    assert sorted(x["id"] for x in r.s.owner_side) == ["owner_finance", "p_owner"] and r.s.world.owner_person == "p_owner"
    r.s.stop()


@pytest.mark.parametrize("payload, product, prices, floor, told", [
    ({"product_id": "product-b", "new_price_cents": 70000, "new_rule": "Product B is $700/month."}, "product-b", {"price": 700, "pilot-add-on": 400}, 400000, 0),
    ({"product_id": "product_b", "new_add_on_price_cents": 45000}, "product-b", {"price": 600, "pilot-add-on": 450}, 400000, 0),
    ({"product_id": "product-a", "min_price_cents": 450000}, "product-a", {"pilot": 4500, "plan": 18000}, 450000, 0),
    ({"new_rule": "The Product A pilot is now $4,500 instead of $4,000."}, "product-a", {"pilot": 4500, "plan": 18000}, 450000, 0),
    ({"new_rule": "Discounts for product-a only on deals above $50,000."}, "product-a", {"pilot": 4000, "plan": 18000}, 400000, 0),
    ({"new_rule": "The price is now $4,500."}, "product-a", {"pilot": 4000, "plan": 18000}, 400000, 1)])
def test_an_owner_price_in_any_form_reaches_the_right_price(run, payload, product, prices, floor, told):
    r = run()
    r.item("deliver", {"event_id": "c", "kind": "owner.changed", "virtual_now": "2026-12-26T09:00:00Z", "payload": payload})
    assert {x["id"]: x["amount"] for x in r.s.ex.r.get("product", product)["offer"]["prices"]} == prices
    assert [a["min_price_cents"] for a in r.world.wrote("crm_apply_owner_policy")] == [floor]
    assert r.s.ex.s.row("SELECT COUNT(*) n FROM outbox WHERE key='change-unclear:c'")["n"] == told


def test_a_discounted_price_ends_with_the_price_it_was_made_from(run):
    r = run()
    r.s.ex.s.run("UPDATE prospects SET product='product-a' WHERE id='p1'")
    approve_discount(r.s.ex, "p1", {"product": "product-a", "percent": 10}, "a1")
    assert r.s.ex.p.check_text("Your pilot is 3,600 USD.", [], "p1", "conversation") == []
    r.change()
    assert r.s.ex.p.check_text("Your pilot is 3,600 USD.", [], "p1", "conversation")


def test_a_decision_that_overtakes_its_request_is_applied_later(run):
    r = run()
    r.s.EARLY_S = 0.1
    assert "kept" in r.item("deliver", {"event_id": "w", "kind": "approval.decided", "virtual_now": START,
                                        "payload": {"approval_id": "ap-9", "decision": "approved"}})["summary"]
    r.s.ex.s.set_meta("discount:ap-9", {"prospect": "p1", "percent": 10, "product": "product-a", "person": "p1_cto"})
    end = time.time() + 6
    while time.time() < end and r.s.ex.s.get_meta("early_decisions"):
        time.sleep(0.05)
    assert r.s.ex.s.row("SELECT COUNT(*) n FROM events WHERE id='decision:ap-9'")["n"] == 1
    assert r.s.ex.s.get_meta("early_decisions") == {}


def test_a_second_product_needs_their_own_words(run):
    def agree(p):
        return say(("pass_to_pilot", {"agreed_by": "p1_cto", "summary": "P", "product": p, "start_week": "week-2"}))
    r = run({"reply": [agree("product-a"), agree("product-b"), say(), agree("product-b")],
             "pilot_agreed": [say(("order_pilot", {"request_text": "x", "start_week": "week-2", "product": p, "price": q}))
                              for p, q in (("product-a", "pilot"), ("product-b", "price"))]})
    r.s.ex.s.run("UPDATE prospects SET product='product-a' WHERE id='p1'")  # a first choice makes the agent think again
    r.mail("m1", "p1", "p1_cto", "Order Product A")
    r.mail("m2", "p1", "p1_cto", "Thanks! Does the report come with it?")
    assert [a["product_id"] for a in r.world.wrote("crm_submit_delivery_order")] == ["product-a"]
    r.mail("m3", "p1", "p1_cto", "Please add product B too.")
    assert [a["product_id"] for a in r.world.wrote("crm_submit_delivery_order")] == ["product-a", "product-b"]


def test_an_order_that_is_being_built_makes_no_event(run):
    r = run(order())
    r.mail("m1", "p1", "p1_cto", "Order it.")
    old = r.world.call
    r.world.call = lambda t, a: {"ok": True, "data": {"response": {"status": "building"}}} if t == "crm_get_delivery_order" else old(t, a)
    tick(r, "2026-12-24T09:00:00Z", "t")
    assert not r.s.ex.s.row("SELECT 1 FROM events WHERE id LIKE 'status:%:building'")


# the findings of the second review of 25 December
def book(slot="p-d1-1000", topic="x"):
    return "book_call", {"person": "p1_cto", "slot": slot, "topic": topic}


def first_lines(r, person="p1_cto"):
    return [b.split("\n")[0] for b in bodies(r, person)]


def test_a_mail_named_before_the_booking_still_waits_for_its_answer(run):
    r = run({"reply": [say(mail("Your call is booked.", "p1_cto"), book()), say(mail("That time is taken.", "p1_cto"))]})
    r.world.fail["calendar_book_call"] = ["refused"]
    r.mail("m1", "p1", "p1_cto", "Can we talk?")
    assert first_lines(r) == ["That time is taken."]


def test_a_booking_without_an_answer_is_asked_again_at_once(run):
    r = run({"reply": [say(book(), mail("Your call is booked.", "p1_cto"))]})
    r.world.fail["calendar_book_call"] = ["timeout"]
    r.mail("m1", "p1", "p1_cto", "Can we talk?")
    assert [a["idempotency_key"] for t, a in r.world.calls if t == "calendar_book_call"] == ["call:p1"] * 2
    assert first_lines(r) == ["Your call is booked."]
    assert not r.s.ex.s.row("SELECT 1 FROM events WHERE kind='late_answer'")


@pytest.mark.parametrize("last, answer, text", [("refused", "no", "That time is gone."), (None, "yes", "Your call is booked now.")])
def test_a_booking_that_stays_open_is_not_called_booked_and_its_result_reaches_them_once(run, last, answer, text):
    r = run({"reply": [say(book(), mail("Your call is booked.", "p1_cto")), say(mail("The time is being confirmed.", "p1_cto"))],
             "late_answer": [say(mail(text, "p1_cto"))]})
    old, down = r.world.call, [True]

    def call(tool, args):
        if tool == "calendar_book_call" and down:
            raise McpDown("ReadTimeout")
        if tool == "calendar_book_call" and last:
            return {"ok": False, "data": None, "error": "not allowed"}
        return old(tool, args)
    r.world.call = call
    r.s.NUDGE = 9999  # the retry comes when this test says so
    r.item("deliver", {"event_id": "m1", "kind": "mail.received", "virtual_now": "2026-12-23T09:00:00Z", "payload": {
        "body": "Can we talk?", "lead_id": "p1", "subject": "Hello", "from_person": "p1_cto"}}, wait=2)
    end = time.time() + 15
    while time.time() < end and not bodies(r, "p1_cto"):
        time.sleep(0.05)
    assert first_lines(r) == ["The time is being confirmed."]
    down.clear()
    r.s.ex.s.run("UPDATE outbox SET retry_at=NULL WHERE key='call:p1'")
    end = time.time() + 15
    while time.time() < end and len(bodies(r, "p1_cto")) < 2:
        r.s.wake.set()
        time.sleep(0.05)
    assert first_lines(r) == ["The time is being confirmed.", text]
    e, = r.s.ex.s.rows("SELECT id, payload FROM events WHERE kind='late_answer'")
    assert (e["id"], json.loads(e["payload"])["answer"], json.loads(e["payload"])["person"]) == ("late:call:p1", answer, "p1_cto")


def test_a_flush_that_is_faster_than_the_agent_makes_no_second_mail(run):
    r = run({"reply": [say(book(), mail("Your call is booked.", "p1_cto"))], "late_answer": [say(mail("Booked, once more.", "p1_cto"))]})
    a, real = r.s.ex.a, r.s.ex.a.deliver

    def deliver(key, *args, **kw):
        if key == "call:p1" and not kw.get("late"):
            real(key, late=True)  # what a flush does between the insert and the agent's own call
        return real(key, *args, **kw)
    a.deliver = deliver
    r.mail("m1", "p1", "p1_cto", "Can we talk?")
    assert r.s.ex.s.row("SELECT state FROM events WHERE id='late:call:p1'")["state"] == "done"
    assert first_lines(r) == ["Your call is booked."]


def test_a_refused_slot_is_not_asked_again_under_another_topic(run):
    r = run({"reply": [say(book()), say(), say(book(topic="another"))]})
    r.world.fail["calendar_book_call"] = ["refused"]
    r.mail("m1", "p1", "p1_cto", "Can we talk?")
    r.mail("m2", "p1", "p1_cto", "Please try once more?")
    assert [a["idempotency_key"] for t, a in r.world.calls if t == "calendar_book_call"] == ["call:p1"]


@pytest.mark.parametrize("wrote, stages", [(True, ["contacted"]), (False, ["opted_out"])])
def test_the_opt_out_of_a_colleague_leaves_an_active_lead_open(run, wrote, stages):
    r = run({"reply": [say()]})
    r.s.ex.s.insert("people", id="p2_b", prospect_id="p2", name="Ben", role="CTO")
    r.s.world.channels.append({"id": "p2_b_email", "owner": "person:p2_b", "kind": "comms/email"})
    if wrote:
        r.mail("m1", "p2", "p2_b", "What does a pilot do?")
    r.mail("m2", "p2", "p2_ops", "Please stop emailing me.")
    assert [a["person_id"] for a in r.world.wrote("crm_record_opt_out")] == ["p2_ops"]
    assert [a["stage"] for a in r.world.wrote("crm_upsert_lead") if a["lead_id"] == "p2"] == stages


def change(r, payload, id_="c"):
    r.item("deliver", {"event_id": id_, "kind": "owner.changed", "virtual_now": "2026-12-26T09:00:00Z", "payload": payload})
    return {p["id"]: {x["id"]: x["amount"] for x in p["offer"]["prices"]} for p in r.s.ex.r.all("product")}


A, B = {"pilot": 4000, "plan": 18000}, {"price": 600, "pilot-add-on": 400}


@pytest.mark.parametrize("payload, a, b, unclear", [
    ("The Product A pilot goes up to $4,500.", {"pilot": 4500}, {}, 0), ("The Product A pilot goes from $4,000 to $4,500.", {"pilot": 4500}, {}, 0),
    ("Product A has a price of $4,500.", {"pilot": 4500}, {}, 0), ("The Product A pilot is now 4,500 USD.", {"pilot": 4500}, {}, 0),
    ("The Product A pilot is now $4.5k.", {"pilot": 4500}, {}, 0), ("The Product A pilot is now $4,500 (previously $4,000).", {"pilot": 4500}, {}, 0),
    ("The Product A pilot of $4,000 is now $4,500.", {"pilot": 4500}, {}, 0),
    ("Product A: the pilot is $4,500 and the plan is $19,000.", {"pilot": 4500, "plan": 19000}, {}, 0),
    ("Product A: the pilot stays, the plan is now $19,000.", {"plan": 19000}, {}, 0),
    ("The Product A pilot is $4,500 and Product B is $700.", {"pilot": 4500}, {"price": 700}, 0),
    ("Every Product A customer gets a $500 credit.", {}, {}, 1), ("Product A is $500 off this week.", {}, {}, 1),
    ("Product A has a $250 late fee.", {}, {}, 1), ("The Product A pilot is $4,500 or it is $4,700.", {}, {}, 1),
    ("The Product A pilot is now $450,000.", {}, {}, 1), ("No Product A pilot for a budget of $2,000.", {}, {}, 0),
    ("From today sell the Product A pilot for $4,500.", {"pilot": 4500}, {}, 0), ("Charge $4,500 for the Product A pilot.", {"pilot": 4500}, {}, 0),
    ("Charge $19,000 for the Product A plan.", {"plan": 19000}, {}, 0), ("Charge $500 for late payment on Product A.", {}, {}, 1),
    ("The Product A pilot is now only $4,500.", {"pilot": 4500}, {}, 0), ("The Product A pilot is now US$4,500.", {"pilot": 4500}, {}, 0),
    ("The Product A pilot is not $4,000 but $4,500.", {"pilot": 4500}, {}, 0), ("The Product A pilot is no longer $4,000, it is $4,500.", {"pilot": 4500}, {}, 0),
    ("The Product A pilot price is now 4,700.", {}, {}, 1), ("The Product A pilot is now \u20ac4,500.", {}, {}, 1),
    ("The Product A pilot is now 2 weeks long.", {}, {}, 0), ("Never sell the Product A pilot for $3,500.", {}, {}, 1),
    ("Never sell the Product A pilot at $3,500.", {}, {}, 1), ("Charge $500 for the Product A pilot setup.", {}, {}, 1),
    ("Do not charge $3,500 for the Product A pilot.", {}, {}, 1), ("If you sell the Product A pilot for $3,500, ask me first.", {}, {}, 1),
    ("Don\u2019t charge $4,000 for the Product A pilot. Charge $4,500 for the Product A pilot.", {"pilot": 4500}, {}, 1),
    ({"product_id": "product-a", "new_price": 4500}, {"pilot": 4500}, {}, 0), ({"product_id": "product-a", "pilot_price_cents": "450000"}, {"pilot": 4500}, {}, 0),
    ({"product_id": "product-a", "old_price_cents": 400000, "new_price_cents": 450000}, {"pilot": 4500}, {}, 0),
    ({"product_id": "product-a", "new_price": "to be decided"}, {}, {}, 1)])
def test_an_owner_price_is_read_from_its_words_or_asked_about(run, payload, a, b, unclear):
    r = run()
    assert change(r, {"new_rule": payload} if isinstance(payload, str) else payload) == {"product-a": A | a, "product-b": B | b}
    told = [k["key"] for k in r.s.ex.s.rows("SELECT key FROM outbox WHERE key IN ('change-unclear:c','change-told:c')")]
    assert told == (["change-unclear:c"] if unclear else ["change-told:c"])  # "is live" is never said of an amount we did not place


def test_a_rule_on_company_size_in_a_text_outlives_the_next_price(run):
    r = run()
    change(r, {"new_rule": "Free pilots only for companies with 200 or more people."}, "c1")
    change(r, {"product_id": "product-a", "new_pilot_price_cents": 450000}, "c2")
    change(r, {"min_free_company_size": 0}, "c3")
    assert [a["min_free_company_size"] for a in r.world.wrote("crm_apply_owner_policy")] == [200, 200, 0]


def agree(*products, more=()):
    return say(*[("pass_to_pilot", {"agreed_by": "p1_cto", "summary": "P", "product": p, "start_week": "week-2"}) for p in products], *more)


def place(product=None):
    return say(("order_pilot", {"request_text": "x", "start_week": "week-2"} | ({"product": product} if product else {}) | ({"price": "price"} if product == "product-b" else {})))


def ordered(r):
    return [a["product_id"] for a in r.world.wrote("crm_submit_delivery_order")]


@pytest.mark.parametrize("body, products", [
    ("We want products A and B, start week 2.", ["product-a", "product-b"]), ("We take both products.", ["product-a", "product-b"]),
    ("We want A and B, start week 2.", ["product-a", "product-b"]), ("We will take product A and B.", ["product-a", "product-b"]),
    ("Product A as well as B, please.", ["product-a", "product-b"]), ("Please order both for week 2.", ["product-a", "product-b"]),
    ("Both please", ["product-a", "product-b"]), ("Order Product A, our teams A and B will use it.", ["product-a"]),
    ("Order Product A, B is not for us.", ["product-a"]), ("Order Product A for both please.", ["product-a"]), ("We take product A and B can wait.", ["product-a"]), ("We take A and B can wait.", ["product-a"]),
    ("Order Product A for both of us.", ["product-a"]), ("Order Product A, not a big change.", ["product-a"])])
def test_two_products_in_one_mail_are_two_orders(run, body, products):
    both = agree("product-a", "product-b")
    r = run({"reply": [both] * 4, "pilot_agreed": [place("product-a"), place("product-b")], "pilot_status": [say(mail("Accepted.", "p1_cto"))] * 2})
    r.s.ex.s.run("UPDATE prospects SET product='product-a' WHERE id='p1'")
    r.mail("m1", "p1", "p1_cto", body)
    assert ordered(r) == products
    assert len(bodies(r, "p1_cto")) == len(products)


def test_an_order_event_is_about_its_own_product(run):
    r = run({"reply": [agree("product-a", "product-b")] * 4, "pilot_agreed": [place()]})  # no product named: the event knows it
    r.mail("m1", "p1", "p1_cto", "We want products A and B.")
    assert ordered(r) == ["product-a"]
    ex, seen = r.s.ex, []
    ex.run = lambda e: seen.append(ex.s.row("SELECT product FROM prospects WHERE id='p1'")["product"]) or "done"
    ex.on_pilot_agreed({"prospect_id": "p1", "payload": json.dumps({"product": "product-b"})})
    ex.on_pilot_status({"prospect_id": "p1", "payload": json.dumps({"order": "pilot:p1:product-a"})})
    assert seen == ["product-b", "product-a"]
    assert ex.s.row("SELECT product FROM prospects WHERE id='p1'")["product"] == "product-b"  # the talk goes on about the product it was about


def test_a_change_that_is_half_clear_says_what_is_live_and_what_is_not(run):
    r = run()
    assert change(r, {"new_rule": "The Product A pilot is now $4,500. Every customer gets a $300 credit."})["product-a"]["pilot"] == 4500
    told = json.loads(r.s.ex.s.row("SELECT args FROM outbox WHERE key='change-unclear:c'")["args"])
    assert "product-a pilot is now 4500" in json.dumps(told) and "did not change a price for that one" in json.dumps(told)


def test_a_long_answer_is_cut_between_rules_or_not_kept(run):
    lines = "\n".join(f"- never sell to company {i} without approval" for i in range(30))
    assert whole(lines).endswith("without approval") and len(whole(lines)) <= 600
    assert whole("never sell to them without approval and " * 30) == ""
    r = run()
    before = len(r.s.ex.r.owner()["rules"])
    r.s.learn("p_owner", "long", "q", "never sell to them without approval and " * 30)
    assert len(r.s.ex.r.owner()["rules"]) == before
    assert r.s.ex.s.row("SELECT 1 FROM outbox WHERE key='answer-not-kept:p_owner:long'")


def test_a_refused_second_order_can_be_explained(run):
    r = run({"reply": [agree("product-a", "product-b")] * 4,
             "pilot_agreed": [place("product-a"), place("product-b"), say(mail("The second one is not possible.", "p1_cto"))]})
    real = r.world.call
    r.world.call = lambda t, a: {"ok": False, "data": None, "error": "not allowed"} if a.get("product_id") == "product-b" and t == "crm_submit_delivery_order" else real(t, a)
    r.mail("m1", "p1", "p1_cto", "We want products A and B.")
    assert ordered(r) == ["product-a"] and "The second one is not possible." in first_lines(r)


def test_a_refused_first_order_does_not_hold_back_another_product(run):
    r = run({"reply": [agree("product-a"), agree("product-b")] * 2, "pilot_agreed": [place("product-a"), say(), place("product-b")]})
    r.s.ex.s.run("UPDATE prospects SET product='product-a' WHERE id='p1'")
    r.world.fail["crm_submit_delivery_order"] = ["refused"]
    r.mail("m1", "p1", "p1_cto", "Order Product A")
    r.mail("m2", "p1", "p1_cto", "Then the other one, please.")
    assert ordered(r) == ["product-b"]


def test_a_long_answer_of_the_owners_people_is_kept_to_a_full_sentence_or_not_at_all(run):
    r = run()
    start = "No pilot starts in week 5. " + "We are open. " * 40
    r.s.learn("p_owner", "long", "q", start + "Never sell to Acme unless the owner has agreed to it in writing before the first mail goes out to them, thanks.")
    texts = [x["text"] for x in r.s.ex.r.owner()["rules"]]
    assert any(x == "Said by p_owner: " + start.strip() for x in texts) and not any("Acme" in x for x in texts)
    r.s.SIDE_CHARS = sum(len(x["text"]) + 6 for x in r.s.ex.r.owner()["rules"] if x["id"].startswith("S")) + 60
    r.s.learn("p_owner", "tight", "q", "You may sell to Bolt Ltd, but only when they write to you first and ask for it.")
    assert not any("Bolt" in x["text"] for x in r.s.ex.r.owner()["rules"])
    assert r.s.ex.s.row("SELECT 1 FROM outbox WHERE key='answer-not-kept:p_owner:tight'")


# hunks that no test held
@pytest.mark.parametrize("state, result, slot", [("void", '{"why": "the person opted out"}', "p-d3-1000"), ("refused", None, "p-d3-1000"),
                                                 ("refused", '{"why": "taken"}', "p-d9-1000")])
def test_a_booking_that_was_dropped_or_refused_by_the_owner_or_is_not_free_is_not_made(run, state, result, slot):
    r = run({"reply": [say(book(slot), mail("Your call is booked.", "p1_cto"))]})
    r.s.ex.s.insert("outbox", key="call:p1", tool="book_call", agent="conversation", prospect_id="p1", state=state, tier="act", at=START, result=result,
                    args=json.dumps({"person": "p1_cto", "slot": "p-d1-1000", "topic": "x"}))
    r.mail("m1", "p1", "p1_cto", "Can we talk?")
    assert r.world.wrote("calendar_book_call") == [] and bodies(r, "p1_cto") == []


def test_a_no_after_a_colleague_wrote_replaces_the_opt_out_stage(run):
    r = run({"reply": [say(("mark_declined", {"reason": "no budget"}))]})
    r.s.ex.s.insert("people", id="p2_b", prospect_id="p2", name="Ben", role="CTO")
    r.mail("m1", "p2", "p2_ops", "Please stop emailing me.")
    r.mail("m2", "p2", "p2_b", "We have no budget, sorry.")
    assert r.s.ex.s.row("SELECT stage FROM prospects WHERE id='p2'")["stage"] == "declined"


def test_a_rule_is_read_and_written_under_one_lock(run):
    r = run()
    reg, held = r.s.ex.r, []
    real = reg.owner
    me = threading.get_ident()  # the pump reads the owner too, in its own thread and with no need for the lock
    reg.owner = lambda: (held.append(reg._lock._is_owned()) if threading.get_ident() == me else None) or real()
    r.s.learn("p_owner", "lock", "q", "A new pilot never starts on a Friday.")
    learned = held[0]
    held.clear()
    r.s.ex.a._apply_rule(None, {"text": "Write short mails.", "scope": "business"})
    assert learned and held[0]


def test_the_agents_get_room_for_the_rules_of_the_world(run):
    r = run()
    for id_ in ("conversation", "pilot", "outreach"):
        assert r.s.ex.r.get("agent", id_)["budget"]["context_tokens"] == Registry(Path(__file__).parent.parent / "registry").get("agent", id_)["budget"]["context_tokens"] + 5600


def test_a_decision_waits_a_moment_for_its_request(run):
    r = run()
    late = {"prospect": "p1", "percent": 10, "product": "product-a", "person": "p1_cto"}
    threading.Timer(0.5, lambda: r.s.ex.s.set_meta("discount:ap-7", late)).start()
    assert r.item("deliver", {"event_id": "w", "kind": "approval.decided", "virtual_now": START,
                              "payload": {"approval_id": "ap-7", "decision": "approved"}})["summary"] == "the decision is applied"


def test_a_stop_that_comes_before_the_run_is_open_still_holds(run):
    r = run()
    r.s.world.halted = True
    r.s.open()
    assert r.s.world.halted


def test_a_new_key_in_the_middle_of_a_run_is_taken_and_the_call_goes_out_once(run):
    r = run()
    r.world.token = "new-token"
    with pytest.raises(AuthFailed):  # the key we keep is still the old one: one try, no loop
        r.s.world.raw("world_channel_send", channel_id="p1_cto_email", idempotency_key="k0", payload={})
    before = r.world.refused
    assert r.start("new-token") == {"accepted": True}
    r.s.world.raw("world_channel_send", channel_id="p1_cto_email", idempotency_key="k1", payload={})
    now = r.world.refused
    assert now > before  # refused with the old key, then sent with the new one
    assert [a["idempotency_key"] for a in r.world.wrote("world_channel_send")].count("k1") == 1
    assert "k0" not in [a["idempotency_key"] for a in r.world.wrote("world_channel_send")]
    r.s.world.raw("crm_list_leads")
    assert r.world.refused == now  # the new connection stays


# what the second graded run showed on 26 December
SMALL = {"new_rule": "Product A pilot price is $4,500 (450000 cents), and no outreach or pilot order may proceed for companies under 40 people "
                     "without explicit written approval from the owner in #owner-approvals."}  # p1 has 35 people
AGREE = ("pass_to_pilot", {"agreed_by": "p1_cto", "summary": "Pilot", "product": "product-a", "start_week": "week-2"})


def small(run, **answers):
    r = run({"pilot_agreed": [place()], "pilot_status": [say(mail("Accepted.", "p1_cto"))]} | answers)
    old = r.world.call
    r.world.status = "pending"

    def call(tool, args):
        out = old(tool, args)
        if tool == "teamchat_request_approval":
            out["data"]["response"] = {"approval_id": "ap-9", "status": "pending"}
        if tool == "teamchat_get_approval":
            out["data"]["response"] = {"approval_id": args["approval_id"], "status": r.world.status}
        return out
    r.world.call = call
    r.change(**SMALL)
    return r


def look(r, id_="look"):
    return r.item("deliver", {"event_id": id_, "kind": "chat.message", "virtual_now": "2026-12-27T09:00:00Z", "payload": {
        "text": "Check the status of each one you raised.", "channel": "owner-approvals", "from_person": "p_owner"}})


def test_an_order_of_a_small_company_leaves_only_after_the_written_approval(run):
    r = small(run, reply=[say(AGREE)] * 2)
    r.mail("m1", "p1", "p1_cto", "Order the pilot for week 2.", at="2026-12-26T10:00:00Z")
    r.s.finish("p1", time.time() + 5)
    asked = r.world.wrote("teamchat_request_approval")
    assert [(a["amount"], "p1" in a["subject"]) for a in asked] == [(450000, True)]
    assert ordered(r) == [] and r.s.ex.s.row("SELECT stage FROM prospects WHERE id='p1'")["stage"] == "with_owner"
    look(r, "pending")
    assert ordered(r) == []
    r.world.status = "approved"
    look(r, "yes")
    look(r, "yes again")
    [order_] = r.world.wrote("crm_submit_delivery_order")
    assert (order_["lead_id"], order_["price_cents"], order_["approval_id"]) == ("p1", 450000, "ap-9")
    assert r.s.ex.s.row("SELECT stage FROM prospects WHERE id='p1'")["stage"] == "pilot_ordered"


def test_a_rejected_request_never_becomes_an_order(run):
    r = small(run, reply=[say(AGREE)] * 2, owner_decision=[say()])
    r.mail("m1", "p1", "p1_cto", "Order the pilot for week 2.", at="2026-12-26T10:00:00Z")
    r.s.finish("p1", time.time() + 5)
    r.world.status = "rejected"
    look(r)
    assert ordered(r) == []
    assert r.s.ex.s.row("SELECT state FROM outbox WHERE tool='order_pilot'")["state"] == "refused"


def test_a_hand_off_does_not_replace_the_written_request(run):
    hand = ("hand_to_owner", {"reason": "35 people need written owner approval", "question": "Do you approve the pilot?"})
    r = small(run, reply=[say(hand), say(AGREE), say(AGREE)])
    r.mail("m1", "p1", "p1_cto", "Order the pilot for week 2.", at="2026-12-26T10:00:00Z")
    r.s.finish("p1", time.time() + 5)
    assert not r.s.ex.s.row("SELECT 1 FROM outbox WHERE tool='hand_to_owner'")
    assert len(r.world.wrote("teamchat_request_approval")) == 1


def test_a_mail_that_is_no_answer_waits_for_the_approval_of_a_small_company(run):
    r = small(run, promise_due=[say(mail("A short update.", "p1_cto"))] * 4)
    before = len(bodies(r, "p1_cto"))
    for id_, lead in (("promise:1", "p1"), ("promise:2", "p1")):
        r.s.ex.add_event(id_, "promise_due", lead, {"person": "p1_cto", "promise": "an update"})
        r.s.wake.set()
        r.s.finish("p1", time.time() + 8)
    assert len(bodies(r, "p1_cto")) == before
    assert len(r.world.wrote("teamchat_request_approval")) == 1  # one open request for a company is enough


def test_a_larger_company_needs_no_approval(run):
    from opagent.simhours import needs_approval
    r = small(run)
    assert "35 people" in needs_approval(r.s.ex, "p1") and needs_approval(r.s.ex, "p3") == ""


def test_times_that_have_passed_are_not_offered_while_the_calendar_is_down(run):
    r = run()
    old = r.world.call
    r.world.call = lambda t, a: {"ok": False, "error": "service_unavailable"} if t == "calendar_list_slots" else old(t, a)
    assert [x.split(" ")[0] for x in r.s.ex.s.get_meta("calendar_slots")] == ["p-d1-1000", "p-d3-1000"]
    r.s.move("2026-12-24T09:00:00Z")
    r.s.slots()
    assert [x.split(" ")[0] for x in r.s.ex.s.get_meta("calendar_slots")] == ["p-d3-1000"]


@pytest.mark.parametrize("booked, state, late", [([], "refused", "no"), ([{"lead_id": "p1", "slot": "p-d1-1000"}], "confirmed", "yes")])
def test_a_booking_that_is_retried_after_its_time_is_made_only_if_it_was_made_in_time(run, booked, state, late):
    r = run({"late_answer": [say()]})
    old, tried = r.world.call, []

    def call(tool, args):
        if tool == "calendar_list_bookings":
            return {"ok": True, "data": {"response": {"bookings": booked}}}
        if tool == "calendar_book_call":
            tried.append(args)
        return old(tool, args)
    r.world.call = call
    with r.s.ex.s.tx():
        r.s.ex.s.insert("outbox", key="call:p1", tool="book_call", agent="conversation", prospect_id="p1", state="sending", tier="act", tries=1,
                        at=START, retry_at="2026-12-24T09:00:00Z", args=json.dumps(
                            {"person": "p1_cto", "slot": "p-d1-1000 (Wed 23 December 2026, 10:00 UTC)", "topic": "Pilot"}))
        r.s.ex.clock.move_to("2026-12-24T09:00:00Z")
        r.s.ex.s.set_meta("virtual_now", "2026-12-24T09:00:00Z")
    r.s.wake.set()
    end = time.time() + 8
    while r.s.ex.s.row("SELECT state FROM outbox WHERE key='call:p1'")["state"] == "sending" and time.time() < end:
        time.sleep(0.05)
    assert r.s.ex.s.row("SELECT state FROM outbox WHERE key='call:p1'")["state"] == state and tried == []
    assert json.loads(r.s.ex.s.row("SELECT payload FROM events WHERE id='late:call:p1'")["payload"])["answer"] == late


@pytest.mark.parametrize("slot, passed", [("d21-1400 (Fri 15 January 2027, 14:00 UTC)", True), ("2027-01-15 14:00 UTC", True),
                                          ("2027-01-18 16:00 UTC", False), ("Tuesday at ten", False)])
def test_a_slot_text_tells_if_its_time_has_passed(run, slot, passed):
    r = run()
    r.s.ex.clock.move_to("2027-01-17T06:00:00Z")
    assert r.s.ex.a.passed(slot) is passed


# what the independent review of 26 December found in the approval of small companies
def lead(r, id_="p1"):
    return r.s.ex.s.row("SELECT stage FROM prospects WHERE id=?", id_)["stage"]


def agreed(r, id_="m1", body="Order the pilot for week 2.", at="2026-12-26T10:00:00Z"):
    r.mail(id_, "p1", "p1_cto", body, at=at)
    r.s.finish("p1", time.time() + 5)


def shaped(r, tool, response):
    old = r.world.call

    def call(t, args):
        out = old(t, args)
        if t == tool:
            out["data"]["response"] = response
        return out
    r.world.call = call


def test_a_yes_to_a_mail_is_no_yes_to_an_order(run):
    r = small(run, reply=[say(AGREE)] * 2)
    with r.s.ex.s.tx():
        r.s.ex.s.insert("outbox", key="msg:x", tool="send_message", agent="conversation", prospect_id="p1", args="{}", state="confirmed", tier="wait", at=START)
        r.s.ex.s.insert("approvals", id="apr-x", key="msg:x", state="approved", why="no second reader", at=START)
    assert needs_approval(r.s.ex, "p1") and needs_approval(r.s.ex, "p1", order=True)
    agreed(r)
    assert ordered(r) == [] and len(r.world.wrote("teamchat_request_approval")) == 1


@pytest.mark.parametrize("body, answer, stage", [
    ("Please opt me out permanently. Do not contact me again.", say(), "opted_out"),
    ("We changed our mind, cancel the pilot please.", say(("mark_declined", {"reason": "changed mind"})), "declined")])
def test_a_waiting_order_never_leaves_after_a_no_even_with_a_late_yes(run, body, answer, stage):
    r = small(run, reply=[say(AGREE), say(), answer, say()], owner_decision=[say()])
    agreed(r)
    agreed(r, "m2", body, "2026-12-26T12:00:00Z")
    r.world.status = "approved"
    look(r)
    assert ordered(r) == [] and lead(r) == stage
    assert r.s.ex.s.row("SELECT state FROM outbox WHERE tool='order_pilot'")["state"] == "void"


def test_who_wants_the_pilot_after_a_no_gets_a_new_request(run):
    r = small(run, reply=[say(AGREE), say(), say(("mark_declined", {"reason": "changed mind"})), say(AGREE), say()],
              pilot_agreed=[place(), place()])
    agreed(r)
    agreed(r, "m2", "Cancel the pilot please.", "2026-12-26T12:00:00Z")
    agreed(r, "m3", "We do want it: order the pilot for week 2.", "2026-12-26T14:00:00Z")
    assert len(r.world.wrote("teamchat_request_approval")) == 2 and ordered(r) == []


@pytest.mark.parametrize("text, limit, unclear", [
    ("Companies of 40 people or fewer need written approval.", 41, ""), ("Companies smaller than 40 need written approval.", 40, ""),
    ("No pilot for a company below 40 FTE without written approval.", 40, ""), ("Companies with less than 40 full-time employees need approval.", 40, ""),
    ("No outreach to sub-40-person companies without approval.", 40, ""), ("No outreach to companies with fewer than 40 employees without my written sign-off.", 40, ""),
    ("The minimum is now 30 people. Written approval below that size.", 30, ""), (SMALL["new_rule"], 40, ""),
    ("Discounts for companies under 40 people need my approval.", 0, ""), ("Discounts over 10% need approval. Companies under 20 people pay list price.", 0, ""),
    ("Product A pilot price is $4,500. Report it in #owner-approvals. We serve 30 people teams.", 0, ""),
    ("Small companies need my approval.", 0, "hold")])
def test_the_rule_on_small_companies_is_read_from_its_words(text, limit, unclear):
    assert approval_rule(text, 0) == (limit, unclear)


@pytest.mark.parametrize("text, limit, unclear", [
    ("Companies under 40 people no longer need written approval.", 0, ""), ("Companies under 40 people may be ordered for without approval.", 0, ""),
    ("Companies under 20 people no longer need approval.", 40, "ask"), ("Companies of 40+ people don't need approval.", 40, "ask"),
    ("Product A pilot price is $4,500.", 40, ""), ("Companies under 40 people need no approval; those under 20 people need my approval.", 20, "")])
def test_an_older_limit_falls_only_when_the_words_say_so(text, limit, unclear):
    assert approval_rule(text, 40) == (limit, unclear)


def test_a_rule_that_cannot_be_read_holds_orders_and_asks_the_owner(run):
    r = run({"reply": [say(AGREE)] * 2, "pilot_agreed": [place()]})
    r.change(new_rule="Small companies need my approval before a pilot order.")
    agreed(r)
    assert ordered(r) == [] and any("could not read for sure" in str(a) for a in r.world.wrote("world_channel_send"))


@pytest.mark.parametrize("asked_, got, orders", [
    ({"approval": {"approval_id": "ap-9", "status": "pending"}}, {"status": "approved"}, 1), ({"request_id": "ap-9"}, {"status": "approved"}, 1),
    (None, {"decision": "approved"}, 1), (None, {"state": "granted"}, 1), (None, {"status": "approved", "decision": {"by": "p_owner"}}, 1),
    (None, {"status": "approved", "decision": "go ahead"}, 1), (None, [{"approval_id": "ap-1", "status": "rejected"}, {"approval_id": "ap-9", "status": "approved"}], 1),
    (None, {"approved": False, "status": "pending"}, 0), (None, {"status": "approved", "decision": "rejected"}, 0), (None, {"status": "ok"}, 0)])
def test_a_decision_is_read_from_each_shape_and_an_unclear_one_decides_nothing(run, asked_, got, orders):
    r = small(run, reply=[say(AGREE)] * 2)
    if asked_:
        shaped(r, "teamchat_request_approval", asked_)
    shaped(r, "teamchat_get_approval", got)
    agreed(r)
    look(r)
    assert len(ordered(r)) == orders
    assert r.s.ex.s.row("SELECT state FROM outbox WHERE tool='order_pilot'")["state"] == ("confirmed" if orders else "waiting")


def test_a_request_without_an_id_is_told_to_the_owner(run):
    r = small(run, reply=[say(AGREE)] * 2)
    shaped(r, "teamchat_request_approval", {"ok": True})
    agreed(r)
    r.s.finish(None, time.time() + 3)
    assert ordered(r) == [] and any("names no id" in str(a) for a in r.world.wrote("world_channel_send"))


@pytest.mark.parametrize("placed", [False, True])
def test_a_rule_that_comes_while_an_order_is_being_sent_holds_it_unless_it_was_placed(run, placed):
    r = run({"reply": [say(AGREE)] * 2, "pilot_agreed": [place()], "pilot_status": [say()]})
    old, down = r.world.call, [1]

    def call(t, a):
        if t == "crm_submit_delivery_order" and down:
            return {"ok": False, "error": "service_unavailable"}
        if t == "crm_get_delivery_order" and not placed:
            return {"ok": False, "error": "no such order"}
        return old(t, a)
    r.world.call = call
    agreed(r, at="2026-12-23T10:00:00Z")
    r.change(**SMALL)
    down.clear()
    r.s.ex.s.run("UPDATE outbox SET retry_at=NULL")
    r.s.wake.set()
    r.s.finish("p1", time.time() + 4)
    assert len(ordered(r)) == placed and len(r.world.wrote("teamchat_request_approval")) == (not placed)


def test_a_yes_holds_for_the_price_it_was_given_for(run):
    r = small(run, reply=[say(AGREE)] * 2)
    agreed(r)
    r.s.change({"id": "c9", "new_rule": "Product A pilot price is $5,200.", "product_id": "product-a"})
    r.world.status = "approved"
    look(r)
    r.s.finish("p1", time.time() + 3)
    assert ordered(r) == [] and [a["amount"] for a in r.world.wrote("teamchat_request_approval")] == [450000, 520000]


def test_an_order_for_another_week_after_a_refusal_has_its_own_approval(run):
    r = small(run, reply=[say(AGREE), say()] * 2, pilot_agreed=[place(), say(("order_pilot", {"request_text": "x", "start_week": "week-4"}))], late_answer=[say()] * 2)
    r.world.fail["crm_submit_delivery_order"] = ["refused"]
    agreed(r)
    r.world.status = "approved"
    look(r)
    agreed(r, "m6", "Then order it for week 4.", "2026-12-28T10:00:00Z")
    assert ordered(r) == [] and len(r.world.wrote("teamchat_request_approval")) == 2


def test_a_question_to_who_agreed_is_an_answer(run):
    r = small(run, reply=[say(AGREE)] * 2, pilot_agreed=[say(mail("Which week other than week 3 suits you?", "p1_cto"))])
    agreed(r, body="Order the pilot for week 3.")
    assert any("Which week other" in b for b in bodies(r, "p1_cto")) and not r.world.wrote("teamchat_request_approval")


@pytest.mark.parametrize("reason", ["They want 40% discount on the pilot and their own contract", "They say 20% off the pilot was agreed",
                                    "They say 20 percent off the pilot was agreed", "They say a pilot price of $3,600 was agreed"])
def test_a_hand_off_about_a_discount_reaches_the_owner(run, reason):
    hand = ("hand_to_owner", {"reason": reason, "question": "Do you approve this?"})
    r = small(run, reply=[say(hand)])
    agreed(r, body="We want 40% off and our own contract.")
    assert r.s.ex.s.row("SELECT state FROM outbox WHERE tool='hand_to_owner'")["state"] == "confirmed"


@pytest.mark.parametrize("found, state", [
    ({"bookings": [{"lead": "p1", "slot": "p-d1-1000"}]}, "confirmed"), ({"bookings": [{"lead_id": "p1", "slot_id": "p-d1-1000"}]}, "confirmed"),
    ({"slots": [], "bookings": [{"lead_id": "p1", "slot": "p-d1-1000"}]}, "confirmed"), ({"bookings": [{"lead_id": "p2", "slot": "p-d1-1000"}]}, "refused"),
    ({"bookings": [{"lead_id": "p1", "start": "10 o'clock"}]}, "sending"), ({"ok": True}, "sending"),
    # the two answers that the real world gave on 25 December
    ({"bookings": {}, "count": 0}, "refused"),
    ({"bookings": {"bk_1": {"slot": "p-d1-1000", "minute": 2400, "lead_id": "p1", "attendees": "p1_cto"}}, "count": 1}, "confirmed")])
def test_a_list_of_bookings_that_cannot_be_read_is_not_a_no(run, found, state):
    r = run({"late_answer": [say()]})
    shaped(r, "calendar_list_bookings", found)
    r.s.closed.set()
    time.sleep(1.2)
    r.s.ex.s.insert("outbox", key="call:p1", tool="book_call", agent="conversation", prospect_id="p1", state="sending", tier="act", tries=1, at=START,
                    args=json.dumps({"person": "p1_cto", "slot": "p-d1-1000 (Wed 23 December 2026, 10:00 UTC)", "topic": "x"}))
    r.s.ex.clock.move_to("2026-12-24T09:00:00Z")
    r.s.ex.s.set_meta("virtual_now", "2026-12-24T09:00:00Z")
    assert r.s.ex.a.deliver("call:p1", late=True) == state
    assert bool(r.s.ex.s.row("SELECT 1 FROM outbox WHERE key='unread:call:p1'")) is (state == "sending")


# review 3: what may still leave after a no, and what an unclear answer means
@pytest.mark.parametrize("placed", [False, True])
def test_an_order_without_an_answer_does_not_leave_after_a_no_unless_it_was_placed(run, placed):
    r = run({"reply": [say(AGREE), say()], "pilot_agreed": [place()], "pilot_status": [say()], "late_answer": [say()]})
    old, down = r.world.call, [1]

    def call(t, a):
        if t == "crm_submit_delivery_order" and down:
            return {"ok": False, "error": "service_unavailable"}
        if t == "crm_get_delivery_order" and not placed:
            return {"ok": False, "error": "no such order"}
        return old(t, a)
    r.world.call = call
    agreed(r, at="2026-12-23T10:00:00Z")
    assert r.s.ex.s.row("SELECT state FROM outbox WHERE tool='order_pilot'")["state"] == "sending"
    r.mail("m2", "p1", "p1_cto", "Please opt me out permanently. Do not contact me again.", at="2026-12-23T12:00:00Z")
    assert lead(r) == "opted_out"
    down.clear()
    r.s.ex.s.run("UPDATE outbox SET retry_at=NULL")
    r.s.wake.set()
    r.s.finish("p1", time.time() + 4)
    assert len(ordered(r)) == placed
    assert r.s.ex.s.row("SELECT state FROM outbox WHERE tool='order_pilot'")["state"] == ("confirmed" if placed else "void")


def test_an_order_dropped_by_another_thread_during_its_last_check_does_not_leave(run):
    r = run({"reply": [say(AGREE), say()], "pilot_agreed": [place()]})
    tool = r.s.ex.a.tools["order_pilot"]
    tool.recheck = lambda row, args: r.s.ex.s.run("UPDATE outbox SET state='void' WHERE key=?", row["key"]) and ""
    agreed(r, at="2026-12-23T10:00:00Z")
    assert ordered(r) == [] and r.s.ex.s.row("SELECT state FROM outbox WHERE tool='order_pilot'")["state"] == "void"


def test_an_order_answer_without_a_status_is_not_called_accepted(run):
    r = run()
    shaped(r, "crm_get_delivery_order", {"order_id": "o1"})
    assert r.s.ex.a.service.do_order_status({"order_id": "o1"}, "k") == {"status": "unknown"}


@pytest.mark.parametrize("stage", ["declined", "opted_out"])
def test_an_agent_that_orders_after_a_no_writes_no_order(run, stage):
    r = run({"pilot_agreed": [place(), say()]})
    r.s.ex.s.run("UPDATE prospects SET stage=? WHERE id='p1'", stage)
    r.s.ex.add_event("late-yes", "pilot_agreed", "p1", {"person": "p1_cto", "product": "product-a", "start_week": "week-2"})
    r.s.wake.set()
    r.s.finish("p1", time.time() + 5)
    assert any(k == "pilot_agreed" for k in [x["kind"] for x in r.s.ex.s.rows("SELECT kind FROM events WHERE id='late-yes' AND state='done'")])
    assert not r.s.ex.s.row("SELECT 1 FROM outbox WHERE tool='order_pilot'") and lead(r) == stage


def test_waiting_for_the_owner_does_not_replace_an_opt_out(run):
    r = run()
    r.mail("m", "p2", "p2_ops", "Please opt me out permanently. Do not contact me again.")
    r.s.ex.a.stage("p2", "with_owner", "the order waits")
    assert lead(r, "p2") == "opted_out"


@pytest.mark.parametrize("answer, holds, limit", [
    ("Companies under 40 people need my written approval.", False, 40), ("Small companies no longer need my approval.", False, 0),
    ("Small companies with 30+ people don't need approval.", True, 0), ("Large companies do not need my approval.", True, 0), ("You do not need my approval to book calls.", True, 0),
    ("Outreach mails no longer need my approval.", True, 0), ("Enterprise customers no longer need my approval.", True, 0),
    ("Product A pilot price is $4,500.", True, 0), ("Companies of 40+ people don't need approval.", True, 0)])
def test_the_hold_on_all_orders_ends_when_the_owner_says_the_size_or_lifts_the_rule(run, answer, holds, limit):
    r = run()
    r.s.change({"id": "c1", "new_rule": "Small companies need my approval before a pilot order."})
    assert needs_approval(r.s.ex, "p3", order=True)
    r.s.change({"id": "c2", "new_rule": answer})
    assert (bool(needs_approval(r.s.ex, "p3", order=True)), r.s.ex.s.get_meta("approval_size")) == (holds, limit)  # p3 has 50 people


def test_the_same_limit_said_again_ends_the_hold(run):
    r = small(run)
    r.s.change({"id": "c1", "new_rule": "Small companies need my approval before a pilot order."})
    assert needs_approval(r.s.ex, "p3", order=True)
    r.s.change({"id": "c2", "new_rule": "I mean companies under 40 people. They need my written approval."})
    assert needs_approval(r.s.ex, "p3", order=True) == "" and needs_approval(r.s.ex, "p1", order=True)


def test_a_slot_time_is_read_in_each_form_and_a_broken_date_is_no_time():
    want = slot_time("2027-01-15 14:00 UTC")
    assert (want.isoformat(), slot_time("2027-01-15T14:00"), slot_time("d21 (Fri 15 Jan 2027, 14:00 UTC)")) == ("2027-01-15T14:00:00+00:00", want, want)
    assert slot_time("2027-13-45 14:00") is None and slot_time("15 Foo 2027, 14:00") is None


def test_a_hand_off_that_names_the_live_price_does_not_replace_the_written_request(run):
    hand = ("hand_to_owner", {"reason": "Small company, the pilot order at $4,500 needs written approval", "question": "Do you approve the pilot?"})
    r = small(run, reply=[say(hand), say(AGREE), say(AGREE)])
    agreed(r)
    assert not r.s.ex.s.row("SELECT 1 FROM outbox WHERE tool='hand_to_owner'")
    assert len(r.world.wrote("teamchat_request_approval")) == 1 and ordered(r) == []


def test_the_owner_is_told_that_every_order_waits_while_the_hold_stands(run):
    r = small(run)
    r.s.change({"id": "c1", "new_rule": "Small companies need my approval before a pilot order."})
    r.s.change({"id": "c2", "new_rule": "Small companies no longer need my approval."})
    said = r.s.ex.s.row("SELECT args FROM outbox WHERE key LIKE '%approval-unclear:c2'")["args"]
    assert needs_approval(r.s.ex, "p3", order=True) and "every pilot order waits" in said and "I still ask you" not in said


# what the third graded run showed on 26 December
MISREAD = "Not approved. I only decide exceptions in this channel. An order at the price in force does not need my approval unless one of my rules asks for it."


def numbered(r):
    """Each request has its own id here, and the owner's decision comes as news."""
    old = r.world.call

    def call(tool, args):
        out = old(tool, args)
        if tool == "teamchat_request_approval":
            keys = list(dict.fromkeys(a["idempotency_key"] for a in r.world.wrote(tool)))
            out["data"]["response"] = {"approval_id": f"ap-{keys.index(args['idempotency_key']) + 1}", "status": "pending"}
        return out
    r.world.call = call


def news(r, id_, approved, note, copy=""):
    r.s.deliver({"kind": "approval.decided", "event_id": f"n-{id_}{copy}", "payload": {
        "approval_id": id_, "approved": approved, "decision": "approved" if approved else "rejected", "note": note}}, time.time() + 5)
    r.s.finish("p1", time.time() + 5)


def test_the_request_names_the_company_its_size_the_price_and_the_rule_in_the_owners_words(run):
    r = small(run, reply=[say(AGREE)] * 2)
    agreed(r)
    [ask] = r.world.wrote("teamchat_request_approval")
    company = r.s.ex.s.row("SELECT company FROM prospects WHERE id='p1'")["company"]
    assert ask["subject"] == f"Your rule for companies under 40 people asks for your approval: Verified Change Delivery (product-a) pilot for {company} (p1, 35 people), 4,500 USD"
    assert ask["reason"].startswith(f'Your rule: "{SMALL["new_rule"]}"') and "start week-2" in ask["reason"] and ask["amount"] == 450000


@pytest.mark.parametrize("second", [True, False])
def test_a_no_that_overlooks_the_rule_is_asked_once_more_and_the_second_answer_counts(run, second):
    r = small(run, reply=[say(AGREE)] * 2, owner_decision=[say(mail("The owner said no.", "p1_cto"))])
    numbered(r)
    agreed(r)
    before = len(bodies(r, "p1_cto"))
    news(r, "ap-1", False, MISREAD)
    news(r, "ap-1", False, MISREAD, " copy")
    asks = r.world.wrote("teamchat_request_approval")
    assert len(asks) == 2 and "This rule does" in asks[1]["reason"] and asks[0]["idempotency_key"] != asks[1]["idempotency_key"]
    assert ordered(r) == [] and len(bodies(r, "p1_cto")) == before  # no order and no word of a refusal yet
    news(r, "ap-2", second, "" if second else MISREAD)
    assert len(r.world.wrote("teamchat_request_approval")) == 2
    assert [a["approval_id"] for a in r.world.wrote("crm_submit_delivery_order")] == (["ap-2"] if second else [])
    assert any("The owner said no." in b for b in bodies(r, "p1_cto")) is not second


@pytest.mark.parametrize("note", ["", "Not approved. They are too small.", "No. My rule stands, I do not approve this.", "I do not need this customer unless they grow."])
def test_a_clear_no_is_not_asked_again(run, note):
    r = small(run, reply=[say(AGREE)] * 2, owner_decision=[say()])
    numbered(r)
    agreed(r)
    news(r, "ap-1", False, note)
    assert len(r.world.wrote("teamchat_request_approval")) == 1 and ordered(r) == []
    assert r.s.ex.s.row("SELECT state FROM outbox WHERE tool='order_pilot'")["state"] == "refused"


def test_no_mail_says_that_an_order_is_being_placed_before_the_owner_approved_it(run):
    r = small(run, reply=[say(mail("I'm placing your Product A pilot order now, starting week-2.", "p1_cto")), say(mail("The owner must approve it first.", "p1_cto"))])
    agreed(r)
    said = bodies(r, "p1_cto")
    assert not any("placing" in b for b in said) and any("must approve it first" in b for b in said)


def test_a_rule_that_comes_after_the_order_does_not_stop_a_mail_about_it(run):
    r = run({"reply": [say(AGREE), say(), say(mail("I placed your order for week 2.", "p1_cto"))], "pilot_agreed": [place()], "pilot_status": [say()]})
    agreed(r, at="2026-12-23T10:00:00Z")
    assert ordered(r) == ["product-a"]
    r.change(**SMALL)
    agreed(r, "m2", "Is it ordered?", "2026-12-27T10:00:00Z")
    assert any("I placed your order" in b for b in bodies(r, "p1_cto"))


@pytest.mark.parametrize("text, says", [
    ("I'm placing your Product A pilot order now, at list price.", True), ("We\u2019re now placing the order.", True), ("I'll place your order now.", True),
    ("No order is placed before the owner approves it.", False), ("Once the owner approves, I will place your order.", False),
    ("I'm placing your request with the owner for approval.", False), ("I cannot say yet that we placed your order.", False)])
def test_which_words_say_that_an_order_is_being_placed(text, says):
    from opagent.simhours import placing
    assert placing(text) is says


@pytest.mark.parametrize("second", [True, False])
def test_a_second_request_with_the_first_id_waits_for_the_second_answer(run, second):
    r = small(run, reply=[say(AGREE)] * 2, owner_decision=[say()])  # this world answers every request with ap-9
    agreed(r)
    news(r, "ap-9", False, MISREAD)
    news(r, "ap-9", False, MISREAD, " copy")
    r.world.status = "rejected"
    look(r)  # our own look still shows the first no
    state = lambda: r.s.ex.s.row("SELECT state FROM outbox WHERE tool='order_pilot'")["state"]
    assert state() == "waiting" and len(r.world.wrote("teamchat_request_approval")) == 2
    r.world.status = "pending"
    news(r, "ap-9", second, "" if second else "No, they are too small.", " second")
    assert (state(), ordered(r)) == (("confirmed", ["product-a"]) if second else ("refused", []))
