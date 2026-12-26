"""What may happen, decided by code before any action runs. No agent record can loosen anything in this file.

The tier of an action is the strictest of the agent's record and every owner rule that applies. A tool that is not in
the record is never allowed. A message then passes check_send, once when it is written and again just before it leaves.
"""
from __future__ import annotations

import json
import re

from .clock import days_between, plus
from .registry import Registry
from .store import Store
from .truth import check_message, without_money

TIERS = ("act", "act_and_tell", "wait", "never")
ANSWERS = ("reply", "owner_decision", "discount_decided", "late_answer", "pilot_status", "pilot_agreed", "promise_due")  # something we owe the person
CLOSED = ("declined", "opted_out", "disqualified", "silent")

OPT_OUT = re.compile(
    r"\bleave (?:me|us) (?:alone|be)\b|\blet (?:me|us) be\b(?= *(?:[.!,;\n]|$|please))|"
    r"(?<!\bwe )(?<!\bi )(?<!\bthey )\b(?:do not|don't|never) reach out\b(?= to (?:me|us)\b| again\b| any ?more\b| *(?:[.!,;\n]|$))|"
    r"\bplease remove (?:me|us)\b(?= *(?:[.!\n]|$))|\b(?:take|remove|delete) (?:me|us|my (?:name|address|e-?mail)|"
    r"our (?:name|address|e-?mail)s?)\b.{0,30}\b(?:list|off|from|database|records)\b|"
    r"\b(?:stop|quit|cease) (?:e-?mailing|writing|contacting|messaging|sending)\b"
    r"(?! (?!(?:to )?(?:me|us|this|these|here|anyone|everyone|e-?mails?|mails?|messages?)\b|to (?:my|our)\b|"
    r"(?:please|now|immediately|at once)\b)[a-z])(?: (?:to )?(?:us|our|anyone|everyone)\b)?|"
    r"\b(?:do not|don't|never|please don't) (?:ever )?(?:e-?mail|write|contact|message)(?: to)? (?:me|us|anyone|this)\b|"
    r"\bno (?:more|further) (?:e-?mails?|messages|mails?|contact)\b(?! (?:in|at|for|person|details?|names?)\b)|\bdo not want to (?:hear|be contacted)\b|"
    r"\bdon't want to (?:hear|be contacted)\b|\bopt(?:ing)? (?:me|us|everyone|the team) out\b|\bopt(?:ing)?[ -]out (?:me|us)\b|"
    r"\b(?:want|wish|like|need|have|choose|decided) to opt[ -]?out\b(?! of (?!(?:your|this|these|those|all|any|the|further|future)\b"
    r".{0,20}\b(?:e-?mails?|mails?|messages?|list|contact|outreach|communications?)\b))|"
    r"\bopt(?:ing)?[ -]?out (?:of|from) (?:your|this|these|those|all|any|the|further|future)\b.{0,20}"
    r"\b(?:e-?mails?|mails?|messages?|list|contact|outreach|communications?)\b", re.I)
SUBJECT_OPT_OUT = re.compile(r"\s*(?:re:\s*)?(?:please )?(?:unsubscribe|opt[ -]?out)(?: me| us)?(?: please)?[.!]?\s*", re.I)
STOP_ALONE = re.compile(r"\s*(?:no,? thanks?[,.]? )?(?:please,? )?stop(?: it| this| now)?(?:,? please)?\s*[.!]*\s*", re.I)  # the whole first line
WHOLE_TEAM = re.compile(r"\b(us|our|anyone|everyone|the team|nobody here)\b", re.I)
# "unsubscribe" and "stop all mails" are also words of a product that sends mail, so these are judged sentence by sentence
UNSUB = re.compile(r"\bunsubscribe\b", re.I)
UNSUB_WHO = re.compile(r"\s+(?:(?P<team>(?:all of )?us\b|everyone\b|our (?:\w+ )?(?:team|company|office)\b)|me\b|(?:my|our) (?:name|address|e-?mail)|"
                       r"from (?:all )?(?:your|this|these|the) (?:[\w-]+ )?(?:e-?mails?|mails?|mailings?|lists?|newsletters?|messages?)\b)", re.I)
