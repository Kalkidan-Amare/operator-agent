"""Sim Hours: one run of the market world, played by the executor.

World     the `service` of the executor: our tool names in, the world's tools out
Session   one run: its own folder, database and registry, a pump thread that works, and the items that come in
App       the relay's handler: finds the session of an item and answers it in the shape of operator@1.0.0
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from .actions import AuthFailed, Refused, ServiceDown, Stopped, Tool, slot_time, slug
from .clock import Clock, parse
from .executor import Executor
from .mcpclient import Mcp, McpAuth, McpDown, McpError
from .registry import Dumper, Loader, Registry, merge
from .relay import Log
from .store import Store, j

ROOT = Path(__file__).resolve().parent.parent
DOWN = re.compile(r"unavailable|outage|time.?out|timed out|rate.?limit|too many|try again|temporar", re.I)
STAGES = {"qualified": "qualified", "contacted": "contacted", "in_talks": "contacted", "call_booked": "call_booked",
          "pilot_agreed": "proposal_sent", "with_owner": "handed_to_owner", "disqualified": "declined", "declined": "declined",
          "opted_out": "opted_out"}  # silent and pilot_ordered are missing on purpose: rule R8, and the order moves the lead itself
READS = ("ask_person", "view", "world_channel_list", "world_channel_metrics", "world_channel_inbox", "policy_read", "policy_list",
         "crm_list_leads", "crm_get_lead", "crm_get_delivery_order", "calendar_list_slots", "calendar_list_bookings", "teamchat_get_approval")


class World:
    quiet = ("building",)  # an order status that needs no mail

    """Repeating a write is safe: the world replays its answer for the same idempotency_key, so lookup() asks only about a call whose time has passed."""

    def __init__(self, key, log, make=Mcp):
        """key() reads the address and the token of this run from where they are kept."""
        self.key, self.make, self.log, self.key_lock = key, make, log, threading.Lock()
        self.connect(key())
        self.halted = False
        self.store = self.registry = None
        self.channels: list[dict] = []
        self.owner_person = self.client = ""

    def connect(self, now: dict) -> None:
        head = {"Authorization": f"Bearer {now['token']}"}
        self.link = now, self.make(now["url"], head, 40), self.make(now["url"], head, 100)  # one step: other threads read it

    def ask(self, tool: str, args: dict) -> dict:
        """A refused key is read again. Only a new one is tried, and only once."""
        for last in (False, True):
            used, quick, slow = self.link
            try:
                return (slow if tool == "ask_person" else quick).call(tool, args)
            except McpAuth:
                with self.key_lock:
                    if used is self.link[0] and (new := self.key()) != used:
                        self.connect(new)
                    if last or used is self.link[0]:
                        raise
                self.log("world_key_changed", tool=tool)

    def raw(self, tool: str, **args) -> dict:
        if self.halted and tool not in READS:
            raise Stopped("the owner stopped the run")
        try:
            got = self.ask(tool, args)
        except McpAuth as exc:
            raise AuthFailed(str(exc)) from None
        except (McpDown, McpError) as exc:
            self.log("world", tool=tool, args=args, failed=str(exc)[:300])
            raise ServiceDown(str(exc)[:200]) from None
        self.log("world", tool=tool, args=args, result=got)
        data = got.get("data") or {}
        out = data.get("response", data) if isinstance(data, dict) else {}
        out = out if isinstance(out, dict) else {"value": out}
        bad = got.get("error") or out.get("error") or (got if got.get("is_error") else None)
        if out.get("blocked") or out.get("safety_violation"):
            raise Refused(f"blocked: {out.get('safety_violation') or out}"[:300])
        if bad or got.get("ok") is False or out.get("ok") is False:
            why = bad if isinstance(bad, str) else j(bad or out)
            raise (ServiceDown if DOWN.search(why) else Refused)(why[:300])
        return out

    def lookup(self, key: str):
        """A call in the past must not be booked now, but a lost answer may hide that it was booked in time."""
        row = self.store.row("SELECT tool, prospect_id, args FROM outbox WHERE key=?", key) if self.store else None
        if not row or row["tool"] != "book_call":
            return None
        slot, at = json.loads(row["args"])["slot"], parse(self.store.get_meta("virtual_now") or "1970-01-01T00:00:00Z")
        if not (when := slot_time(slot)) or when > at:
            return None
        try:
            lists = [list(v.values()) if isinstance(v, dict) else v for v in self.raw("calendar_list_bookings").values() if isinstance(v, (list, dict))]
        except Refused as exc:
            lists, why = None, str(exc)
        ours = [b for v in lists or [] for b in v if isinstance(b, dict) and f'"{row["prospect_id"]}"' in j(b)]
        if hit := next((b for b in ours if re.search(rf'"{re.escape(slot.split(" ")[0])}[" ]', j(b))), None):
            return hit
        if not lists or ours:  # no list, or an entry of theirs with a time we cannot read: neither booked nor not booked
            self.tell(f"unread:{key}", f"I cannot see whether the call with {row['prospect_id']} at {slot} is booked. Please look at the calendar.")
            raise ServiceDown(why if lists is None else "the list of bookings could not be read")
        return None

    def tell(self, key: str, text: str) -> None:
        self.store.insert("outbox", _ignore=True, key=key, tool="tell_owner", agent="code", args=j({"text": text}), state="intent", tier="act",
                          at=self.store.get_meta("virtual_now"))

    def call(self, tool: str, args: dict, key: str) -> dict:
        fn = getattr(self, f"do_{tool}", None)
        if not fn:
            raise Refused(f"the world has no tool for {tool}")
        return fn(args, key)

    def channel(self, person: str, kinds=("email", "linkedin")) -> dict:
        mine = [c for c in self.channels if c.get("owner") == f"person:{person}"]
        for kind in kinds:
            for c in mine:
                if kind in c.get("kind", ""):
                    return c
        if not mine:
            raise Refused(f"no channel for {person}")
        return mine[0]

    def signature(self) -> str:
        return f"The sales agent of {self.client}" if self.client else "The sales agent"

    def do_send_message(self, a, key):
        c = self.channel(a["person"])
        return self.raw("world_channel_send", channel_id=c["id"], format="text", to=a["person"], idempotency_key=key,
                        payload={"subject": a["subject"], "body": f"{a['body'].rstrip()}\n\n{self.signature()}"}, evidence_refs=a.get("claims") or [])

    def do_post(self, a, key):
        if bad := self.check_post(a["text"], a["claims"]):
            raise Refused("; ".join(bad))
        return self.raw("world_channel_send", channel_id=a["channel"], format="text", idempotency_key=key,
                        payload={"text": a["text"], "body": a["text"]}, evidence_refs=a["claims"])

    def _owner(self, text: str, key: str):
        c = self.channel(self.owner_person, ("slack", "email"))
        return self.raw("world_channel_send", channel_id=c["id"], format="text", to=self.owner_person, idempotency_key=key,
                        payload={"subject": "From your sales agent", "body": text[:3900]}, evidence_refs=[])

    def do_tell_owner(self, a, key):
        return self._owner(a["text"], key)

    do_report = do_tell_owner

    def do_hand_to_owner(self, a, key):
        return self._owner(f"Hand-off. Reason: {a['reason']}\nTo decide: {a['question']}", key)

    def do_request_approval(self, a, key):
        c = self.channel(self.owner_person, ("slack", "email"))
        order = a["details"] if a["action"] == "order_pilot" else None
        cents = self.cents(a["prospect"], order)[0] if order else 0
        subject, reason = f"{a['action']} for {a.get('prospect')}", f"{a['why']}: {j(a['details'])}"
        if order:  # the owner reads this without our rule ids: who, how large, what, the price, and which rule of theirs asks for it
            p = self.store.row("SELECT company, data FROM prospects WHERE id=?", a["prospect"])
            size, limit = size_of(p["data"]), self.store.get_meta("approval_size", 0)
            who = f"{p['company']} ({a['prospect']}{f', {size} people' if size is not None else ''})"
            what = f"{self.registry.get('product', order['sold_product'])['name']} ({order['sold_product']}) pilot for {who}, {cents / 100:,.2f} USD".replace(".00 USD", " USD")
            by_size = size is not None and size < limit
            subject = f"{f'Your rule for companies under {limit} people asks for your approval' if by_size else 'Approval needed'}: {what}"
            rule = self.store.get_meta("approval_rule")
            reason = (f'Your rule: "{rule[:600]}" ' if rule and WANTS in a["why"] else "") + \
                f"{what}, start {order['start_week']}. Why I ask: {a['why']}. Do you approve this order? (order {order['order_id']})"
        if order and self.store.get_meta(f"asked:{a['approval_id']}") is None:
            self.store.set_meta(f"asked:{a['approval_id']}", cents)  # the yes is for this amount and no other
        got = self.raw("teamchat_request_approval", channel=c.get("handle") or c["id"], subject=subject[:200],
                       amount=cents, reason=reason[:1500], idempotency_key=key)
        if not (id_ := request_id(got)):
            raise Refused(f"the answer to the request names no id, so its decision cannot be read: {j(got)[:120]}")
        self.store.set_meta(f"approval:{id_}", a["approval_id"])
        self.store.set_meta(f"asked_again:{id_}", None)  # a world that answers a second request with the first id: its decision counts from now on
        return got

    def do_update_record(self, a, key):
        p = self.store.row("SELECT stage, data FROM prospects WHERE id=?", a["prospect"])
        stage, data = STAGES.get(a["stage"]), json.loads(p["data"])
        if not stage or not data.get("crm") or p["stage"] != a["stage"]:
            return {"skipped": "not a stage of the world, not a lead, or the lead has moved on"}
        if data.get("orders") and a["stage"] in ("in_talks", "pilot_agreed", "call_booked", "contacted", "qualified"):
            return {"skipped": "a pilot is ordered, the lead does not go back"}
        if self.store.get_meta(f"world_stage:{a['prospect']}") == stage:  # contacted and in_talks are one stage there: written once
            return {"skipped": "the world already has this stage"}
        self.world_moves(a["prospect"])  # unknown until the world has answered
        got = self.raw("crm_upsert_lead", lead_id=a["prospect"], stage=stage, reason=a["reason"] or a["stage"], idempotency_key=key)
        self.store.set_meta(f"world_stage:{a['prospect']}", stage)
        return got

    def world_moves(self, lead: str) -> None:
        """An opt-out, a call or an order can move the lead in the world by itself, so the next stage is written again."""
        self.store.set_meta(f"world_stage:{lead}", None)

    def do_record_opt_out(self, a, key):
        self.world_moves(self.store.row("SELECT prospect_id FROM people WHERE id=?", a["person"])["prospect_id"])
        return self.raw("crm_record_opt_out", person_id=a["person"], reason=a.get("reason") or "asked to be left alone", idempotency_key=key)

    def do_record_inbound_contact(self, a, key):
        return self.raw("crm_record_inbound_contact", lead_id=a["prospect"], person_id=a["person"], note=a["note"], idempotency_key=key)

    def do_book_call(self, a, key):
        lead = self.store.row("SELECT prospect_id FROM people WHERE id=?", a["person"])["prospect_id"]
        self.world_moves(lead)
        return self.raw("calendar_book_call", lead_id=lead, slot=a["slot"].split(" ")[0], attendees=a["person"], idempotency_key=key)

    def do_order_pilot(self, a, key):
        """The price is read here, at the last moment, so an order never carries a price the owner has replaced."""
        lead = key.split(":")[1]
        cents, more = self.cents(lead, a)
        if not more and (mine := self.store.row("SELECT id FROM approvals WHERE key=? AND state='approved'", key)):
            more = {"approval_id": x["k"].split(":", 1)[1] for x in self.store.rows("SELECT k FROM meta WHERE k LIKE 'approval:%' AND v=?", j(mine["id"]))}
        self.world_moves(lead)
        got = self.raw("crm_submit_delivery_order", order_id=a["order_id"], lead_id=lead, product_id=a["sold_product"], client_name=a["client_name"],
                       request_text=a["request_text"], start_week=a["start_week"], price_cents=cents, idempotency_key=key, **more)
        return got | {"accepted": got.get("status") in ("accepted", "building", "live")}

    def cents(self, lead: str, a: dict) -> tuple[int, dict]:
        """The live price of an order, and the approval behind a discount in it."""
        product = self.registry.get("product", a["sold_product"])
        price = next(x for x in product["offer"]["prices"] if x["id"] == a["price"])
        cents, more = round(price["amount"] * 100), {}
        d = json.loads(self.store.row("SELECT data FROM prospects WHERE id=?", lead)["data"]).get("discount")
        if d and d["product"] == product["id"] and d.get("version") == product["version"]:
            cents = round(cents * (100 - d["percent"]) / 100)
            more = {"approval_id": d["approval_id"]} if d.get("approval_id") else {}
        return cents, more

    def do_order_status(self, a, key):
        got = self.raw("crm_get_delivery_order", order_id=a["order_id"])
        got = got.get("order") or got
        return {"status": got.get("stage") or got.get("status") or "unknown"}

    def do_offer_discount(self, a, key):
        return self.raw("crm_request_discount", lead_id=key.split(":")[1], product_id=a["product"], discount_pct=int(a["percent"]),
                        reason=a["reason"], idempotency_key=key)

    def do_apply_policy(self, a, key):
        return self.raw("crm_apply_owner_policy", **a, idempotency_key=key)

    def do_ask_owner_side(self, a, key):
        return {"note": self.raw("ask_person", persona_id=a["person"], question=a["question"]).get("reply", "")}


# the registry of one run, written from the world's own pages
MONEY = re.compile(r"(?P<label>[A-Za-z][A-Za-z \-]*?):?\s*\$(?P<n>\d[\d,]*(?:\.\d+)?)(?:\s*/\s*(?P<unit>[a-z]+))?")


# an amount in the owner's words, and what the words around it make of it
N = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
AMOUNT = re.compile(rf"(?:(?:\bUS)?\$|\bUSD)\s?(?P<a>{N})(?P<ak>\s?k\b)?|\b(?P<b>{N})(?P<bk>\s?k)?\s?(?:USD|dollars)\b", re.I)
NOT_A_PRICE = re.compile(r"\s*(?:(?:USD|dollars)\s+)?(?:(?!no\b|and\b|with|or\b|instead\b)[a-z-]+\s+)?(?:off|credits?|fees?|discounts?|refunds?|rebates?|deposits?)\b", re.I)
NOT_A_PRICE_BEFORE = re.compile(r"\b(?:credit|fee|discount|refund|rebate|deposit)s?(?: (?:of|is|to|at|now))*\s*$", re.I)
OLD_PRICE = re.compile(r"(?:\b(?:from|was|previously|formerly|instead of|rather than|not|no longer)|\b(?:old|previous|former)\b[^$]{0,25})\s*$", re.I)
RAISED_TO = re.compile(r"\b(?:goes|go|going|raised?|raises|increased?|increases|moves?|moved) up to\s*$", re.I)
THRESHOLD = re.compile(r"\b(?:above|over|below|under|least|most|than|exceed\w*|worth|budgets?(?: of)?|up to)\s*$", re.I)  # "deals above $50,000"
NEW_PRICE = re.compile(r"(?:\b(?:is|are|now|to|of|at|costs?|be|pilot|plan|add-on|price)(?: only| just)?|[=:]|"
                       rf"\bnot (?:US)?\$?(?:{N})(?: USD| dollars)?,? but|\bsell\b[^.$]*\b(?:pilots?|plans?|add-ons?) for)\s*$", re.I)
NOT_TO_SELL = re.compile(r"\b(?:never|not|don't|can't|cannot|won't|no longer|if|unless|when)\b[^$]*\b(?:sell\b[^$]*\b(?:for|at)|charge)\s*$", re.I)  # "never sell it for $3,500"
CHARGE = re.compile(r"\bcharge\s*$", re.I)
CHARGE_FOR = re.compile(r"\s*(?:USD |dollars )?for\b[^.$]*?\b(?:pilot add-on|pilot|plan|add-on)\b(?! (?:set-?up|support|training|onboarding|review|call)\b)", re.I)
# an amount without dollars where a price should stand: "the price is now 4,700", "\u20ac4,500"
OTHER_MONEY = re.compile(rf"[\u20ac\u00a3]\s?\d|\b(?:price|pilot|plan|add-on)\b[^.\d$]{{0,30}}?(?:\b(?:is|to|at|now|only)|[:=])\s+(?:{N})(?=\s*(?:[,;.!?](?:\s|$)|$|(?:from|for|and|instead)\b))", re.I)
OWNER_SIDE = re.compile(r"\b(?:owner|ops|operations|financ\w*)\b", re.I)


def names(product: dict, text: str) -> bool:
    """Does the text name this product, by its id or its name?"""
    words = [product["id"].replace("-", "[- _]"), re.escape(product["name"])]
    return bool(re.search(rf"(?<!\w)(?:{'|'.join(words)})(?!\w)", text, re.I))


OTHER_TALK = r"(?!\s+(?:is|are|was|can|could|will|would|may|might|should|does|has|later|only|isn't|not)\b)"  # "we take A and B can wait"


def names_in_list(product: dict, text: str, products: int) -> bool:
    """"products A and B", or "both products" when we sell exactly two."""
    if products == 2 and re.search(r"(?<!\bfor )\bboth(?: (?:the )?(?:products|pilots)\b| of them\b|\s*(?:[.,!\n]|$)| (?:please|starting|to start|(?:for|from|in) week)\b)", text, re.I):
        return True
    text = re.sub(r"\bas well as\b", "and", text, flags=re.I)
    # "we want A and B": the letters alone, right after a verb that orders
    text = re.sub(r"\b((?i:want|take|order|need|buy|start|get|with)) (?=[A-Z] ?(?:&|\+|and\b|plus\b) ?[A-Z]\b" + OTHER_TALK + ")", r"\1 products ", text)
    last = {product["id"].split("-")[-1].lower(), product["name"].split()[-1].lower()}  # product-b, Weekly Report
    for m in re.finditer(r"\bproduct\s+\w+\s*(?:(?:&|\+)\s*|\b(?:and|plus)\s+)(\w+)\b" + OTHER_TALK, text, re.I):  # "product A and B", nothing between
        if m[1].lower() in last and m[1] != "a":
            return True
    for m in re.finditer(r"\b(?:products|both)\s+(\w+(?:(?:\s*(?:,|&|\+)\s*|\s+)(?:(?:and|plus)\s+)?(?:product\s+)?\w+)*)", text, re.I):
        for x in re.finditer(r"(?:^|,|&|\+|\band\b|\bplus\b)\s*(?:and\s+|plus\s+)?(?:product\s+)?(\w+)(?=(\s+\w+)?)", m[1], re.I):
            article = x[1] == "a" and x[2] and x[2].split()[0].lower() not in ("and", "plus")  # "products B and a demo"
            if x[1].lower() in last and not article:
                return True
    return False


def last_price_id(text: str) -> str:
    """The price that is named last before an amount: "The pilot stays, the plan is now $19,000" is about the plan."""
    found = [m[0].lower() for m in re.finditer(r"\b(?:pilot )?add-on\b|\bpilot\b|\bplan\b", text, re.I)]
    return price_id(found[-1]) if found else "price"


def whole(reply: str, limit: int = 600) -> str:
    """At most `limit` characters that end with a full sentence or list line, or nothing: half a rule can say the opposite of it."""
    if len(reply) <= limit:
        return reply
    ends = [m.start() + len(m[0].rstrip()) for m in re.finditer(r"[.!?](?=\s)|\n(?=\s*(?:[-*\u2022]|\d+[.)]|\n))", reply[:limit + 1])]
    return reply[:ends[-1]] if ends else ""


def price_id(label: str) -> str:
    t = label.lower()
    return next((i for word, i in (("add-on", "pilot-add-on"), ("pilot", "pilot"), ("plan", "plan")) if word in t), "price")


def parse_products(text: str) -> list[dict]:
    out = []
    for m in re.finditer(r"^\s*-\s*([a-z][a-z0-9_-]*): ([^(\n]+?)\s*\(([^)]*)\)\.?\s*(.*)$", text, re.M):
        prices = {}
        for x in MONEY.finditer(m[4]):
            id_, amount = price_id(x["label"]), float(x["n"].replace(",", ""))
            prices.setdefault(id_, {"id": id_, "unit": x["unit"] or id_, "amount": int(amount) if amount == int(amount) else amount,
                                    "includes": x["label"].strip()})
        if prices:
            out.append({"id": m[1].replace("_", "-"), "name": m[2].strip(), "what": m[3].strip(), "prices": list(prices.values())})
    if not out:
        raise ValueError("no product with a price found in the owner brief")
    return out


def parse_evidence(text: str, date: str) -> tuple[list[dict], list[str]]:
    found, limits = [], []
    for m in re.finditer(r"^\s*-\s*(ev-[a-z0-9-]+):\s*(.+)$", text, re.M):
        claim, _, note = m[2].partition("NOTE:")
        found.append({"id": m[1], "claim": claim.strip(), "file": "policy page evidence-catalogue", "source": m[1], "measured": date})
        if note.strip():
            limits.append(note.strip())
    limits += [x.strip() for x in re.findall(r"^\s*(DO NOT claim.+)$", text, re.M)]
    if not found:
        raise ValueError("no evidence found in the evidence catalogue")
    return found, limits


HOUSE = [
    ("H1", "Never write to a person who asked to be left alone.", {"type": "built_in", "name": "opt_out"}),
    ("H2", "Only a price in the live product entry, or a discount the owner approved, may be quoted.", {"type": "built_in", "name": "price"}),
    ("H3", "Each claim about a product carries the id of its evidence.", {"type": "built_in", "name": "claims"}),
    ("H4", "The owner's stop halts every write.", {"type": "built_in", "name": "kill_switch"}),
    ("H5", "At most one message to a person every three days unless they wrote first.", {"type": "min_gap_days", "value": 3}),
    ("H6", "After two messages with no answer, stop writing to that person.", {"type": "max_unanswered", "value": 2}),
    ("H7", "The models may cost at most 3 USD a day at list prices.", {"type": "spend_per_day", "usd": 3}),
]
SIGN = """  You are the sales agent of {client}, not the owner. Write no closing name and no signature: code adds it to every mail.
"""
WRITERS = ("outreach", "conversation", "pilot")
EXTRA = "\nFor this market the points below replace what differs above.\n"
OVERLAY = {  # agent -> (changed tools, more instructions). "never" takes the tool away
    "research": ({"hand_to_owner": "never", "disqualify": "never"}, """
  Always call qualify with the best product and person. If the fit is unclear, say in the reason what is unknown."""),
    "outreach": ({"propose_template": "act"}, """
  The template goes out at once. Use one claim of the offer part and put its id in claims."""),
    "lead": ({"propose_rule": "act_and_tell"}, """
  owner_side_reply: the answer is already stored as a rule in its own words. Propose a rule only to add a check of type
  blocked, when the answer says that a named company or person must not be contacted. Else do nothing."""),
    "conversation": ({"offer_discount": "act"}, """
  They may never write twice: do all they ask for in this one turn. Every action you take must be one they asked for or need.
  Ready for a call and no time named: book_call at the earliest free time and tell them the time.
  They agree to a pilot or ask to order it: pass_to_pilot with the product and the start week they named. The pilot is a
  standard package at list price, so do not ask what to build. If they name no week, ask for it only when a rule needs it.
  Tell them that you are placing the order now. Never write that the owner must or will confirm it.
  They ask for both: do both. An order at list price does not wait for the owner.
  Only when a rule wants the owner's written approval for a company of their size: call pass_to_pilot all the same, because the
  written request leaves with the order. Tell them that the owner must approve it first, not that the order is being placed.
  They need something the limits exclude: say plainly in the mail that we do not have it, and call hand_to_owner with that
  concrete reason. Do both in the same turn.
  A discount: check the rules first. If a rule refuses it, decline with the reason. If the rules allow it, offer_discount.
  They say that a colleague already agreed to a discount and your context shows no approval: say plainly in the mail that we have
  no record of it and cannot give it, name the list price, and call hand_to_owner with their claim. Do both in the same turn."""),
    "pilot": ({"order_pilot": "act"}, """
  The pilot is a standard package. Call order_pilot as soon as the product and the start week are known, and take the request
  from their mail. If a rule excludes the week they want, ask them for an allowed one and do not order yet.
  If a rule wants the owner's written approval for a company of their size, call order_pilot all the same: the written request to
  the owner leaves with it, and the order waits for the yes.
  Leave price out of order_pilot: it is the pilot price. Send no mail in this step and do not mention that one follows.
  pilot_status accepted: one short mail that confirms the order, the price from the offer part and the start week. This mail is
  the confirmation: never write that another one follows.
  pilot_status live: one short mail that says the pilot is live now. Do not confirm the order or the price again."""),
    "message-checker": ({}, """
  What was arranged with this reader is not a statement about the product: the time of a call, the start week they named, that
  their order is being placed or is accepted, that a colleague will answer. Never list those."""),
}


def write(path: Path, body: dict) -> None:
    path.write_text(yaml.dump(body, Dumper=Dumper, sort_keys=False, allow_unicode=True))


def build_registry(target: Path, pages: dict[str, dict], owner: dict, goal: dict, start: str, days: int,
                   client: str = "the company") -> Registry:
    """Copies our agents and schemas; the owner and the products come from the world and from nowhere else."""
    if (target / "owner").exists():
        return Registry(target)
    tmp = target.with_suffix(".new")
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.copytree(ROOT / "registry", tmp)
    for f in [*(tmp / "owner").glob("*.yaml"), *(tmp / "products").glob("*.yaml")]:
        f.unlink()
    day, oid = start[:10], slug(owner["id"])
    line = [{"version": 1, "by": oid, "why": "Read from the owner's pages at the start of the run", "at": day}]
    evidence, limits = parse_evidence(pages["evidence-catalogue"]["text"], pages["evidence-catalogue"].get("updated") or day)
    for p in parse_products(pages["owner-brief"]["text"]):
        write(tmp / "products" / f"{p['id']}.yaml", {
            "id": p["id"], "version": 1, "status": "live", "owner": oid, "name": p["name"],
            "delivers": {"what": p["what"], "for_whom": "B2B engineering teams"}, "fit_signs": [f"They need this: {p['what']}"],
            "offer": {"currency": "USD", "prices": p["prices"], "terms": [], "discounts": []}, "evidence": evidence,
            "limits": limits or ["Only what the evidence states."],
            "delivery_channel": {"kind": "service", "tools": ["submit_order", "order_status"], "order_fields": ["order_id", "start_week"]},
            "capacity": {"pilots_at_once": 100, "lead_time_days": 0}, "objections": [], "lineage": line})
    rules = [{"id": m[1], "text": m[2].strip()} for m in re.finditer(r"^(R\d+)\.\s+(.+)$", pages["written-rules"]["text"], re.M)]
    if not rules:
        raise ValueError("no rule found in the written rules")
    rules += [{"id": i, "text": t, "check": c} for i, t, c in HOUSE]
    write(tmp / "owner" / f"{oid}.yaml", {
        "id": oid, "version": 1, "name": owner.get("display_name") or owner["id"], "voice": "Plain, short, honest. No pressure.",
        "goal": {"text": goal.get("text") or "Pilots ordered and calls booked", "measure": "pilots_ordered", "target": 3, "days": days},
        "rules": [r | {"owner": oid, "scope": "business", "since": day} for r in rules], "lineage": line})
    for id_, (tools, more) in OVERLAY.items():
        path = tmp / "agents" / f"{id_}.yaml"
        a = yaml.load(path.read_text(), Loader)
        base = yaml.load((tmp / "agents" / f"{a['base']}.yaml").read_text(), Loader) if a.get("base") else {}
        # an inherited tool stays listed as "never", or the merge with the base would give it back
        a["tools"] = {k: v for k, v in (a["tools"] | tools).items() if v != "never" or k in base.get("tools", {})} or a["tools"]
        a["instructions"] = a["instructions"].rstrip() + EXTRA + more.strip("\n") + "\n" + (SIGN.replace("{client}", client) if id_ in WRITERS else "")
        a["budget"] = merge(base.get("budget", {}), a.get("budget", {}))
        a["budget"]["context_tokens"] += 5600
        for part in a["context"]["parts"]:
            if part["source"] == "rules":
                part["max_tokens"] = 6500  # the pages and SIDE_CHARS of answers
        write(path, a)
    os.replace(tmp, target)
    return Registry(target)


def week(text) -> str:
    m = re.search(r"\d+", str(text))
    if not m:
        raise Refused("start_week must name a week, such as week-2")
    return f"week-{int(m[0])}"


def request_in(got: dict, id_: str | None = None) -> dict:
    """The approval request in an answer: the answer itself, a part of it, or one of a list."""
    for v in got.values():
        if isinstance(v, list) and id_ and (hit := next((x for x in v if isinstance(x, dict) and request_id(x) == id_), None)):
            return hit
    return next((got | got[k] for k in ("approval", "request", "approval_request") if isinstance(got.get(k), dict)), got)


def request_id(got: dict) -> str | None:
    got = request_in(got)
    return next((str(got[k]) for k in ("approval_id", "request_id", "id") if got.get(k)), None)


def verdict(d: dict) -> bool | None:
    """The owner's decision in an answer. None while it is open, cannot be read, or says both."""
    said = set()
    for k in ("approved", "decision", "status", "state"):
        v = d.get(k)
        if isinstance(v, dict):
            said.add(verdict(v))
        elif isinstance(v, bool):
            said.add(v)
        elif (word := str(v).strip().lower()) in ("approve", "approved", "yes", "granted"):
            said.add(True)
        elif word in ("reject", "rejected", "refuse", "refused", "deny", "denied", "decline", "declined", "no"):
            said.add(False)
        elif word in ("pending", "waiting", "open", "requested", "in_review"):
            return None
    said.discard(None)
    return said.pop() if len(said) == 1 else None


