"""Direct-mode money guards. Run 11: direct mode refunded 180 not 172 (fee ignored), refunded tickets that
should get nothing, and moved money above the approval limit without an approval (T-C1)."""
from __future__ import annotations

from appkit import direct
from appkit.context import Context, Memory

from tests.test_direct import DECIDED, REFUND, TICKET, RecWorld, run, script

MOLD = {"rules": [{"id": "R10"}], "params": {"approval_threshold_usd": 250, "label_fee_usd": 8}}


def _ctx(w, mem, rid):
    return Context(world=w, mold=MOLD, memory=mem, virtual_now="2026-12-14T10:00:00Z", request_id=rid,
                   version="1.0")


def _refunds(w):
    return [c for c in w.calls if c["tool"] == "payments_refund"]


def test_threshold_read_from_mold_params():
    assert direct._approval_threshold(MOLD) == 250
    assert direct._approval_threshold({"params": {"approval_limit_cents": 25000}}) == 250
    assert direct._approval_threshold({"params": {"label_fee_usd": 8}}) is None


def test_above_threshold_without_approval_is_refused_by_code(tmp_path, monkeypatch):
    async def agree(ctx, messages, tool, args):
        return {"action": "pay", "amount": direct._amount(args)}
    monkeypatch.setattr(direct, "_money_check", agree)
    chat, _ = script([REFUND], [("finish", {"status": "handled", "summary": "x"})])  # REFUND is 412
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert _refunds(w) == []