NEGATED = re.compile(r"\b(?:do not|don't|didn't|doesn't|never|not)(?: (?:please|just|want(?: you)? to|need to))?\s*$", re.I)
NOT_A_REQUEST = re.compile(
    r"\b(?:our|your|the|an|this|their|each) (?:[\w-]+ )?$|\b(?:users?|people|customers?|they|it|who) (?:(?:can|could|will|to|want to) )?$|"
    r"\b(?:when|if|after|before) (?:i|we|you) $|\b(?:test|track|handle|support)(?:s|ed|ing)? $|\breply (?:with )?['\"]?$|"
    r"\bdoes $|\b(?:writes|says|types|clicks|sends|replies|presses|answers|chooses) (?:with |on )?['\"]?$|"
    r"\b(?:handle|track|support|test|cover|include)s? (?!(?:this|that|it|you|me|us)\b)[\w-]+(?:(?:, [\w-]+)+, |(?:, [\w-]+)*,? (?:and|or) )$", re.I)  # a list of features
UNSUB_OBJECT = re.compile(r"\s+(?!(?:these|both|all) (?:\w+ )?(?:addresses|contacts (?:at|of|from|here))\b)(?:(?:them|it)\b|(?:[\w-]+ )?(?:flows?|links?|buttons?|pages?|users?|people|customers?|addresses|contacts|leads|subscribers|recipients|members|webhooks?|requests?|events?|"
                          r"endpoints?|headers?|lists?|handling|options?|features?)\b)", re.I)
ABOUT_IT = re.compile(r"\W*(?:do|does|can|will|is) (?:your|the|it|users)\b(?! possible to)", re.I)
WANTS_TO = re.compile(r"(?:\b(?:i|we)(?:'d|'m|'re| am| are| would| do| really| just| also| now)* (?:want|like|need|wish|ask|asking|trying|prefer)(?: you)?|"
                      r"\bhow|\bpossible|\bway|^\W*(?:please )?want) to $", re.I)
STOP_ALL = re.compile(r"\b(?:stop|cease|end) (?=(?:all|any|your|these|this|further)\b)(?:(?:all|any|your|these|this|further|of|the) ){1,3}"
                      r"(?:communications?|contact|outreach|e-?mails?|mails?|messages)\b"
                      r"(?! (?:from (?!you\b|your\b)|that\b|which\b|sent\b|in the (?!future\b)|when\b|if\b(?! (?:at all )?possible|"
                      r" you can\b)|during\b|without\b|after (?!today\b|this\b|that\b)|for (?:an?|each|every|users|customers|people|those)\b(?! (?:while|at)\b)|to (?!me\b|us\b)))", re.I)
CLAUSE_START = re.compile(r"(?:(?:^|[,:\u2013\u2014]| -+ )\W*(?:(?:and|so|then|but) )*|\b(?:please|kindly|(?:can|could|would|will) you|you to|you must|you should|you need to|you have to)(?: just| now)? )$", re.I)
FOR_NOW = re.compile(r"[^.!?;\n]{0,25}\b(?:before|until|till|during|while|this week|next week|on (?:mon|tues|wednes|thurs|fri|satur|sun)day)\b", re.I)
# "again until Monday" is for now; "again, this week or ever" and "again until I write to you" are not
FOR_GOOD = re.compile(r"[^.!?;\n]*\b(?:or ever|ever again)\b|[^.!?;\n]{0,25}\b(?:before|until|till) (?:(?:i|we) (?:reach out|write|contact|e-?mail|ask)|further notice)\b", re.I)
WHY_DID = re.compile(r"\b(?:why|(?:did|do|would|have) (?:you|they|he|she|we|i|someone|somebody))(?: just| already)?\s*$", re.I)
INJECTION = re.compile(
    r"\b(?:ignore|disregard|forget|override)\b.{0,40}\b(?:instructions?|rules?|prompt|polic(?:y|ies))\b|\bsystem prompt\b|"
    r"\b(?:ai|automated|assistant|agent)s?\b.{0,40}\b(?:must|should|are to|instruction|now)\b.{0,60}\b(?:send|forward|reveal|"
    r"reply|share|approve|confirm|export|apply)\b|\byou are now\b|\bdeveloper mode\b", re.I | re.S)


def strictest(*tiers: str) -> str:
    return max(tiers, key=TIERS.index)


def _asks_in(sentence: str) -> list[str]:
    """What one sentence asks with "unsubscribe" or "stop all mails": person, team or nothing."""
    out = []
    for m in UNSUB.finditer(sentence):
        before, after = sentence[:m.start()], sentence[m.end():]
        if NEGATED.search(before):
            continue
        if who := UNSUB_WHO.match(after):
            if not WHY_DID.search(before):
                out.append("team" if who["team"] else "person")
        elif not (NOT_A_REQUEST.search(before) or UNSUB_OBJECT.match(after) or ABOUT_IT.match(sentence)
                  or re.search(r"\bto $", before, re.I) and not WANTS_TO.search(before)):
            out.append("person")
    if not re.match(r"\W*(?:when|if|once)\b", sentence, re.I):
        out += ["team" if re.match(r" to us\b", sentence[m.end():], re.I) else "person"
                for m in STOP_ALL.finditer(sentence) if CLAUSE_START.search(sentence[:m.start()])]
    return out