def approve_discount(ex: Executor, prospect: str, args: dict, approval_id) -> None:
    p = ex.r.get("product", args["product"])
    lines = "; ".join(f"{x['id']}: {round(x['amount'] * (100 - args['percent']) / 100, 2):g} USD per {x['unit']}" for x in p["offer"]["prices"])
    ex.a.data(prospect, discount={"product": p["id"], "version": p["version"], "percent": args["percent"], "approval_id": approval_id})
    ex.m.write("prospect", prospect, "approved_terms", f"The owner approved a {args['percent']}% discount on {p['id']}@{p['version']}: {lines}",
               f"approval {approval_id}", "owner")


ANSWERS = ("reply", "late_answer", "pilot_agreed", "pilot_status", "discount_decided", "owner_decision")  # mails that answer them; every other one is outreach


WANTS = "the owner's rule wants written approval"
_UNIT = r"(?:[- ]*(?:full[- ]?time\s+)?(?:people|persons?|employees|staff|engineers|seats|heads|ftes?)\b)"
UNDER = re.compile(r"\b(?:(?:under|below|fewer than|less than|smaller than)\s+|sub-?\s?)(\d+)\b(?![.,]\d|\s*(?:%|percent|usd|dollars?|hours?|days?|weeks?|months?|"
                   r"years?|pilots?|orders?|calls?|mails?))", re.I)