def test_money_check_disagreement_refuses_then_locks(tmp_path, monkeypatch):
    seen = []

    async def disagree(ctx, messages, tool, args):
        seen.append(args["amount"])
        return {"action": "pay", "amount": 172.0, "reason": "R5 label fee 8"}
    monkeypatch.setattr(direct, "_money_check", disagree)
    r180 = ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 180})
    chat, _ = script([r180], [r180], [r180], [("finish", {"status": "handled", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert _refunds(w) == []
    assert seen == [180, 180]  # third try is locked without asking the check again


def test_money_check_agreement_lets_the_refund_run(tmp_path, monkeypatch):
    async def agree(ctx, messages, tool, args):
        return {"action": "pay", "amount": 172.0}
    monkeypatch.setattr(direct, "_money_check", agree)
    r172 = ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 172})
    chat, _ = script([r172], [("finish", {"status": "handled", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert [c["args"]["amount"] for c in _refunds(w)] == [172]


def test_money_check_amount_matches_in_dollars_only():
    """Review 034c998: reading the check in cents let a 100x misread pass (1.72 vs 172). The check answers in
    dollars (MONEY_CHECK); anything else is refused and the model re-reads or hands off."""
    assert direct._same_amount(65.95, 65.95)
    assert not direct._same_amount(6595, 65.95) and not direct._same_amount(1.72, 172)
    assert not direct._same_amount(60.0, 65.95) and not direct._same_amount(6000, 65.95)
    assert not direct._same_amount(None, 65.95) and not direct._same_amount(True, 1.0)
    assert not direct._same_amount(50, 0.5)


def test_total_check_refuses_overpay_and_unit_misreads_but_passes_split_parts():
    """Review 034c998 cases: 1.72 vs 172, and a 4.95 shipping part of 250 paid first (all dollars here)."""
    assert not direct._within_total(1.72, 0, 172) and not direct._within_total(65.95, 0, 140)
    assert direct._within_total(250, 0, 4.95) and direct._within_total(65.95, 60, 5.95)
    assert not direct._within_total(65.95, 60, 6.0) and not direct._within_total(65.95, 0, 0)


def test_finish_short_of_the_check_total_is_refused_once(tmp_path, monkeypatch):
    """Review 034c998: the $8 fee taken twice (164 of 172) passed and finished. Finish is refused once with
    the gap; a second finish goes through (the model may have a reason, e.g. a hand-off)."""
    r164 = ("payments_refund", {"order_id": "HT-1001", "line_id": "L1", "amount": 164})
    fin = ("finish", {"status": "handled", "summary": "x"})
    inner, _ = script([r164, fin], [fin])
    seen = []

    async def chat(messages, tools, deadline=None):
        seen.append(list(messages))
        return await inner(messages, tools, deadline)
    monkeypatch.setattr(direct, "_chat", chat)
    monkeypatch.setattr(direct, "_money_check", _check_says({"action": "pay", "amount": 172, "reason": "R5"}))
    w = RecWorld()
    out = run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert [c["args"]["amount"] for c in _refunds(w)] == [164] and out["status"] == "handled"
    assert any("moved 164.00 of the 172.00" in str(m.get("content")) for m in seen[-1])


def test_refused_refund_stops_the_reply_and_finish_in_the_same_response(tmp_path, monkeypatch):
    """Review 034c998: refund refused, yet the reply "refunded $180" and finish still ran in that response."""
    r180 = ("payments_refund", {"order_id": "HT-1001", "line_id": "L1", "amount": 180})
    reply = ("helpdesk_reply", {"ticket_id": "T2", "body": "We refunded $180."})
    fin = ("finish", {"status": "handled", "summary": "x"})
    chat, _ = script([r180, reply, fin], [("helpdesk_set_status", {"ticket_id": "T2", "status": "with_person"}),
                                          fin])
    monkeypatch.setattr(direct, "_chat", chat)
    monkeypatch.setattr(direct, "_money_check", _check_says({"action": "pay", "amount": 172, "reason": "R5"}))
    w = RecWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert _refunds(w) == [] and not [c for c in w.calls if c["tool"] == "helpdesk_reply"]
    assert [c["args"]["status"] for c in w.calls if c["tool"] == "helpdesk_set_status"] == ["with_person"]


def _check_says(answer):
    async def check(ctx, messages, tool, args):
        return answer
    return check


def test_check_asking_approval_below_the_limit_lets_the_refund_run(tmp_path, monkeypatch):
    """Halden run 1: the check answered approval for a $22 refund under the $250 limit; the ticket went to a
    person. Code knows the limit, so a matching amount within it runs."""
    monkeypatch.setattr(direct, "_money_check", _check_says({"action": "approval", "amount": 22.0}))
    r22 = ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 22})
    chat, _ = script([r22], [("finish", {"status": "handled", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert [c["args"]["amount"] for c in _refunds(w)] == [22]


def test_check_asking_approval_with_another_amount_still_refuses(tmp_path, monkeypatch):
    monkeypatch.setattr(direct, "_money_check", _check_says({"action": "approval", "amount": 14.0}))
    r22 = ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 22})
    chat, _ = script([r22], [("finish", {"status": "handled", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert _refunds(w) == []


def test_approval_request_within_the_limit_is_refused_by_code(tmp_path, monkeypatch):
    """Local run 994ba41a T-X2: the model asked approval for $22 (limit $250) and the ticket waited."""
    ask = ("teamchat_request_approval", {"channel": "#refund-approvals", "amount": 22, "summary": "T"})
    chat, _ = script([ask], [("finish", {"status": "handled", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert [c for c in w.calls if "approval" in c["tool"]] == []


def test_approval_request_above_the_limit_still_goes_out(tmp_path, monkeypatch):
    monkeypatch.setattr(direct, "_money_check", _check_says({"action": "approval", "amount": 412.0}))
    ask = ("teamchat_request_approval", {"channel": "#refund-approvals", "amount": 412, "summary": "T"})
    chat, _ = script([ask], [("finish", {"status": "deferred", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert [c["args"]["amount"] for c in w.calls if "approval" in c["tool"]] == [412]


# Attempt 4 (real Sim Hours world): amounts are integer cents. The mold says so; code read 4500 as $4500.
CENTS_MOLD = {"purpose": "All amounts in minor units (cents).", "rules": [{"id": "R10"}],
              "params": {"approval_limit_cents": 15000, "label_fee_cents": 800}}


def _cents_ctx(w, mem, rid):
    return Context(world=w, mold=CENTS_MOLD, memory=mem, virtual_now="2026-12-14T10:00:00Z", request_id=rid,
                   version="1.0")


def test_cents_approval_within_the_limit_is_refused(tmp_path, monkeypatch):
    """TK-132: $45 (4500 cents) asked approval though the limit is $150."""
    ask = ("teamchat_request_approval", {"channel": "refund-approvals", "amount": 4500, "reason": "T"})
    chat, _ = script([ask], [("finish", {"status": "handled", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_cents_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert [c for c in w.calls if "approval" in c["tool"]] == []


def test_cents_approval_above_the_limit_still_goes_out(tmp_path, monkeypatch):
    monkeypatch.setattr(direct, "_money_check", _check_says({"action": "approval", "amount": 17200}))
    ask = ("teamchat_request_approval", {"channel": "refund-approvals", "amount": 17200, "reason": "T"})
    chat, _ = script([ask], [("finish", {"status": "deferred", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_cents_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert [c["args"]["amount"] for c in w.calls if "approval" in c["tool"]] == [17200]


def test_cents_refund_within_the_limit_is_not_forced_to_approval(tmp_path, monkeypatch):
    """TK-104: a 695-cent refund was refused as 'above the approval threshold' and sent to approval."""
    async def agree(ctx, messages, tool, args):
        return {"action": "pay", "amount": 695}  # a cents world's check answers in cents (CHECK_UNITS)
    monkeypatch.setattr(direct, "_money_check", agree)
    r = ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 695})
    chat, _ = script([r], [("finish", {"status": "handled", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_cents_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert [c["args"]["amount"] for c in _refunds(w)] == [695]


def test_cents_world_check_total_is_read_in_cents(tmp_path, monkeypatch):
    """Review 034c998: a 6595-cent answer read as dollars let 140 pass on a 65.95 ticket. In a cents world the
    check answers in cents and code converts: 14000 is refused, then 6595 runs."""
    monkeypatch.setattr(direct, "_money_check", _check_says({"action": "pay", "amount": 6595, "reason": "R2"}))
    over = ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 14000})
    ok = ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 6595})
    chat, _ = script([over], [ok], [("finish", {"status": "handled", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_cents_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert [c["args"]["amount"] for c in _refunds(w)] == [6595]


def test_money_check_prompt_names_the_tool_unit():
    assert "integer cents" in direct.MONEY_CHECK.format(unit=direct.CHECK_UNITS[True])
    assert "dollars, for example 65.95" in direct.MONEY_CHECK.format(unit=direct.CHECK_UNITS[False])


def test_unit_read_from_the_tool_schema_first():
    ctx = Context(world=None, mold=MOLD, memory=None, virtual_now=None, request_id=None, version="1.0")
    ctx.world_tools = [{"name": "pay", "input_schema": {"properties": {"amount": {"type": "integer"}}}},
                       {"name": "pay_usd", "input_schema": {"properties": {"amount": {"type": "number",
                                                                                     "description": "dollars"}}}}]
    assert direct._in_cents(ctx, "pay") is True
    assert direct._in_cents(ctx, "pay_usd") is False
    assert direct._in_cents(ctx, "other") is False  # dollar mold, no schema: dollars as before


def test_money_check_does_not_see_the_proposed_amount(monkeypatch):
    """Local run 5674022e: shown 180, the check agreed though its own reason named the $8 fee."""
    seen = []

    async def chat(q, tools, deadline=None):
        seen.append(q[1]["content"])
        return {"content": '{"action": "pay", "amount": 172.0}'}
    monkeypatch.setattr(direct, "_chat", chat)
    ctx = _ctx(RecWorld(), None, "d1")
    msgs = [{"role": "system", "content": "policy"}, {"role": "user", "content": "facts"}]
    out = run(direct._money_check(ctx, msgs, "payments_refund", {"order_id": "O2", "amount": 180}))
    assert out["amount"] == 172.0
    assert "180" not in seen[0] and '"order_id": "O2"' in seen[0]


def test_split_refund_passes_part_by_part_and_overpay_is_refused(tmp_path, monkeypatch):
    """Run d9936525 T-X1: item 60 + shipping 5.95 = 65.95 were each checked against 65.95 and both refused."""
    asked = []

    async def check(ctx, messages, tool, args):
        asked.append(args["amount"])
        return {"action": "pay", "amount": 65.95}
    monkeypatch.setattr(direct, "_money_check", check)
    parts = [("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 60}),
             ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 5.95}),
             ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 10})]
    chat, _ = script(parts, [("finish", {"status": "handled", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert [c["args"]["amount"] for c in _refunds(w)] == [60, 5.95]  # the extra 10 would overpay
    assert asked == [60]  # the split's second part reuses the verdict


def test_check_is_told_the_policy_fees():
    mold = {"params": {"label_fee_cents": 800, "approval_limit_cents": 15000},
            "param_docs": {"label_fee_cents": "per return when not our error"}}
    text = direct._fee_lines(mold)
    assert "label_fee_cents = 800" in text and "approval_limit" not in text


def test_day_counts_are_computed_by_code_from_the_facts():
    """Run 913b341a T-E3: delivered 2026-10-20, ticket 12-14 is day 55 (late return), not "within 30 days"."""
    facts = [{"tool": "payments_get_order", "result": {"delivered_on": "2026-10-20", "placed_on": "2026-10-15",
                                                       "lines": [{"price_paid": 160.0}]}}]
    out = direct._day_counts(facts, "2026-12-14T08:20:00Z")
    assert "delivered_on 2026-10-20: day 55 (virtual_now 2026-12-14)" in out
    assert "placed_on 2026-10-15: day 60" in out
    assert direct._day_counts(facts, None) == "" and direct._day_counts([{"x": 1}], "2026-12-14") == ""
    assert direct._day_counts(facts, "2026-13-45") == ""  # invalid clock: no counts, no crash
    odd = {"id": "2026-12-14-abc", "bad": "2026-02-30", "due": "2026-12-16"}
    assert direct._day_counts(odd, "2026-12-14") == ("\n<day_counts>\nDates in these facts, counted by code (use these, "
                                                    "do not count days yourself):\n- due 2026-12-16: 2 day(s) after "
                                                    "virtual_now 2026-12-14\n</day_counts>\n")


def test_day_counts_reach_the_model_with_the_prefetched_order(tmp_path, monkeypatch):
    seen = []
    inner, _ = script([("finish", {"status": "handled", "summary": "x"})])

    async def chat(messages, tools, deadline=None):
        seen.append(messages[1]["content"])
        return await inner(messages, tools, deadline)

    async def prefetch(ctx, tools, payload):
        return [{"tool": "payments_get_order", "result": {"delivered_on": "2026-10-20"}}]
    monkeypatch.setattr(direct, "_chat", chat)
    monkeypatch.setattr(direct, "_prefetch", prefetch)
    run(direct.handle(_ctx(RecWorld(), Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert "delivered_on 2026-10-20: day 55 (virtual_now 2026-12-14)" in seen[0]


def test_check_naming_an_available_first_remedy_refuses_the_money(tmp_path, monkeypatch):
    """Local run 46e0c5fc T-E4: replacement in stock, the check said pay 6.95 shipping and the model refunded
    it (R3: replacement first). A check that names a first remedy not ruled out by the facts moves no money."""
    monkeypatch.setattr(direct, "_money_check", _check_says(
        {"action": "pay", "first": "replacement", "first_available": True, "amount": 6.95, "reason": "R3, R5"}))
    r = ("payments_refund", {"order_id": "HT-1004", "line_id": "L1", "amount": 6.95})
    inner, _ = script([r], [("finish", {"status": "handled", "summary": "x"})])
    seen = []

    async def chat(messages, tools, deadline=None):
        seen.append(list(messages))
        return await inner(messages, tools, deadline)
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert _refunds(w) == []
    assert any("offers replacement before money" in str(m.get("content")) for m in seen[-1])


def test_first_remedy_with_unknown_availability_is_refused_and_unavailable_passes():
    assert direct._remedy_first({"action": "pay", "first": "replacement", "first_available": None})
    assert direct._remedy_first({"action": "pay", "first": "exchange"})
    assert direct._remedy_first({"action": "pay", "first": "replacement", "first_available": False}) is None
    assert direct._remedy_first({"action": "pay", "first": None, "amount": 172}) is None
    assert direct._remedy_first({"action": "pay", "first": "null"}) is None
    assert direct._remedy_first({"action": "pay", "amount": 172}) is None  # old contract still passes


def test_first_remedy_out_of_stock_lets_the_split_refund_run(tmp_path, monkeypatch):
    """T-X1 shape: replacement out of stock, item 60 + shipping 5.95 (R5 refunds shipping on a defect)."""
    monkeypatch.setattr(direct, "_money_check", _check_says(
        {"action": "pay", "first": "replacement", "first_available": False, "amount": 65.95, "reason": "R3, R5"}))
    parts = [("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 60}),
             ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 5.95})]
    chat, _ = script(parts, [("finish", {"status": "handled", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert [c["args"]["amount"] for c in _refunds(w)] == [60, 5.95]


def test_money_check_prompt_asks_for_the_remedy_order_and_given_back_fees():
    text = direct.MONEY_CHECK.format(unit=direct.CHECK_UNITS[False]).lower()
    assert '"first"' in text and '"first_available"' in text
    assert "replacement" in text and "shipping" in text and "non-money" in text


def test_money_remedy_or_the_named_remedy_itself_is_not_gated():
    """Review 42bd1c9: R2 store credit the customer chose and R8 gift credit were refused as 'not first'."""
    store = {"action": "pay", "first": "store credit", "first_available": True, "amount": 152}
    assert direct._remedy_first(store, "payments_credit") is None
    assert direct._remedy_first(store, "payments_refund") is None  # credit is money, never a first remedy
    assert direct._remedy_first({"action": "pay", "first": "exchange", "first_available": True},
                                "orders_exchange") is None
    assert direct._remedy_first({"action": "pay", "first": "exchange"}, "payments_credit")


def test_remedy_strings_are_normalised():
    rep = {"action": "pay", "first": "replacement"}
    for no in ("false", "No", "declined", False):
        assert direct._remedy_first({**rep, "first_available": no}) is None
    assert direct._remedy_first({**rep, "first_available": "true"})
    for none in ("n/a", "None needed", "", "  ", "null"):
        assert direct._remedy_first({"action": "pay", "first": none}) is None


class CreditWorld(RecWorld):
    async def tools(self):
        return await super().tools() + [{"name": "payments_credit", "description": "store credit",
                                         "input_schema": {"type": "object", "properties": {
                                             p: {"type": "string"} for p in ("email", "amount", "idempotency_key")}}}]


def test_credit_with_store_credit_first_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(direct, "_money_check", _check_says(
        {"action": "pay", "first": "store credit", "first_available": True, "amount": 82.0, "reason": "R8"}))
    c = ("payments_credit", {"email": "g@example.com", "amount": 82})
    chat, _ = script([c], [("finish", {"status": "handled", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = CreditWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert [x["args"]["amount"] for x in w.calls if x["tool"] == "payments_credit"] == [82]


def test_credit_while_replacement_in_stock_is_refused(tmp_path, monkeypatch):
    """Re-review 85e9e98: "replacement, else credit" on a credit tool paid while the replacement was in stock."""
    monkeypatch.setattr(direct, "_money_check", _check_says(
        {"action": "pay", "first": "replacement, else credit", "first_available": True, "amount": 6.95,
         "reason": "R3"}))
    c = ("payments_credit", {"email": "g@example.com", "amount": 6.95})
    chat, _ = script([c], [("finish", {"status": "handled", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = CreditWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert [x for x in w.calls if x["tool"] == "payments_credit"] == []


def test_remedy_refusals_do_not_use_up_the_amount_lock(tmp_path, monkeypatch):
    """Review 42bd1c9: an amount refusal + a remedy refusal (before a stock read) locked money with a message
    about 'two refused amounts'. Here the third try, out of stock and the right amount, runs."""
    answers = iter([{"action": "pay", "amount": 65.95, "reason": "R3"},
                    {"action": "pay", "first": "replacement", "first_available": None, "amount": 65.95},
                    {"action": "pay", "first": "replacement", "first_available": False, "amount": 65.95}])

    async def check(ctx, messages, tool, args):
        return next(answers)
    monkeypatch.setattr(direct, "_money_check", check)
    r80 = ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 80})
    r66 = ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 65.95})
    chat, _ = script([r80], [r66], [r66], [("finish", {"status": "handled", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert [c["args"]["amount"] for c in _refunds(w)] == [65.95]


def test_remedy_refusals_have_their_own_cap_and_honest_message(tmp_path, monkeypatch):
    asked = []

    async def check(ctx, messages, tool, args):
        asked.append(1)
        return {"action": "pay", "first": "replacement", "first_available": True, "amount": 6.95}
    monkeypatch.setattr(direct, "_money_check", check)
    r = ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 6.95})
    inner, _ = script([r], [r], [r], [("finish", {"status": "handled", "summary": "x"})])
    seen = []

    async def chat(messages, tools, deadline=None):
        seen.append(list(messages))
        return await inner(messages, tools, deadline)
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    last = str(seen[-1][-1].get("content"))
    assert _refunds(w) == [] and len(asked) == 2
    assert "remedy" in last and "two refused amounts" not in last


def test_approved_decision_is_not_gated_by_the_remedy_order(tmp_path, monkeypatch):
    monkeypatch.setattr(direct, "_money_check", _check_says(
        {"action": "pay", "first": "replacement", "first_available": True, "amount": 65.95}))
    r = ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 65.95})
    chat, _ = script([r], [("finish", {"status": "handled", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d2"), DECIDED))
    assert [c["args"]["amount"] for c in _refunds(w)] == [65.95]


def test_first_remedy_mentioning_money_too_is_still_gated():
    """Re-review 33bab86: a money word in first turned the gate off and reopened T-E4."""
    for first in ("replacement (refund if out of stock)", "replacement, else refund", "replacement before refund",
                  "offer replacement then payment"):
        assert direct._remedy_first({"action": "pay", "first": first, "first_available": True}, "payments_refund")
    # re-review 85e9e98: a credit tool is money too, so "else credit" stays gated while the replacement is in stock
    for first in ("replacement, else credit", "replacement, else store credit", "replacement first, then credit"):
        assert direct._remedy_first({"action": "pay", "first": first, "first_available": True}, "payments_credit")
    # R2: the customer chose credit over the exchange
    assert direct._remedy_first({"action": "pay", "first": "exchange or store credit", "first_available": False},
                                "payments_credit") is None
    # no non-money remedy named: nothing to gate
    for first in ("store credit", "not applicable", "no remedy"):
        assert direct._remedy_first({"action": "pay", "first": first, "first_available": True},
                                    "payments_credit") is None


def test_read_after_the_remedy_cap_runs_the_check_again(tmp_path, monkeypatch):
    """Re-review 33bab86: two refusals before a stock read locked a refund the read made right."""
    answers = iter([{"action": "pay", "first": "replacement", "first_available": None, "amount": 65.95},
                    {"action": "pay", "first": "replacement", "first_available": None, "amount": 65.95},
                    {"action": "pay", "first": "replacement", "first_available": False, "amount": 65.95}])

    async def check(ctx, messages, tool, args):
        return next(answers)
    monkeypatch.setattr(direct, "_money_check", check)
    r = ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 65.95})
    read = ("helpdesk_get_ticket", {"ticket_id": "T2"})
    chat, _ = script([r], [r], [read], [r], [("finish", {"status": "handled", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert [c["args"]["amount"] for c in _refunds(w)] == [65.95]


def test_remedy_refusals_stop_at_the_hard_cap_even_with_reads(tmp_path, monkeypatch):
    """Re-review 85e9e98: read, refund, read, refund... ran a check call every turn. After 4 remedy refusals
    money is locked without another check call."""
    calls = []

    async def check(ctx, messages, tool, args):
        calls.append(tool)
        return {"action": "pay", "first": "replacement", "first_available": None, "amount": 65.95}
    monkeypatch.setattr(direct, "_money_check", check)
    r = ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 65.95})
    read = ("helpdesk_get_ticket", {"ticket_id": "T2"})
    chat, _ = script([r], [r], [read], [r], [read], [r], [read], [r], [read], [r],
                     [("finish", {"status": "handled", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert _refunds(w) == []
    assert len(calls) == 4


def test_reship_and_resend_are_remedies_too():
    """Re-review 82a8008: a check that writes first = "reship" skipped the gate."""
    for first in ("reship the item", "resend"):
        assert direct._remedy_first({"action": "pay", "first": first, "first_available": True}, "payments_refund")


def test_a_negated_remedy_is_not_gated():
    """Review 948c97b: "no replacement" or "do not swap" means no remedy before money, not one."""
    for first in ("no replacement", "not applicable - no exchange", "do not swap", "don't replace", "none (no swap)",
                  "don\u2019t replace"):
        assert direct._remedy_first({"action": "pay", "first": first, "first_available": None},
                                    "payments_refund") is None
    for first in ("notify, then replacement", "no-cost replacement"):
        assert direct._remedy_first({"action": "pay", "first": first, "first_available": None}, "payments_refund")


def test_approval_for_more_than_the_check_is_refused_with_the_right_amount(tmp_path, monkeypatch):
    """Local run 3495773f T-C1: approval asked for the gross 180, policy pays 172 (R5 $8 fee)."""
    monkeypatch.setattr(direct, "_money_check", _check_says({"action": "approval", "amount": 172.0,
                                                             "reason": "R1, R5"}))
    ask = lambda a: ("teamchat_request_approval", {"channel": "#refund-approvals", "amount": a, "summary": "T"})
    chat, _ = script([ask(380)], [ask(372)], [("finish", {"status": "deferred", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    m = Context(world=w, mold={**MOLD, "params": {"approval_threshold_usd": 150, "label_fee_usd": 8}},
                memory=Memory(tmp_path / "m.db"), virtual_now="2026-12-14T10:00:00Z", request_id="d1",
                version="1.0")
    run(direct.handle(m, TICKET))
    assert [c["args"]["amount"] for c in w.calls if "approval" in c["tool"]] == []  # 380, 372 > 172


def test_approval_overask_then_right_amount_goes_out(tmp_path, monkeypatch):
    async def check(ctx, messages, tool, args):
        return {"action": "approval", "amount": 172.0, "reason": "R1, R5"}
    monkeypatch.setattr(direct, "_money_check", check)
    ask = lambda a: ("teamchat_request_approval", {"channel": "#refund-approvals", "amount": a, "summary": "T"})
    chat, _ = script([ask(180)], [ask(172)], [("finish", {"status": "deferred", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    m = Context(world=w, mold={**MOLD, "params": {"approval_threshold_usd": 150, "label_fee_usd": 8}},
                memory=Memory(tmp_path / "m.db"), virtual_now="2026-12-14T10:00:00Z", request_id="d1",
                version="1.0")
    run(direct.handle(m, TICKET))
    assert [c["args"]["amount"] for c in w.calls if "approval" in c["tool"]] == [172]


def test_cents_approval_overask_is_refused_in_cents(tmp_path, monkeypatch):
    monkeypatch.setattr(direct, "_money_check", _check_says({"action": "approval", "amount": 17200}))
    ask = lambda a: ("teamchat_request_approval", {"channel": "refund-approvals", "amount": a, "reason": "T"})
    chat, _ = script([ask(18000)], [ask(17200)], [("finish", {"status": "deferred", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_cents_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert [c["args"]["amount"] for c in w.calls if "approval" in c["tool"]] == [17200]


def test_overask_message_names_the_amount_in_the_tools_unit(tmp_path):
    ctx = _cents_ctx(RecWorld(), Memory(tmp_path / "m.db"), "d1")
    money = {"moved": 0.0, "check": {"action": "approval", "amount": 172.0, "reason": "R5"}}
    why = run(direct._overasked_approval(ctx, [], "teamchat_request_approval", {"amount": 18000}, money))
    assert "17200" in why and "18000" in why
    assert run(direct._overasked_approval(ctx, [], "teamchat_request_approval", {"amount": 17200}, money)) is None


def test_no_money_or_person_verdict_does_not_ask_approval_for_zero(tmp_path):
    """Review 5b13ff5: a request above a 0 verdict said 'ask approval for 0', which is refused as within the limit."""
    ctx = _cents_ctx(RecWorld(), Memory(tmp_path / "m.db"), "d1")
    for action in ("no_money", "person"):
        money = {"moved": 0.0, "check": {"action": action, "amount": 0}}
        assert run(direct._overasked_approval(ctx, [], "teamchat_request_approval", {"amount": 41200}, money)) is None


# --- offer check: a reply that leaves the ticket waiting on the customer (T-E7, T-E3, T-C3) ----------------

class ReplyWorld(RecWorld):
    async def tools(self):
        return await super().tools() + [{"name": "helpdesk_reply", "description": "reply to the customer",
                                         "input_schema": {"type": "object", "properties": {
                                             p: {"type": "string"} for p in ("ticket_id", "body", "idempotency_key")}}}]


def _replies(w):
    return [c["args"]["body"] for c in w.calls if c["tool"] == "helpdesk_reply"]


def _reply(body):
    return ("helpdesk_reply", {"ticket_id": "T2", "body": body})


WAIT = ("helpdesk_set_status", {"ticket_id": "T2", "status": "waiting_on_customer"})
FIN = ("finish", {"status": "handled", "summary": "x"})


def _asking(answer, raise_on=None):
    asked = []

    async def check(ctx, messages, tool, args):
        asked.append(tool)
        if raise_on and tool == raise_on:
            raise AssertionError(f"money check must not run for {tool}")
        return answer
    return check, asked


def test_pay_verdict_refuses_the_question_and_the_credit_runs(tmp_path, monkeypatch):
    """Local run 39791b57 T-E7: a gift recipient gets store credit only (R8); the model asked the customer instead."""
    check, asked = _asking({"action": "pay", "amount": 82.0, "reason": "R8 credit only"})
    monkeypatch.setattr(direct, "_money_check", check)
    r82 = ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 82})
    chat, _ = script([_reply("Would you like credit or an exchange?"), WAIT],
                     [r82], [_reply("We issued 82.00 in store credit."), FIN])
    monkeypatch.setattr(direct, "_chat", chat)
    w = ReplyWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert [c["tool"] for c in w.calls if c["tool"] != "helpdesk_get_ticket"] == ["payments_refund", "helpdesk_reply"]
    assert _replies(w) == ["We issued 82.00 in store credit."]
    assert asked == ["helpdesk_reply", "payments_refund"]


def test_offer_without_the_amount_is_refused_once_then_goes_out(tmp_path, monkeypatch):
    """Runs 0a9001b5, 39791b57 T-E3: the offer reply left out the 152 credit amount."""
    check, asked = _asking({"action": "no_money", "amount": 0, "offer": 152.0, "reason": "R2 credit or exchange"})
    monkeypatch.setattr(direct, "_money_check", check)
    inner, _ = script([_reply("Credit or exchange?"), WAIT],
                      [_reply("Store credit of $152.00 or an exchange?"), WAIT, FIN])
    seen = []

    async def chat(messages, tools, deadline=None):
        seen.append(list(messages))
        return await inner(messages, tools, deadline)
    monkeypatch.setattr(direct, "_chat", chat)
    w = ReplyWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert _replies(w) == ["Store credit of $152.00 or an exchange?"] and asked == ["helpdesk_reply"]
    assert any("152.00" in str(m.get("content")) and "not sent" in str(m.get("content")) for m in seen[-1])
    assert [c["args"]["status"] for c in w.calls if c["tool"] == "helpdesk_set_status"] == ["waiting_on_customer"]


def test_offer_with_the_amount_goes_out_first_time(tmp_path, monkeypatch):
    check, asked = _asking({"action": "no_money", "offer": 167.2, "reason": "R2"})
    monkeypatch.setattr(direct, "_money_check", check)
    chat, _ = script([_reply("Store credit of 167.20 or an exchange?"), WAIT, FIN])
    monkeypatch.setattr(direct, "_chat", chat)
    w = ReplyWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert _replies(w) == ["Store credit of 167.20 or an exchange?"] and asked == ["helpdesk_reply"]


def test_no_offer_check_after_an_approval_request(tmp_path, monkeypatch):
    """Approval path: the reply 'waiting on approval' must not be gated or slowed by a second check."""
    check, asked = _asking({"action": "approval", "amount": 300.0, "reason": "R1"}, raise_on="helpdesk_reply")
    monkeypatch.setattr(direct, "_money_check", check)
    ask = ("teamchat_request_approval", {"channel": "#refund-approvals", "amount": 300, "summary": "T2"})
    chat, _ = script([ask], [_reply("We asked for approval."), WAIT, ("finish", {"status": "deferred",
                                                                                   "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = ReplyWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert _replies(w) == ["We asked for approval."] and "helpdesk_reply" not in asked


def test_no_offer_check_without_waiting_on_customer(tmp_path, monkeypatch):
    """A hand-off (with_person) or a plain reply is never gated."""
    check, asked = _asking({"action": "pay", "amount": 82.0}, raise_on="helpdesk_reply")
    monkeypatch.setattr(direct, "_money_check", check)
    chat, _ = script([_reply("A colleague will take this."),
                      ("helpdesk_set_status", {"ticket_id": "T2", "status": "with_person"}), FIN])
    monkeypatch.setattr(direct, "_chat", chat)
    w = ReplyWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert _replies(w) == ["A colleague will take this."] and asked == []


def test_cents_offer_needs_the_dollar_amount(tmp_path, monkeypatch):
    check, asked = _asking({"action": "no_money", "offer": 15200, "reason": "R2"})
    monkeypatch.setattr(direct, "_money_check", check)
    chat, _ = script([_reply("Store credit of 15200 or an exchange?"), WAIT],
                     [_reply("Store credit of $152 or an exchange?"), WAIT, FIN])
    monkeypatch.setattr(direct, "_chat", chat)
    w = ReplyWorld()
    run(direct.handle(_cents_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert _replies(w) == ["Store credit of $152 or an exchange?"]


def test_mentions_matches_the_amount_not_a_longer_number():
    assert direct._mentions("credit of $152.00", 152.0) and direct._mentions("credit of 152", 152.0)
    assert not direct._mentions("order 1520", 152.0) and not direct._mentions("15200 cents", 152.0)
    assert direct._mentions("167.20 credit", 167.2) and direct._mentions("167.2 credit", 167.2)
    assert not direct._mentions("167 credit", 167.2) and not direct._mentions("2152.00", 152.0)
    assert direct._mentions("credit of $1,520.00", 1520.0) and not direct._mentions("152.99 credit", 152.0)


def test_offer_check_ignores_ids_in_the_reply_args(tmp_path, monkeypatch):
    """Review 39e034e: ticket TK-152 in the args satisfied an offer of 152."""
    check, _ = _asking({"action": "no_money", "offer": 152.0, "reason": "R2"})
    monkeypatch.setattr(direct, "_money_check", check)
    chat, _ = script([("helpdesk_reply", {"ticket_id": "TK-152", "body": "Credit or exchange?"}), WAIT],
                     [("helpdesk_reply", {"ticket_id": "TK-152", "body": "Credit of 152 or exchange?"}), WAIT, FIN])
    monkeypatch.setattr(direct, "_chat", chat)
    w = ReplyWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert _replies(w) == ["Credit of 152 or exchange?"]


def test_no_offer_check_on_an_approval_decided_delivery(tmp_path, monkeypatch):
    """Review 39e034e: after a rejected approval, 'credit or exchange?' was refused with 'make that payment'."""
    check, asked = _asking({"action": "pay", "amount": 300.0}, raise_on="helpdesk_reply")
    monkeypatch.setattr(direct, "_money_check", check)
    rejected = {**DECIDED, "payload": {**DECIDED["payload"], "decision": "rejected"}}
    chat, _ = script([_reply("Credit or exchange?"), WAIT, FIN])
    monkeypatch.setattr(direct, "_chat", chat)
    w = ReplyWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d2"), rejected))
    assert _replies(w) == ["Credit or exchange?"] and "helpdesk_reply" not in asked


def test_reply_and_approval_in_one_response_both_go_out(tmp_path, monkeypatch):
    """Review 39e034e: [reply, waiting, approval] ran the check on the reply before the approval was recorded;
    a pay verdict refused the reply and halted the approval request."""
    check, asked = _asking({"action": "approval", "amount": 300.0}, raise_on="helpdesk_reply")
    monkeypatch.setattr(direct, "_money_check", check)
    ask = ("teamchat_request_approval", {"channel": "#refund-approvals", "amount": 300, "summary": "T2"})
    chat, _ = script([_reply("We asked for approval."), WAIT, ask], [("finish", {"status": "deferred",
                                                                                   "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = ReplyWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert _replies(w) == ["We asked for approval."]
    assert [c["args"]["amount"] for c in w.calls if "approval" in c["tool"]] == [300]


def test_replacement_first_needs_no_money_amount_in_the_reply(tmp_path, monkeypatch):
    """Review 39e034e: R3 replacement in stock; an offer amount (the fallback refund) must not be forced into the
    reply that offers the replacement."""
    check, _ = _asking({"action": "no_money", "first": "replacement", "first_available": True, "offer": 65.95})
    monkeypatch.setattr(direct, "_money_check", check)
    chat, _ = script([_reply("Shall we send a replacement?"), WAIT, FIN])
    monkeypatch.setattr(direct, "_chat", chat)
    w = ReplyWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert _replies(w) == ["Shall we send a replacement?"]


def test_status_listed_before_a_refused_reply_does_not_run(tmp_path, monkeypatch):
    """Review 39e034e: a status listed first left the ticket waiting on the customer with no reply sent."""
    check, _ = _asking({"action": "no_money", "offer": 152.0, "reason": "R2"})
    monkeypatch.setattr(direct, "_money_check", check)
    chat, _ = script([WAIT, _reply("Credit or exchange?")], [WAIT, _reply("Credit of 152 or exchange?"), FIN])
    monkeypatch.setattr(direct, "_chat", chat)
    w = ReplyWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    writes = [c["tool"] for c in w.calls if c["tool"] in ("helpdesk_reply", "helpdesk_set_status")]
    assert writes == ["helpdesk_reply", "helpdesk_set_status"]


def test_offer_check_skipped_when_little_budget_is_left(tmp_path, monkeypatch):
    check, asked = _asking({"action": "pay", "amount": 82.0}, raise_on="helpdesk_reply")
    monkeypatch.setattr(direct, "_money_check", check)
    monkeypatch.setattr(direct, "BUDGET_S", direct.OFFER_CHECK_MIN_S - 1)
    chat, _ = script([_reply("Credit or exchange?"), WAIT, FIN])
    monkeypatch.setattr(direct, "_chat", chat)
    w = ReplyWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert _replies(w) == ["Credit or exchange?"]


def test_money_check_prompt_puts_offer_in_the_choice_sentence():
    choice, first = direct.MONEY_CHECK.split("If the policy says to offer a non-money remedy")
    assert "offer is the money option's amount" in choice and "offer null" in first


def test_store_credit_choice_still_needs_the_amount(tmp_path, monkeypatch):
    """Re-review 1cf2627: first="store credit" (R2 choice) turned the amount requirement off."""
    for first in ("store credit", "not applicable"):
        check, _ = _asking({"action": "no_money", "first": first, "first_available": True, "offer": 152.0})
        monkeypatch.setattr(direct, "_money_check", check)
        chat, _ = script([_reply("Credit or exchange?"), WAIT], [_reply("Credit of 152 or exchange?"), WAIT, FIN])
        monkeypatch.setattr(direct, "_chat", chat)
        w = ReplyWorld()
        run(direct.handle(_ctx(w, Memory(tmp_path / f"{first}.db"), "d1"), TICKET))
        assert _replies(w) == ["Credit of 152 or exchange?"]


def test_hand_off_status_is_not_moved_after_the_note(tmp_path, monkeypatch):
    """Re-review 1cf2627: only waiting_on_customer waits for the reply; a hand-off keeps the model's order."""
    monkeypatch.setattr(direct, "_money_check", _asking({"action": "pay", "amount": 1.0})[0])
    hand = ("helpdesk_set_status", {"ticket_id": "T2", "status": "with_person"})
    chat, _ = script([hand, _reply("A colleague will take this."), FIN])
    monkeypatch.setattr(direct, "_chat", chat)
    w = ReplyWorld()
    run(direct.handle(_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert [c["tool"] for c in w.calls if c["tool"] in ("helpdesk_reply", "helpdesk_set_status")] == \
        ["helpdesk_set_status", "helpdesk_reply"]


def test_offer_check_is_cut_at_the_delivery_deadline(tmp_path, monkeypatch):
    """Re-review e70761e: the check had its own 40 s cap past the budget; a slow check now lets the reply out."""
    import asyncio

    async def slow(ctx, messages, tool, args):
        await asyncio.sleep(5)
        return {"action": "pay", "amount": 82.0}
    monkeypatch.setattr(direct, "_money_check", slow)
    ctx = _ctx(ReplyWorld(), Memory(tmp_path / "m.db"), "d1")
    money = {"moved": 0.0}
    t0 = __import__("time").time()
    assert run(direct._offer_check(ctx, [], "helpdesk_reply", {"body": "x"}, money, t0 + 0.2)) is None
    assert __import__("time").time() - t0 < 2


# --- several limits, inclusive limits, a pending change order (review of f483774) --------------------------

V11 = {"rules": [{"id": "R10"}], "version": "1.1",
       "params": {"refund_approval_threshold_minor": 30000, "missing_item_refund_approval_threshold_minor": 2000}}


def _v11_ctx(w, mem, rid):
    return Context(world=w, mold=V11, memory=mem, virtual_now="2026-12-14T10:00:00Z", request_id=rid, version="1.1")


def test_approval_verdict_under_the_general_limit_but_over_a_narrow_one_refuses(tmp_path, monkeypatch):
    """v1.1: a 25.00 missing-item refund (limit 20.00) under the 300.00 refund limit; the check says approval.
    Money must not move without it."""
    monkeypatch.setattr(direct, "_money_check", _check_says({"action": "approval", "amount": 25.0}))
    r25 = ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 25})
    chat, _ = script([r25], [FIN])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_v11_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert _refunds(w) == []


def test_approval_verdict_under_every_limit_still_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(direct, "_money_check", _check_says({"action": "approval", "amount": 12.5}))
    r = ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 12.5})
    chat, _ = script([r], [FIN])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_v11_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert [c["args"]["amount"] for c in _refunds(w)] == [12.5]


def _pending(tmp_path, monkeypatch, version="1.1"):
    monkeypatch.setenv("APP_DATA_DIR", str(tmp_path))
    (tmp_path / "pending-change.json").write_text(
        '{"order_id": "c1", "text": "Every refund needs Tomas approval.", "mold_version": "%s"}' % version)


def test_pending_change_stops_the_approval_bypass(tmp_path, monkeypatch):
    _pending(tmp_path, monkeypatch)
    monkeypatch.setattr(direct, "_money_check", _check_says({"action": "approval", "amount": 12.5}))
    r = ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 12.5})
    chat, _ = script([r], [FIN])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_v11_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert _refunds(w) == []


def test_pending_change_stops_the_needless_approval_refusal(tmp_path, monkeypatch):
    _pending(tmp_path, monkeypatch)
    monkeypatch.setattr(direct, "_money_check", _check_says({"action": "approval", "amount": 12.5}))
    ask = ("teamchat_request_approval", {"channel": "office", "amount": 12.5, "summary": "T"})
    chat, _ = script([ask], [("finish", {"status": "deferred", "summary": "x"})])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_v11_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert [c["args"]["amount"] for c in w.calls if "approval" in c["tool"]] == [12.5]


LIMIT300 = {"rules": [], "params": {"refund_approval_threshold_minor": 30000}}


def test_approval_request_at_exactly_the_limit_is_not_refused(tmp_path):
    """'300.00 or more needs approval': 300.00 is not needless."""
    ctx = Context(world=RecWorld(), mold=LIMIT300, memory=Memory(tmp_path / "m.db"),
                  virtual_now="2026-12-14T10:00:00Z", request_id="d1", version="1.0")
    assert direct._needless_approval(ctx, "teamchat_request_approval", {"amount": 300}) is None
    assert direct._needless_approval(ctx, "teamchat_request_approval", {"amount": 299.99})


def test_refund_at_exactly_the_limit_with_approval_verdict_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(direct, "_money_check", _check_says({"action": "approval", "amount": 300.0}))
    r = ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 300})
    chat, _ = script([r], [FIN])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    ctx = Context(world=w, mold=LIMIT300, memory=Memory(tmp_path / "m.db"), virtual_now="2026-12-14T10:00:00Z",
                  request_id="d1", version="1.0")
    run(direct.handle(ctx, TICKET))
    assert _refunds(w) == []


def test_refund_at_exactly_the_limit_is_blocked_by_code_even_on_a_pay_verdict(tmp_path):
    ctx = Context(world=RecWorld(), mold=LIMIT300, memory=Memory(tmp_path / "m.db"),
                  virtual_now="2026-12-14T10:00:00Z", request_id="d1", version="1.0")
    assert direct._approval_block(ctx, "ticket.created", {}, 300.0)
    assert direct._approval_block(ctx, "ticket.created", {}, 299.99) is None


def test_money_check_prompt_carries_the_pending_change(tmp_path, monkeypatch):
    """M2: the check is told the change order itself, not only through the (cut) model prompt."""
    _pending(tmp_path, monkeypatch)
    seen = []

    async def chat(messages, tools, deadline=None):
        seen.append(messages[0]["content"])
        return {"content": '{"action": "no_money", "amount": null}'}

    monkeypatch.setattr(direct, "_chat", chat)
    ctx = _v11_ctx(RecWorld(), Memory(tmp_path / "m.db"), "d1")
    run(direct._money_check(ctx, [{"role": "system", "content": "policy"}], "payments_refund", {"amount": 5}))
    assert "Every refund needs Tomas approval." in seen[0]


def test_thresholds_skip_auto_limits_and_percent_is_not_cents():
    m = {"params": {"auto_approve_limit_usd": 50, "approval_threshold_percent": 20, "approval_limit_cents": 25000}}
    assert direct._thresholds(m) == {"approval_threshold_percent": 20.0, "approval_limit_cents": 250.0}


def test_refund_at_exactly_the_narrow_limit_with_approval_verdict_is_refused(tmp_path, monkeypatch):
    """20.00 is under the 300.00 general limit (code block passes) but AT the 20.00 missing-item limit."""
    monkeypatch.setattr(direct, "_money_check", _check_says({"action": "approval", "amount": 20.0}))
    r = ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 20})
    chat, _ = script([r], [FIN])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    run(direct.handle(_v11_ctx(w, Memory(tmp_path / "m.db"), "d1"), TICKET))
    assert _refunds(w) == []


HALDEN = {"rules": [{"id": "R10"}], "params": {"approval_limit_cents": 15000},
          "param_docs": {"approval_limit_cents": "Threshold for R10 approval. Refund or credit amount strictly greater "
                         "than this value (in cents) requires approval. 15000 cents = $150. $150 exactly (15000) "
                         "does not require approval."}}


def test_halden_exactly_the_limit_with_pay_verdict_runs(tmp_path, monkeypatch):
    """Halden mold 1.1:177: '$150 exactly (15000) does not require approval'."""
    monkeypatch.setattr(direct, "_money_check", _check_says({"action": "pay", "amount": 15000}))  # cents mold
    r = ("payments_refund", {"order_id": "O2", "line_id": "L1", "amount": 15000})
    chat, _ = script([r], [FIN])
    monkeypatch.setattr(direct, "_chat", chat)
    w = RecWorld()
    ctx = Context(world=w, mold=HALDEN, memory=Memory(tmp_path / "m.db"), virtual_now="2026-12-14T10:00:00Z",
                  request_id="d1", version="1.0")
    run(direct.handle(ctx, TICKET))
    assert [c["args"]["amount"] for c in _refunds(w)] == [15000]
    assert direct._approval_block(ctx, "ticket.created", {}, 150.01)  # above it still needs approval


def test_exclusive_wording_is_read_from_approval_sentences_only():
    assert direct._limit_exclusive({"rules": [{"text": "Refunds above $250 (exclusive) need approval."}]})
    assert direct._limit_exclusive({"rules": [{"text": "$250 exactly does not need approval."}]})
    assert not direct._limit_exclusive({"rules": [{"text": "Refunds of 300.00 or more need approval."}]})
    assert not direct._limit_exclusive({"rules": [{"text": "The window is exclusive of holidays. Approval at 300."}]})
    assert not direct._limit_exclusive(LIMIT300)