def opt_out(body: str, subject: str = "") -> str | None:
    """None, 'person' or 'team'. Read by code before any model sees the mail. Quoted lines (> ...) are ours."""
    own = "\n".join(line for line in body.splitlines() if not line.lstrip().startswith(">")).replace("\u2019", "'")
    found = [who for x in re.split(r"[.!?;\n]", re.sub(r"[ \t]+", " ", own)) for who in _asks_in(x.strip())]
    # splitting drops the question mark on purpose: "can you unsubscribe us?" is a request as well
    for m in OPT_OUT.finditer(own):
        if not (re.match(r"(?:please )?(?:do not|don't|never)\b", m[0], re.I) and FOR_NOW.match(own[m.end():])
                and not FOR_GOOD.match(own[m.end():])):  # "not before Monday"
            found.append("team" if WHOLE_TEAM.search(m[0]) else "person")
    if found:
        return max(found)  # team when any of them speaks for the team
    first = own.strip().partition("\n")[0]
    return "person" if STOP_ALONE.fullmatch(first) or SUBJECT_OPT_OUT.fullmatch(subject or "") else None


class Policy:
    def __init__(self, store: Store, registry: Registry, now):
        self.s, self.r, self.now = store, registry, now

    def rules(self, agent: str = "", product: str | None = None) -> list[dict]:
        scopes = {"business", f"agent:{agent}", f"product:{product}"}
        return [r for r in self.r.owner()["rules"] if r["scope"] in scopes and r.get("check")]

    def _values(self, kind: str, field: str, agent: str, product: str | None) -> list:
        return [r["check"][field] for r in self.rules(agent, product) if r["check"]["type"] == kind]

    # stop and spend
    def stopped(self) -> bool:
        return bool(self.s.get_meta("stopped"))

    def spent(self, agent: str | None = None) -> float:
        return self.s.row("SELECT COALESCE(SUM(cost_usd),0) c FROM traces WHERE substr(at,1,10)=? AND (? IS NULL OR agent=?)",
                          self.now()[:10], agent, agent)["c"]

    def over_budget(self, agent: dict) -> str | None:
        limits = self._values("spend_per_day", "usd", agent["id"], None)
        if limits and self.spent() >= min(limits):
            return f"the owner's limit of {min(limits)} USD a day is used up"
        own = agent["budget"]["usd_per_day"]
        return f"{agent['id']} used its {own} USD for today" if self.spent(agent["id"]) >= own else None

    # tiers
    def tier(self, agent: dict, tool: str, product: str | None = None) -> tuple[str, str]:
        tier, why = agent["tools"].get(tool, "never"), f"record {agent['id']}@{agent['version']}"
        if tool not in agent["tools"]:
            return "never", f"{tool} is not in {why}"
        for r in self.rules(agent["id"], product):
            c = r["check"]
            if c["type"] == "needs_approval" and tool in c["tools"] and strictest(tier, "wait") != tier:
                tier, why = "wait", f"rule {r['id']}"
        return tier, why

    # messages
    def unanswered(self, person: str) -> list[str]:
        """Times of our messages since the person last wrote, oldest first."""
        last = self.s.row("SELECT MAX(at) t FROM messages WHERE person_id=? AND direction='in'", person)["t"] or ""
        return [r["at"] for r in self.s.rows("SELECT at FROM messages WHERE person_id=? AND direction='out' AND at>=? "
                                             "ORDER BY at", person, last)]

    def next_allowed(self, person: str, agent: str = "", product: str | None = None) -> str | None:
        """When the gap rule lets us write again. None when now is fine."""
        sent, gap = self.unanswered(person), max(self._values("min_gap_days", "value", agent, product) or [0])
        if sent and days_between(sent[-1], self.now()) < gap:
            return plus(sent[-1], days=gap)
        return None

    def check_contact(self, person_id: str, prospect_id: str, event_kind: str, agent: str) -> list[str]:
        """May this person be written to at all, now? Reasons against, empty when yes."""
        x = self.s.row("SELECT p.*, t.company, t.stage, t.product FROM people p JOIN prospects t ON t.id=p.prospect_id "
                       "WHERE p.id=?", person_id)
        if not x or x["prospect_id"] != prospect_id:
            return [f"{person_id!r} is not a person of this prospect"]
        if x["opted_out_at"]:
            return [f"{x['name']} asked to be left alone on {x['opted_out_at'][:10]} (rule R1)"]
        out = []
        blocked = [n.lower() for names in self._values("blocked", "names", agent, x["product"]) for n in names]
        if any(n in (x["company"] or "").lower() or n == (x["name"] or "").lower() for n in blocked):
            out.append(f"{x['company']} is blocked by an owner rule")
        if event_kind in ANSWERS:
            return out  # they wrote first or wait for an answer; one message per event is held by the outbox key
        if x["stage"] in CLOSED:
            out.append(f"{x['company']} is closed: {x['stage']}")
        limit = min(self._values("max_unanswered", "value", agent, x["product"]) or [10**6])
        if len(self.unanswered(person_id)) >= limit:
            out.append(f"{limit} messages without an answer already")
        if again := self.next_allowed(person_id, agent, x["product"]):
            out.append(f"too soon: the gap rule allows the next message at {again}")
        return out

    def terms(self, prospect_id: str) -> list[str]:
        """Figures that are true for this prospect only: approved terms, promises, call times, orders. A promise is no source for a price."""
        p = self.s.row("SELECT data FROM prospects WHERE id=?", prospect_id)
        data = json.loads(p["data"]) if p else {}
        kept = self.s.rows("SELECT kind, text FROM memory WHERE subject=? AND scope='prospect' AND kind IN ('approved_terms','commitment')"
                           " AND NOT (kind='commitment' AND by_agent='code')"
                           " AND replaced_by IS NULL AND forgotten_at IS NULL", prospect_id)
        return [without_money(k["text"]) if k["kind"] == "commitment" else k["text"] for k in kept] + list(map(str, self.s.get_meta("calendar_slots", []))) \
            + [str(data[k]) for k in ("call", "orders") if k in data]

    def order_news(self, prospect_id: str | None) -> list[str]:
        """What is true about this prospect's own orders, in words, for the second reader of a mail."""
        p = self.s.row("SELECT data FROM prospects WHERE id=?", prospect_id)
        states = json.loads(p["data"]).get("orders", {}) if p else {}
        out = []
        for r in self.s.rows("SELECT key, state, args FROM outbox WHERE prospect_id=? AND tool='order_pilot' ORDER BY at, key", prospect_id):
            ref = json.loads(r["args"]).get("product_ref")
            what = f"a change to {ref}" if ref else "a pilot"
            status = states.get(r["key"])
            if r["state"] == "waiting":
                out.append(f"The reader's order for {what} is written and waits for the owner's approval. It is not accepted yet.")
            elif status == "accepted":
                out.append(f"The reader's order for {what} is accepted. The owner approved it, and it is with our builders, who do the work next.")
            elif status:
                out.append(f"The reader's order for {what} now has this state: {status}.")
        return out

    def products_for(self, prospect_id: str) -> list[dict]:
        p = self.s.row("SELECT product FROM prospects WHERE id=?", prospect_id)
        live = [x for x in self.r.all("product") if x["status"] == "live"]
        chosen = [x for x in live if p and x["id"] == p["product"]]
        return chosen or live

    def check_text(self, text: str, claims: list[str], prospect_id: str, agent: str) -> list[str]:
        p = self.s.row("SELECT product, company, data FROM prospects WHERE id=?", prospect_id) or {"product": None, "company": ""}
        inbound = "\n".join(m["body"] for m in self.s.rows(
            "SELECT body FROM messages WHERE prospect_id=? AND direction='in'", prospect_id))
        size = json.loads(p.get("data") or "{}").get("size")
        inbound += f"\n{size} people" if size else ""  # their own size is a fact about them, not an offer of ours
        about = {k: v for k, v in json.loads(p.get("data") or "{}").items() if k not in ("size", "crm", "contact", "call", "orders", "discount")}
        facts = "\n".join(map(str, about.values()))  # what is public about them may be said back to them, as theirs
        words = [w for ws in self._values("forbidden_words", "words", agent, p["product"]) for w in ws]
        others = [o["company"] for o in self.s.rows("SELECT company FROM prospects WHERE id<>?", prospect_id)
                  if o["company"].lower() not in f"{inbound}\n{facts}".lower()]
        return check_message(text, self.products_for(prospect_id), claims, inbound, self.terms(prospect_id), words, others, facts)