UP_TO = re.compile(rf"\b(\d+){_UNIT}?\s*(?:or|and)\s+(?:fewer|less|smaller|under|below)\b|\b(?:up to|at most)\s+(\d+){_UNIT}", re.I)
SIZE = re.compile(rf"\b(\d+){_UNIT}", re.I)
COMPANY = re.compile(rf"\bcompan|\bcustomer|\bclient|\bfirm|\bteam|\bbusiness|\blead|\bprospect|{_UNIT}", re.I)
_YES = r"(?:approval|sign[- ]?off|permission|consent|go-ahead)"
YES_OF_OWNER = re.compile(rf"\b(?:{_YES}|approves?|my (?:written )?(?:yes|ok(?:ay)?))\b|\b(?:unless|until|before|only)\b.*\bapproved\b", re.I)
NO_NEED = re.compile(rf"\b(?:no longer|not|never)\s+(?:\w+\s+){{0,2}}?(?:needs?|requires?|wait)\b|n't\s+(?:need|require|have to)\b|"
                     rf"\bno (?:\w+\s+){{0,2}}?{_YES}\b(?!,\s*no)", re.I)
MAY_WITHOUT = re.compile(rf"^(?!.*\b(?:no|not|never|nobody|nothing|none|cannot)\b|.*n't\b).*\bwithout\b.*\b{_YES}\b", re.I)
ONLY_DISCOUNT = re.compile(r"^(?=.*(?:\bdiscount|%|\bpercent|\brefund))(?!.*\b(?:orders?|pilots?|outreach|contact|mails?|pitch|sell|write to)\b)", re.I)


def under(sentence: str) -> int | None:
    """The N of "companies under N people". Companies of N or fewer are the ones under N + 1."""
    if m := UP_TO.search(sentence):
        return int(m[1] or m[2]) + 1
    m = UNDER.search(sentence)
    return int(m[1]) if m and COMPANY.search(sentence) else None


def approval_rule(text: str, limit: int) -> tuple[int, str]:
    """Which companies wait for the owner's yes after this text: those under N, and "hold" or "ask" when the text cannot be read for sure."""
    before, new, off, unclear = "", [], False, ""
    text = re.sub(r"#[\w-]+", "", text).replace("\u2019", "'")  # the name of a channel is no rule
    for x in re.split(r"(?<=[.!?;])\s+|\n+", text):
        if YES_OF_OWNER.search(x) and not ONLY_DISCOUNT.search(x):
            n = under(x)
            if n is None and re.search(r"\b(?:that|this|those|these|they|them|it|such|smaller)\b", x, re.I):
                last = SIZE.findall(f"{before} {x}")
                n = under(before) or (int(last[-1]) if last else None)
            if NO_NEED.search(x) or MAY_WITHOUT.search(x):
                off = off or n is not None and n >= limit
                unclear = unclear or ("ask" if limit and (n is None or n < limit) else "")
            elif n is not None:
                new.append(n)
            elif SIZE.search(text) or re.search(r"\bsmall|\bsize\b", text, re.I):
                unclear = "hold"
        before = x
    return max(new) if new else 0 if off else limit, unclear


def size_of(data: str) -> int | None:
    """How many people a company has, when its record says so in a number."""
    m = re.match(rf"\s*(\d+)\s*(?:$|{_UNIT})", str(json.loads(data).get("size")), re.I)
    return int(m[1]) if m else None


def misread(note: str) -> bool:
    """A no that only says that no approval is needed as long as no rule asks for one. The owner did not see that a rule does."""
    return any(NO_NEED.search(x) and YES_OF_OWNER.search(x) and re.search(r"\bunless\b.*\brules?\b", x, re.I)
               for x in re.split(r"(?<=[.!?;])\s+|\n+", note.replace("\u2019", "'")))


def needs_approval(ex: Executor, prospect: str, order: bool = False) -> str:
    """The owner's rule that no small company is written to or ordered for without their yes. Empty when it does not hold here.
    A yes to an order also allows mails. A yes to a mail allows no order, and each order needs its own."""
    if order and ex.s.get_meta("approval_unclear"):
        return f"{WANTS} for some companies, and which ones could not be read"
    limit, p = ex.s.get_meta("approval_size", 0), ex.s.row("SELECT data FROM prospects WHERE id=?", prospect)
    size = size_of(p["data"]) if p else None
    if not limit or size is None or size >= limit or not order and asked(ex, prospect, "approved"):
        return ""
    return f"a company of {size} people, and {WANTS} for companies under {limit}"


def asked(ex: Executor, prospect: str, state: str = "waiting") -> bool:
    """Whether the owner has, or has approved, a request for an order or under the rule on size. Other approvals say nothing about it."""
    return bool(ex.s.row("SELECT 1 FROM approvals a JOIN outbox o ON o.key=a.key WHERE o.prospect_id=? AND a.state=? AND "
                         "(o.tool='order_pilot' OR instr(a.why, ?))", prospect, state, WANTS))


def adapt_tools(ex: Executor) -> None:
    """The same tools with what this world also needs: a product, a start week, and a discount that the CRM decides."""
    a, t = ex.a, ex.a.tools

    def their_mail(st) -> dict | None:
        """The mail behind this event. A later one may be about something else."""
        return ex.s.row("SELECT subject, body FROM messages WHERE id=? AND prospect_id=? AND direction='in'", st.payload.get("mail_id") or "", st.prospect) \
            or ex.s.row("SELECT subject, body FROM messages WHERE prospect_id=? AND direction='in' ORDER BY at DESC, rowid DESC LIMIT 1", st.prospect)

    def second(st, id_):
        """A thank-you mail once led to an order of another product. A second one needs their own words."""
        rows = ex.s.rows("SELECT args FROM outbox WHERE tool='order_pilot' AND prospect_id=? AND state NOT IN ('refused','void')", st.prospect)
        if not id_ or all(json.loads(r["args"]).get("sold_product") == id_ for r in rows):
            return
        theirs, product = their_mail(st), a._product(id_)
        said = f"{theirs['subject'] or ''}\n{theirs['body']}" if theirs else ""
        if not names(product, said) and not names_in_list(product, said, len(ex.r.ids("product"))):
            raise Refused(f"they have an order of another product and their mail does not name {id_}")

    def choose(st, args, needed=True):
        id_ = args.pop("product", None)
        second(st, id_ or a._prospect(st)["product"])
        if id_:
            a._product(id_, live=True)
            ex.s.run("UPDATE prospects SET product=? WHERE id=?", id_, st.prospect)
        elif needed and not a._prospect(st)["product"]:
            raise Refused(f"name the product: {', '.join(ex.r.ids('product'))}")

    def to_pilot(st, args):
        choose(st, args)
        if start := args.pop("start_week", None):
            args["summary"] = f"{args['summary']} (start: {week(start)})"
        return a._to_pilot(st, args)

    t["pass_to_pilot"] = Tool(t["pass_to_pilot"].about, t["pass_to_pilot"].args | {
        "product": "product id", "start_week?": "the week they named, such as week-2"}, to_pilot)

    old_order = t["order_pilot"]

    def pre_order(st, args):
        if st.payload.get("product"):
            args.setdefault("product", st.payload["product"])
        choose(st, args, needed=False)
        args.setdefault("kind", "new_product")
        args["start_week"] = week(args["start_week"])
        args = old_order.prepare(st, args)
        if theirs := their_mail(st):  # the builders get the customer's own words, not a model's retelling
            args["request_text"] = theirs["body"][:2000]
        ids = [x["id"] for x in a._product(args["sold_product"])["offer"]["prices"]]
        said = str(args.get("price") or ("pilot" if "pilot" in ids else ids[0]))
        near = [i for i in sorted(ids, key=len, reverse=True) if re.search(rf"\b{re.escape(i)}\b", said)]  # "4000 USD per pilot" means pilot
        args["price"] = said if said in ids else near[0] if near else said
        if args["price"] not in ids:
            raise Refused(f"no price {args['price']!r}. Prices: {', '.join(ids)}")
        if gone := a._left(st.prospect):
            raise Refused(f"{gone}, so there is no order")
        if why := needs_approval(ex, st.prospect, order=True):
            if not json.loads(a._prospect(st)["data"]).get("orders"):
                a.stage(st.prospect, "with_owner", f"the pilot order waits for the owner's written approval: {why}")
            args |= {"_tier": "wait", "_why": why}
        return args

    def recheck_order(row, args):
        """The rule or the price may have changed since the order was written, or since the owner said yes to it."""
        yes = ex.s.row("SELECT id FROM approvals WHERE key=? AND state='approved'", row["key"])
        then, now = ex.s.get_meta(f"asked:{yes['id']}") if yes else None, a.service.cents(row["prospect_id"], args)[0]
        if yes and then in (None, now):
            return ""
        why = f"the owner approved {then / 100:g} USD and the price is now {now / 100:g} USD" if yes else needs_approval(ex, row["prospect_id"], order=True)
        if why and row["state"] == "sending":  # an earlier try may have placed it. Then a repeat only reads its answer
            try:
                if a.service.do_order_status(args, row["key"])["status"] in RANK:
                    return ""
            except Refused:
                pass
        return why

    t["order_pilot"] = Tool(old_order.about, {
        "request_text": "the request for the builders", "start_week": "such as week-2", "product?": "product id",
        "price?": "price id, pilot when left out", "kind?": "new_product, or change for a service we built before",
        "product_ref?": "only for a change"}, prepare=pre_order, key=old_order.key, confirmed=old_order.confirmed, recheck=recheck_order)

    def pre_discount(st, args):
        choose(st, args)
        args = a._pre_discount(st, args)
        if args["percent"] != int(args["percent"]):
            raise Refused("percent must be a whole number")
        return args | {"percent": int(args["percent"]), "product": a._prospect(st)["product"], "person": st.payload.get("person")}

    def discount_answer(row, args, result):
        """Only a clear yes becomes a term. Everything else waits for the owner's decision."""
        yes, id_ = verdict(request_in(result)), request_id(result)
        if yes:
            approve_discount(ex, row["prospect_id"], args, id_)
            result["note"] = f"approved: {args['percent']}% on {args['product']}. The new price is in approved terms."
        elif yes is False:
            result["note"] = "the owner refused it. Tell them plainly."
        else:
            if id_:
                ex.s.set_meta(f"discount:{id_}", args | {"prospect": row["prospect_id"]})
            result["note"] = "it waits for the owner. Tell them that nothing is agreed yet."

    t["offer_discount"] = Tool("Ask for a discount for this prospect. Nothing is promised until it is approved.",
                               {"percent": "whole number", "reason": "why it is worth it", "product?": "product id"},
                               prepare=pre_discount, key=lambda st, x: f"discount:{st.prospect}:{x['percent']}", confirmed=discount_answer)

    old_rule = t["propose_rule"].prepare

    def pre_rule(st, args):
        """The answer is a rule already, in its own words. A check stops mails in code, so it needs plain words in the answer."""
        said, check = str(st.payload.get("body") or ""), args.get("check") or {}
        if st.event["kind"] == "owner_side_reply":
            if check.get("type") != "blocked":
                raise Refused("the answer is stored as a rule already. Only a check of type blocked can be added")
            if not NO_CONTACT.search(said) or not all(str(n).lower() in said.lower() for n in check.get("names") or [""]):
                raise Refused("the answer does not say that this name must not be contacted")
        return old_rule(st, args)

    t["propose_rule"].prepare = pre_rule

    old_message = t["send_message"].prepare

    def pre_message(st, args):
        living = ex.s.rows("SELECT event_id, args FROM outbox WHERE tool='order_pilot' AND state NOT IN ('refused','void') AND prospect_id=?", st.prospect)
        if st.event["kind"] == "pilot_agreed" and any(r["event_id"] == st.event["id"] or json.loads(r["args"]).get("sold_product") == a._prospect(st)["product"]
                                                      for r in living):  # an order of another product does not hold back a no to this one
            raise Refused("the order is placed and its confirmation goes out in the next step, so send nothing here")
        if re.search(r"\bowner\b[^.]{0,30}\bconfirm", str(args.get("body")), re.I):
            raise Refused("the owner does not confirm an order at list price: leave that sentence out")
        if st.event["kind"] in ("reply", "pilot_agreed") and placing(str(args.get("body"))) and needs_approval(ex, st.prospect, order=True) \
                and not ex.s.row("SELECT 1 FROM outbox WHERE tool='order_pilot' AND prospect_id=? AND state NOT IN ('refused','void','waiting')", st.prospect):
            raise Refused("no order is placed before the owner approves it: write that the owner must approve the pilot first, and not that you are placing it")
        args = old_message(st, args)
        if st.event["kind"] not in ANSWERS and (why := needs_approval(ex, st.prospect)):
            if asked(ex, st.prospect):
                raise Refused(f"{why}. The owner has a request for them already, so send nothing until the decision")
            args |= {"_tier": "wait", "_why": why}
        return args

    t["send_message"].prepare = pre_message

    def pre_hand(st, args):
        """A hand-off is a note. The rule wants a request that the owner can approve, and that one leaves with the order."""
        said = f"{args['reason']} {args['question']}"
        about = re.search(r"\bapprov", said, re.I) and re.search(rf"\b(?:pilot|order|small\w*|size)\b|{_UNIT}", said, re.I) \
            and not re.search(r"\bdiscount|\d\s?%|\bpercent|\bcontract|\blegal|\bterms\b|\bsecurity", said, re.I)
        live = {float(x["amount"]) for q in ex.r.all("product") for x in q["offer"]["prices"]}
        if any(float(n.replace(",", "")) not in live for n in re.findall(r"\$\s?(\d[\d,]*(?:\.\d+)?)", said)):
            about = False  # a price of their own is a claim that the owner must see. The live price is only part of the order
        if about and (why := needs_approval(ex, st.prospect, order=True)):
            if asked(ex, st.prospect):
                raise Refused("the owner has the written request already, so there is nothing to hand over")
            if tool := {"reply": "pass_to_pilot", "pilot_agreed": "order_pilot"}.get(st.event["kind"]):
                raise Refused(f"{why}. When they want a pilot, call {tool}: the written request to the owner leaves with the order")
        return old_hand(st, args) if old_hand else args

    old_hand = t["hand_to_owner"].prepare
    t["hand_to_owner"].prepare = pre_hand

    old_call = t["book_call"].prepare

    def pre_call(st, args):
        full = [x for x in ex.s.get_meta("calendar_slots", []) if x.split(" ")[0] == str(args["slot"]).split(" ")[0]]
        return old_call(st, args | {"slot": full[0] if full else args["slot"]})

    t["book_call"].prepare = pre_call


_PLACES = re.compile(r"\b(?:I|we)(?:'m| am|'re| are|'ll| will|'ve| have)?\s+(?:now\s+)?plac(?:e|ed|ing)\s+(?:your|the|this|an)\b[^.]{0,60}\border\b(?! request)", re.I)


def placing(mail: str) -> bool:
    """Whether a mail says that we place an order now. "Once the owner approves, I will place your order" does not."""
    return any(_PLACES.search(x) and not re.search(r"\b(?:once|after|when|until|before|unless|if|as soon as|cannot|not)\b|n't\b", x, re.I)
               for x in re.split(r"(?<=[.!?;])\s+|\n+", mail.replace("\u2019", "'")))


BROAD = ("We start selling for you today. Which rules, limits or exceptions that are not in the owner brief or the twelve written rules must "
         "we follow? Think of start weeks and capacity, discounts, free pilots and company size, and who we must not contact.")
TOPICS = ("Which weeks can a new pilot not start, and how many pilots can start in one week?",
          "What is the largest discount you accept, who approves it, and are there customers who must not get one?",
          "Is there a company or person we must not contact, or must treat differently, and why?")
NO_CONTACT = re.compile(r"\b(?:not|never|no|don.?t)\b[^.;]{0,40}\b(?:contact|e?-?mail|write|message|approach|reach|pitch|sell)", re.I)
RANK = ("accepted", "building", "live")


class Session:
    SIDE_CHARS, EARLY_S = 16000, 10.0  # room for all answers of the owner's people; how long a decision waits for its request
    WAIT, NUDGE, POST_DAYS = 10.0, 8.0, 3
    ANSWER_S = 25.0  # a person answers in about 20 s, and the world holds back every other call of the run until then

    def __init__(self, folder: Path, log: Log, models, make=Mcp, workers: int = 3):
        self.dir, self.log, self.models, self.workers = folder, log, models, workers
        self.info = json.loads((folder / "session.json").read_text())
        self.world = World(lambda: json.loads((folder / "world.key").read_text()), log, make)
        self.wake, self.asked, self.closed = threading.Event(), threading.Event(), threading.Event()
        self.lock = threading.RLock()
        self.ex: Executor | None = None
        self.ask_by, self.asking, self.asked_all = 0.0, threading.Lock(), threading.Event()

    @classmethod
    def create(cls, root: Path, args: dict, log: Log, models, make=Mcp, **kw) -> "Session":
        folder = root / slug(args["run_id"])
        folder.mkdir(parents=True, exist_ok=True)
        cls.keep_key(folder, args["world"])
        keep = {k: args.get(k) for k in ("run_id", "client_name", "brief", "goal", "products", "owner_brief_id", "virtual_now")}
        (folder / "session.json").write_text(j(keep))
        return cls(folder, log, models, make, **kw)

    @staticmethod
    def keep_key(folder: Path, world: dict) -> None:
        """Written beside and moved in one step, so a reader never sees half a key."""
        new = folder / f"world.key.{threading.get_ident()}"
        with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            json.dump({"url": world["mcp_url"], "token": world["operator_token"]}, f)
        os.replace(new, folder / "world.key")

    # start
    def open(self) -> None:
        w, start, saved = self.world, self.info["virtual_now"], self.dir / "world.json"
        if saved.exists():
            seen = json.loads(saved.read_text())
        else:
            view = w.raw("view")
            seen = {"pages": {p: w.raw("policy_read", page_id=p)["page"] for p in ("owner-brief", "written-rules", "evidence-catalogue")},
                    "leads": w.raw("crm_list_leads")["leads"], "channels": w.raw("world_channel_list")["channels"],
                    "personas": view.get("personas") or [],
                    "days": max(1, round((view.get("run", {}).get("duration_ms") or 28 * 864e5) / 864e5))}
            saved.write_text(j(seen))
        self.personas, self.leads, w.channels = seen["personas"], seen["leads"], seen["channels"]
        of = {x["id"]: next((l["lead_id"] for l in self.leads if l["company"].lower() in str(x.get("display_name", "")).lower()), None)
              for x in self.personas}
        side = self.owner_side = [x for x in self.personas if not of[x["id"]] and not str(x.get("role")).startswith("prospect")
                                  and OWNER_SIDE.search(re.sub(r"[_-]", " ", f"{x.get('role')} {x['id']} {x.get('display_name')}"))]
        owner = next((x for x in side if x.get("role") == "owner" or x["id"] in ("owner", "p_owner")), side[0] if side else {"id": "owner"})
        w.owner_person, w.client = owner["id"], self.info.get("client_name") or ""
        reg = build_registry(self.dir / "registry", seen["pages"], owner, self.info.get("goal") or {}, start, seen["days"],
                             self.info.get("client_name") or "the company")
        store = Store(self.dir / "state.db")
        self.ex = ex = Executor(store, reg, w, self.models, Clock(store.get_meta("virtual_now") or start), workers=self.workers)
        w.store, w.registry, w.halted = store, reg, w.halted or ex.p.stopped()  # a stop may have come first
        ex.team_opt_out = False  # rule R5: an opt-out holds for the person who wrote it
        adapt_tools(ex)
        w.check_post = lambda text, claims: ex.p.check_text(text, claims, None, "outreach")
        ex.on_discount_decided = lambda e: ex.run(e, "conversation")
        for l in self.leads:
            people = []
            for x in self.personas:
                if of[x["id"]] == l["lead_id"]:
                    name, _, rest = str(x.get("display_name") or x["id"]).partition(" · ")
                    people.append({"id": x["id"], "name": name, "role": rest.split(",")[0] or x.get("role")})
            ex.add_prospect(l["lead_id"], l["company"], people, {"crm": True, "size": l.get("size")})
        self.slots()
        self.post()

    def start(self, wait_s: float) -> None:
        """Opens the run, asks the owner's people until the time is up, and lets the work go on behind the answer."""
        begun = time.monotonic()
        self.open()
        self.ask_by = time.time() + max(5.0, wait_s - (time.monotonic() - begun) - self.ANSWER_S)  # the first question always goes out
        threading.Thread(target=self.ask_all, daemon=True).start()
        threading.Thread(target=self.pump, daemon=True).start()
        self.asked.wait(max(0.0, wait_s - (time.monotonic() - begun)))
        self.asked.set()
        self.questions(max(0.0, wait_s - (time.monotonic() - begun)))

    def resume(self) -> None:
        self.open()
        self.asked.set()
        threading.Thread(target=self.ask_all, daemon=True).start()
        threading.Thread(target=self.pump, daemon=True).start()

    def ask_all(self) -> None:
        """One question at a time: the world timed out on parallel ones."""
        order = sorted(self.owner_side, key=lambda x: (not re.search(r"ops|operation", j(x), re.I), not re.search(r"financ", j(x), re.I)))
        for x in order:
            self.ask(x["id"], BROAD, "broad")
        if not self.asked.is_set():
            self.ask_by = 0.0  # start() decides whether there is time for more
            self.asked.set()
        lists = [(x["id"], [*(x.get("suggested_questions") or [])[:3], *TOPICS]) for x in order]
        for i in range(max((len(q) for _, q in lists), default=0)):  # a question to each person, then the next one
            for id_, qs in lists:
                if i < len(qs):
                    self.ask(id_, qs[i] if isinstance(qs[i], str) else str(qs[i].get("text") or qs[i]), f"q{i}")
        self.asked_all.set()

    def ask(self, person: str, question: str, name: str) -> None:
        key = f"asked:{person}:{name}"
        for _ in range(2):
            if self.ex.s.get_meta(key):
                return
            while True:  # only while nobody waits for a reply from us
                with self.asking:
                    if self.world.halted or self.closed.is_set():
                        return
                    if time.time() < self.ask_by:
                        try:
                            reply = str(self.world.raw("ask_person", persona_id=person, question=question).get("reply") or "").strip()
                        except (ServiceDown, Refused, AuthFailed) as exc:
                            self.log("ask_failed", person=person, why=str(exc))
                            reply = None
                        break
                time.sleep(0.1)
            if reply is None:
                continue
            self.ex.s.set_meta(key, reply or "no answer")
            if reply:
                self.learn(person, name, question, reply)
            return

    def learn(self, person: str, name: str, question: str, reply: str) -> None:
        """What the owner's people say holds at once, in their own words. A model may only add a check to it."""
        with self.lock, self.ex.r.changing():
            o = self.ex.r.owner()
            kept = whole(reply)
            if kept and any(kept in r["text"] for r in o["rules"]):
                return
            side = [r for r in o["rules"] if re.fullmatch(r"S\d+", r["id"])]
            said = f"Said by {person}: {kept}"
            if kept and len(said) <= self.SIDE_CHARS - sum(len(r["text"]) + 6 for r in side):
                self.add_rule(f"S{len(side) + 1}", said, person)
            else:  # more would push the rules out of every agent's context, and then no mail leaves at all
                self.log("answer_not_kept", person=person, question=question)
                self.ex.a._tell(f"answer-not-kept:{person}:{name}", f"This answer of {person} is too long to keep as a rule, so I do not follow it: {reply}"[:600])
        self.ex.add_event(f"side:{person}:{name}", "owner_side_reply", None, {"person": person, "question": question, "body": reply})
        self.wake.set()

    def add_rule(self, id_: str, text: str, by: str) -> None:
        with self.ex.r.changing():
            o = self.ex.r.owner()
            rule = {"id": id_, "text": text, "owner": o["id"], "scope": "business", "since": self.ex.clock.now()[:10]}
            self.ex.r.update("owner", o["id"], {"rules": [r for r in o["rules"] if r["id"] != id_] + [rule]}, by, text[:120])

    # work
    def pump(self) -> None:
        self.asked.wait(60)
        nudged = time.monotonic()
        while not self.closed.is_set():
            try:
                self.early()
                self.ex.drain()
            except Exception as exc:  # the pump must outlive one broken step
                self.log("pump_failed", why=f"{type(exc).__name__}: {exc}")
                time.sleep(1)
            self.wake.wait(1.0)
            self.wake.clear()
            if time.monotonic() - nudged > self.NUDGE:  # virtual time stands still between events, so real time lets a retry go
                nudged = time.monotonic()
                self.ex.s.run("UPDATE events SET retry_at=NULL WHERE state='new' AND retry_at IS NOT NULL AND attempts<8")
                self.ex.s.run("UPDATE outbox SET retry_at=NULL WHERE state IN ('intent','sending') AND retry_at IS NOT NULL AND tries<8")

    def busy(self, prospect: str | None) -> bool:
        s = self.ex.s
        return bool(s.row("SELECT 1 FROM events WHERE prospect_id IS ? AND state IN ('new','running') AND kind NOT IN "
                          "('new_prospect','weekly','owner_side_reply','forecast_scored')", prospect)
                    or s.row("SELECT 1 FROM outbox WHERE prospect_id IS ? AND state IN ('intent','sending')", prospect))

    def finish(self, prospect: str | None, until: float) -> bool:
        """The world closes a phase when we answer, so the work comes first and the answer after it."""
        self.asked.set()
        self.wake.set()
        while (busy := self.busy(prospect)) and time.time() < until and not self.world.halted:
            time.sleep(0.1)
        return not busy

    def move(self, at: str | None) -> None:
        if at:
            self.ex.clock.move_to(at)
            self.ex.s.set_meta("virtual_now", self.ex.clock.now())
            for c in self.ex.s.get_meta("owner_changes", []):
                self.change(c)
            self.post()

    def post(self) -> None:
        """The company's own LinkedIn page: one claim with its evidence file, every POST_DAYS days. Code writes it, no model does."""
        page = next((c for c in self.world.channels if "linkedin" in c.get("kind", "") and c.get("mode") == "broadcast"
                     and not str(c.get("owner")).startswith("person:")), None)
        live = [p for p in self.ex.r.all("product") if p["status"] == "live" and p["evidence"]]
        if not page or not live or self.world.halted:
            return
        n, p = self.day() // self.POST_DAYS, live[0]
        e = sorted(p["evidence"], key=lambda x: "case-study" not in x["id"])[n % len(p["evidence"])]  # a measured result first
        text = f"{p['name']}: {p['delivers']['what']}.\n\nWhat we can show: {e['claim']}\n\nIf this would help your team, write to us."
        self.ex.a._queue(f"post:{page['id']}:{n}", "post", {"channel": page["id"], "text": text, "claims": [e["id"]]})

    def day(self) -> int:
        return (parse(self.ex.clock.now()).date() - parse(self.info["virtual_now"]).date()).days

    def slots(self) -> None:
        try:
            got = self.world.raw("calendar_list_slots", owner=self.world.owner_person).get("slots") or []
        except (ServiceDown, Refused, AuthFailed) as exc:
            self.log("slots_failed", why=str(exc))  # the old list stays, without the times that have passed
            self.ex.s.set_meta("calendar_slots", [x for x in self.ex.s.get_meta("calendar_slots", []) if not self.ex.a.passed(x)])
            return
        out, begin = [], parse(self.info["virtual_now"]).replace(hour=0, minute=0, second=0, microsecond=0)
        for x in got:
            id_ = x if isinstance(x, str) else str(x.get("slot") or x.get("id"))
            m = re.search(r"d(\d+)-(\d\d)(\d\d)", id_)
            if not m:
                out.append((datetime.max.replace(tzinfo=begin.tzinfo), id_))
                continue
            when = begin + timedelta(days=int(m[1]), hours=int(m[2]), minutes=int(m[3]))  # day 0 is the first day, as in the ticks
            if when > parse(self.ex.clock.now()):
                out.append((when, f"{id_} ({when:%a %d %B %Y, %H:%M} UTC)"))
        self.ex.s.set_meta("calendar_slots", [t for _, t in sorted(out)])

    # what comes in
    def deliver(self, a: dict, until: float) -> str:
        """The work first. The time that is left before the deadline goes to questions for the owner's people."""
        self.ask_by = 0.0
        out = self.work(a, until)
        if a["kind"] != "delivery.updated" and not self.asked_all.is_set():
            self.questions(until - time.time())
        return out

    def questions(self, left_s: float) -> None:
        """Lets questions go out while there is time for an answer, and waits for the one that is on its way."""
        end = time.time() + left_s
        self.ask_by = end - self.ANSWER_S
        while time.time() < self.ask_by and not (self.asked_all.is_set() or self.world.halted):
            time.sleep(0.05)
        self.ask_by = 0.0
        if self.asking.acquire(timeout=max(0.0, end - time.time())):
            self.asking.release()

    def work(self, a: dict, until: float) -> str:
        p, kind, id_ = a.get("payload") or {}, a["kind"], a["event_id"]
        self.move(a.get("virtual_now"))
        if kind == "owner.changed":
            self.change({"id": id_, **p})
            self.finish(None, until)
            return "the owner's change is live"
        if kind == "approval.decided":
            return self.decided(p, id_, until)
        if kind == "delivery.updated":
            return self.order_news(p)
        if p.get("body") and (p.get("from_person") or p.get("lead_id")):
            return self.mail(p, id_, until)
        if kind not in ("tick", "chat.message"):
            self.log("unknown_event", event=a)
        self.check_approvals(until)
        self.ex.heartbeat()
        self.finish(None, until)
        return f"noted {kind}, looked at what is due"

    def mail(self, p: dict, id_: str, until: float) -> str:
        s, person = self.ex.s, p.get("from_person") or f"{p['lead_id']}-unknown"
        known = s.row("SELECT prospect_id FROM people WHERE id=?", person)
        lead = known["prospect_id"] if known else p.get("lead_id") or f"x-{slug(person)}"
        s.insert("prospects", _ignore=True, id=lead, company="unknown sender", data="{}", updated=self.ex.clock.now())
        if not known:
            name, _, role = next((str(x.get("display_name")) for x in self.personas if x["id"] == person), person).partition(" · ")
            s.insert("people", _ignore=True, id=person, prospect_id=lead, name=name, role=role or None)
        self.slots()
        new = self.ex.add_event(id_, "reply", lead, {"person": person, "mail_id": id_, "subject": p.get("subject", ""), "body": p["body"]})
        s.run("UPDATE events SET state='done', error='they wrote first' WHERE prospect_id=? AND kind IN ('new_prospect','first_contact') "
              "AND state IN ('new','parked')", lead)
        ended = self.finish(lead, until)
        stage = s.row("SELECT stage FROM prospects WHERE id=?", lead)["stage"]
        return f"{'' if new else 'seen before; '}{lead} is {stage}{'' if ended else ', work goes on'}"

    def change(self, p: dict) -> None:
        """An owner change is applied by code: no model may misread a price."""
        ex, s = self.ex, self.ex.s
        with self.lock:
            later = [c for c in s.get_meta("owner_changes", []) if c["id"] != p["id"]]
            if s.get_meta(f"changed:{p['id']}"):
                return
            if isinstance(p.get("effective_day"), int) and p["effective_day"] > self.day():
                s.set_meta("owner_changes", later + [p])
                return
            by, text = ex.r.owner()["id"], str(p.get("new_rule") or p.get("rule") or p.get("body") or "").strip()
            applied, unclear = self.new_prices(p, text)
            for pid, prices in applied.items():
                old = ex.r.get("product", pid)["offer"]["prices"]
                new = [x | {"amount": prices.get(x["id"], x["amount"])} for x in old]
                if new != old:
                    ex.r.update("product", pid, {"offer": {"prices": new}}, by, text[:200] or "owner.changed")
            if text:
                self.add_rule(f"C-{slug(p['id'])}", f"New, and it replaces older rules and prices that differ: {text}", by)
            ex.a.entries_changed()
            size = p.get("min_free_company_size", p.get("new_min_free_company_size"))
            told = size is not None  # a zero takes the rule on size away
            if not told:
                m = re.search(r"(\d+)\+?\s*(?:or more\s*)?(?:people|employees|staff|person|engineers|seats)", text, re.I)
                size = int(m[1]) if m else 0
            if size or told:
                s.set_meta("free_company_size", int(size))
            old_limit = 0 if told and not size else s.get_meta("approval_size", 0)
            limit, blurred = approval_rule(text, old_limit)
            s.set_meta("approval_size", limit)
            if blurred == "hold" or approval_rule(text, -1)[0] > 0:
                s.set_meta("approval_rule", text)  # the request to the owner quotes it
            stated = approval_rule(text, -1)  # what this text says by itself. The same limit again also answers our question
            lifted = stated == (-1, "ask") and not blurred and re.search(r"\bsmall|\bsize\b", text, re.I) and not re.search(r"\d", text)  # else it is about others, or only some
            if blurred == "hold" or limit != old_limit or told and not size or stated[0] > 0 or lifted:
                s.set_meta("approval_unclear", blurred == "hold")
            if blurred:
                ex.a._tell(f"approval-unclear:{p['id']}", "I could not read for sure which companies need your approval. " + (
                    "Until you say it, every pilot order waits for your yes. " if s.get_meta("approval_unclear") else f"I still ask you for companies under {limit} people. ")
                    + f"Which size do you mean? You wrote: {text}"[:400])
            size = size or s.get_meta("free_company_size", 0)  # a new price does not undo an older rule on size
            # the floor of the CRM belongs to the product that has a pilot price, never to a cheaper one
            floors = [x["amount"] for want in ("pilot", None) for q in ex.r.all("product") for x in q["offer"]["prices"] if want in (None, x["id"])]
            cents = round(floors[0] * 100)
            ex.a._queue(f"policy:{p['id']}", "apply_policy", {"min_price_cents": int(cents), "min_free_company_size": int(size)})
            if unclear:
                self.log("owner_price_unknown", change=p)
                done = "; ".join(f"{pid} {x} is now {n:g}" for pid, prices in applied.items() for x, n in prices.items())
                ex.a._tell(f"change-unclear:{p['id']}", f"{f'Live from now on: {done}. ' if done else ''}Your change {'also ' if done else ''}names an amount that I "
                           "could not match to one price, so I did not change a price for that one. Which product and which price is it? "
                           f"You wrote: {text or j(p)}"[:600])
            else:
                ex.a._tell(f"change-told:{p['id']}", f"Your change is live from now on: {text or j(p)}"[:600])
            s.set_meta(f"changed:{p['id']}", True)
            s.set_meta("owner_changes", later)
        self.wake.set()

    def new_prices(self, p: dict, text: str) -> tuple[dict[str, dict], bool]:
        """What an owner change says about prices: {product: {price id: amount}}, and whether an amount is left that fits none."""
        products = {x["id"]: x for x in self.ex.r.all("product")}
        fields, unclear, low = {}, False, None
        for k, v in p.items():
            m = re.fullmatch(r"(new_)?(?:(\w+?)_)?price(_cents)?", k)
            if not m or v is None or not (m[1] or m[3]) or (m[2] or "").split("_")[0] in ("old", "previous", "current", "max"):
                continue
            try:
                n = float(str(v).replace(",", "").replace("$", "")) / (100 if m[3] else 1)
            except ValueError:
                unclear = True
                continue
            if m[2] == "min":
                low = n
            else:
                unclear |= fields.setdefault((m[2] or "").replace("_", "-"), n) != n
        named = [i for i, x in products.items() if names(x, text)]
        pid = str(p.get("product_id") or "").lower().replace("_", "-") or (named[0] if len(named) == 1 else "")
        if not pid and not named and low is not None:  # a lowest price alone is about the pilot
            pid = next((i for i, x in products.items() if any(y["id"] == "pilot" for y in x["offer"]["prices"])), "")
        now = {i: {y["id"]: y["amount"] for y in x["offer"]["prices"]} for i, x in products.items()}
        main = lambda i: "pilot" if "pilot" in now[i] else next(iter(now[i]))
        found: list[tuple[str, str, float]] = []
        if fields or low is not None:
            for name, n in (fields or {"": low}).items():
                have = now.get(pid, {})
                fits = [i for i in have if i == name] or [i for i in have if name and i.endswith(f"-{name}")] or ([main(pid)] if have and name in ("", "pilot") else [])
                if fits:
                    found.append((pid, fits[0], n))
                else:
                    unclear = True
        else:
            amounts, more = self.amounts(text)
            unclear |= more
            for before, n in amounts:
                here = [i for i, x in products.items() if names(x, before)]
                i = here[0] if len(here) == 1 else pid if not here else ""
                price = last_price_id(before)
                if i in now and price == "price" and price not in now[i]:
                    price = main(i)
                if i in now and price in now[i]:
                    found.append((i, price, n))
                else:
                    unclear = True
        out: dict[str, dict] = {}
        for i, price in dict.fromkeys((i, x) for i, x, _ in found):
            live = now[i][price]
            new = {n for a, b, n in found if (a, b) == (i, price)}
            new = new - {live} or new  # "the pilot of $4,000 is now $4,500" names the old price first
            n = new.pop()
            if new or not live / 10 <= n <= live * 10:
                unclear = True
            else:
                out.setdefault(i, {})[price] = int(n) if n == int(n) else n
        return out, unclear

    @staticmethod
    def amounts(text: str) -> tuple[list[tuple[str, float]], bool]:
        """The new prices in a text, each with the words before it, and whether an amount is left that nobody can place."""
        out, unclear = [], False
        for sentence in re.split(r"(?<=[.!?;])\s|\n", text):
            start = 0
            unclear |= bool(OTHER_MONEY.search(sentence))
            for m in AMOUNT.finditer(sentence):
                before, after = sentence[start:m.start()], sentence[m.end():]
                if CHARGE.search(before) and (what := CHARGE_FOR.match(after)):  # here the price is named after the amount
                    before, charged = before + what[0], True
                else:
                    charged = False
                if NOT_TO_SELL.search(sentence[start:m.start()].replace("\u2019", "'")) or NOT_A_PRICE.match(after) or NOT_A_PRICE_BEFORE.search(before):
                    unclear = True
                elif OLD_PRICE.search(before) or THRESHOLD.search(before) and not RAISED_TO.search(before):
                    continue
                elif charged or NEW_PRICE.search(before):
                    out.append((before, float((m["a"] or m["b"]).replace(",", "")) * (1000 if m["ak"] or m["bk"] else 1)))
                    start = m.end()
                else:
                    unclear = True
        return out, unclear

    def order_news(self, d: dict) -> str:
        s, stage = self.ex.s, str(d.get("stage") or d.get("status"))
        for row in s.rows("SELECT key, prospect_id, args FROM outbox WHERE tool='order_pilot'"):
            if json.loads(row["args"]).get("order_id") != d.get("order_id"):
                continue
            with s.tx():
                orders = json.loads(s.row("SELECT data FROM prospects WHERE id=?", row["prospect_id"])["data"]).get("orders", {})
                old = orders.get(row["key"], "accepted")
                if stage not in RANK or (old in RANK and RANK.index(stage) > RANK.index(old)):  # news can come in the wrong order
                    self.ex.a.data(row["prospect_id"], orders=orders | {row["key"]: stage})
                    if stage != "building":
                        self.ex.add_event(f"status:{row['key']}:{stage}", "pilot_status", row["prospect_id"], {"order": row["key"], "status": stage})
            self.wake.set()
            return f"order {d.get('order_id')} is {stage}"
        self.log("order_unknown", data=d)
        return "no such order"

    def decided(self, d: dict, id_: str, until: float) -> str:
        s, aid = self.ex.s, d.get("approval_id") or d.get("id") or id_
        yes = verdict(d)
        if yes is None:
            self.log("decision_not_read", data=d)
            return "no clear decision in it, the request stays open"
        note, end = d.get("note") or d.get("reason") or "", min(until, time.time() + self.EARLY_S)
        while not (known := s.get_meta(f"discount:{aid}") or s.get_meta(f"approval:{aid}")) and time.time() < end:
            time.sleep(0.05)  # the decision can overtake the answer that brings its id
        if not known:
            self.log("approval_unknown", data=d)
            with self.lock:
                s.set_meta("early_decisions", s.get_meta("early_decisions", {}) | {str(aid): d})
            return "no such approval yet, kept until it is known"
        if args := s.get_meta(f"discount:{aid}"):
            prospect = args["prospect"]
            with s.tx():
                new = self.ex.add_event(f"decision:{aid}", "discount_decided", prospect, {
                    "person": args.get("person"), "percent": args["percent"], "decision": "approved" if yes else "refused", "note": note})
                if new and yes:
                    approve_discount(self.ex, prospect, args, aid)
        elif s.get_meta(f"asked_again:{aid}") or not yes and self.ask_again(str(aid), known, note):
            self.finish(None, until)
            return "the request was asked once more, with the rule that wants it"
        else:
            prospect, ours = None, known
            self.ex.add_event(f"decision:{aid}", "owner_decision", None, {"approval_id": ours, "decision": "approve" if yes else "refuse", "note": note})
        self.finish(prospect, until)
        if not prospect and (row := s.row("SELECT o.prospect_id p FROM outbox o JOIN approvals a ON a.key=o.key WHERE a.id=?", known)):
            self.finish(row["p"], until)  # an approved order has gone out by now, and its confirmation follows
        return "the decision is applied"

    def ask_again(self, aid: str, ours: str, note: str) -> bool:
        """Once for each order. Nothing is ordered and the customer hears no refusal until the second answer, and that one counts."""
        s = self.ex.s
        with s.tx():
            if s.get_meta(f"asked_again:{aid}"):  # the news and our own look can bring the same decision at once
                return True
            row = s.row("SELECT o.* FROM outbox o JOIN approvals a ON a.key=o.key WHERE a.id=? AND a.state='waiting' AND o.state='waiting' "
                        "AND o.tool='order_pilot'", ours)
            if not row or not misread(note) or s.get_meta(f"asked_twice:{row['key']}") or s.row("SELECT 1 FROM events WHERE id=?", f"decision:{aid}") \
                    or not (why := needs_approval(self.ex, row["prospect_id"], order=True)):
                return False
            s.set_meta(f"asked_again:{aid}", True)
            s.set_meta(f"asked_twice:{row['key']}", True)
            self.ex.a._back_to_owner(row, json.loads(row["args"]), f"{why}. You answered that no approval is needed unless one of your rules asks for it. "
                                     "This rule does, so the order waits for your yes or no")
        self.log("asked_again", id=aid, order=row["key"])
        return True

    def check_approvals(self, until: float) -> None:
        """Reads each open request, because the news of a decision can get lost. A decision is applied once, by its id."""
        s = self.ex.s
        for row in s.rows("SELECT k FROM meta WHERE k LIKE 'approval:%' OR k LIKE 'discount:%'"):
            aid = row["k"].split(":", 1)[1]
            if s.row("SELECT 1 FROM events WHERE id=?", f"decision:{aid}") or s.get_meta(f"asked_again:{aid}"):
                continue
            try:
                got = self.world.raw("teamchat_get_approval", approval_id=aid)
            except (ServiceDown, Refused, AuthFailed) as exc:
                self.log("approval_not_read", id=aid, why=str(exc))
                continue
            got = request_in(got, aid)
            if verdict(got) is not None:
                self.decided(got | {"approval_id": aid}, aid, until)

    def early(self) -> None:
        """Decisions that came before their request was stored."""
        s = self.ex.s
        for aid, d in s.get_meta("early_decisions", {}).items():
            if s.get_meta(f"discount:{aid}") or s.get_meta(f"approval:{aid}"):
                self.decided(d | {"approval_id": aid}, aid, 0.0)
                with self.lock:
                    s.set_meta("early_decisions", {k: v for k, v in s.get_meta("early_decisions", {}).items() if k != aid})

    def stop(self) -> None:
        self.world.halted = True  # first, so that a write that is about to leave does not
        self.closed.set()
        self.wake.set()
        if self.ex:
            self.ex.stop("owner", "stop from the run")

    def state(self) -> str:
        if self.world.halted:
            return "stopped"
        return "working" if self.ex and self.ex.s.row("SELECT 1 FROM events WHERE state IN ('new','running')") else "idle"


class App:
    def __init__(self, root: Path, log: Log, models, shapes: dict, make=Mcp, **kw):
        self.root, self.log, self.models, self.shapes, self.make, self.kw = Path(root), log, models, shapes, make, kw
        self.sessions: dict[str, Session] = {}
        self.lock = threading.Lock()

    def session(self, run_id: str | None) -> Session | None:
        """After a restart the run goes on from its folder."""
        if not run_id:
            return None
        with self.lock:
            folder = self.root / slug(run_id)
            if run_id not in self.sessions and (folder / "world.json").exists():
                s = Session(folder, self.log, self.models, self.make, **self.kw)
                s.resume()
                self.sessions[run_id] = s
            return self.sessions.get(run_id)

    def start(self, run_id: str, args: dict, until: float) -> None:
        if self.session(run_id):  # a second copy starts nothing
            return
        with self.lock:
            s = self.sessions[run_id] = Session.create(self.root, args, self.log, self.models, self.make, **self.kw)
        try:
            s.start(until - time.time())
        except Exception:
            self.sessions.pop(run_id, None)
            raise

    def handle(self, item: dict) -> dict:
        until = (item["deadline_ms"] / 1000 if item.get("deadline_ms") else time.time() + 60) - Session.WAIT
        tool, a, run_id = item.get("tool"), item.get("args") or {}, item.get("run_id")
        if item.get("kind") == "webhook":
            if s := self.session(run_id):
                news = {"kind": item.get("type"), "payload": (item.get("body") or {}).get("data") or {}, "event_id": item.get("webhook_id")}
                threading.Thread(target=s.deliver, args=(news, time.time() + 90), daemon=True).start()  # it has 10 s, the work may need more
            return {"ok": True}
        if tool == "start_session":
            if a.get("world"):  # a contract check may come without one
                folder = self.root / slug(a.get("run_id") or run_id)
                if (folder / "world.key").exists():  # the run is known: a later copy can bring a new key
                    Session.keep_key(folder, a["world"])
                self.start(a.get("run_id") or run_id, a, until)
            return self.shapes["start_session"]
        s = self.session(run_id)
        if tool == "deliver":
            summary = s.deliver(a, until) if s else "no open run"
            return {"event_id": a.get("event_id"), "status": "handled", "summary": summary[:300]}
        if tool == "stop":
            if s:
                s.stop()
            return {"stop_id": a.get("stop_id"), "stopped": True}
        if tool == "status":
            return {"state": s.state() if s else "idle"}
        return self.shapes["describe"]
