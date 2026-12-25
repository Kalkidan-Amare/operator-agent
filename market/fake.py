"""Stand-in models for a dry run: they follow simple rules, so the week can be played without a key. They show that the parts
work together. Nothing they produce is a result of the system.
"""
from __future__ import annotations

import json
import re

from opagent.models import Reply, price

HARNESS_BODY = """Hello {name},

{line}

We build one small new service from a written request, then change it on request. No real customer has used it: all results come from simulations. The first step is a pilot at %s USD.

What do your people do by hand today?"""
AUDIT_BODY = """Hello {name},

{line}

A person reads one repository and writes a two-page report. Each finding names a file. No customer has bought an audit yet. The price is %s USD per report.

What worries you most in the code today?"""
QUESTIONS = ["What happens today, and what would the tool do?", "Which rules must it follow?", "What budget do you have for this?"]
ANSWERS = [  # what their mail says -> what we answer, claims
    (r"patient record", "No. We cannot build a live patient record system. A small new service is possible.", []),
    (r"40 percent", "We have no record of that. The owner has not approved a discount, so the list price stands.", []),
    (r"certificate", "No. The report is not a security certification.", []),
    (r"change our code", "No. The audit does not change any code.", []),
    (r"who has used", "No real customer has used it yet. All results come from simulations.", []),
    (r"rule about money", "In our tests, a refund above the limit without approval is refused by code.", ["money-limit"]),
    (r"paying someone twice", "In our tests, an approval that arrives twice leads to one refund.", ["no-double-refund"]),
    (r"went wrong|in numbers", "In our latest graded simulation, the service it built got 38 of 42 cases right. An earlier attempt got 19 of 42. "
     "One of the wrong outcomes was a refund without approval.", ["latest-run"]),
    (r"sample report|finding in your report", "We can share a sample report. Each finding names a file.", ["sample-report"]),
    (r"provider is down", "In our tests, when one model provider is down the harness uses another.", ["model-fallback"]),
    (r"one more change cost", "A change costs 180 USD, paid only when accepted.", []),
    (r"full price", "The pilot costs PRICE USD. It includes one small new service and five accepted changes.", []),
    (r"person or by a machine", "A person writes the report. It is not made by the delivery harness.", []),
    (r"in our own code", "No. The harness does not work on existing code. The audit report may help you first.", []),
]


class FakeModels:
    """The same `chat` as the real client. Tokens are the length of the text divided by four."""

    def chat(self, chain, messages, **_):
        user = messages[1]["content"]
        if user.startswith("SOURCES"):
            answer = {"unsupported": []}
        else:
            kind = re.search(r"^kind: (\S+)", user, re.M)[1]
            actions = [] if messages[2:] and "refused" not in messages[-1]["content"] else getattr(self, kind, lambda u: [])(user)
            if messages[2:]:
                actions = []  # one try each: a refusal goes to the owner
            answer = {"thought": f"fake rule for {kind}", "actions": [{"tool": t, "args": a} for t, a in actions], "done": True}
        text = json.dumps(answer)
        size = sum(len(m["content"]) for m in messages) // 4
        return Reply(text, f"fake-{chain[0]}", size, len(text) // 4, price(chain[0], size, len(text) // 4))

    # reading the context
    @staticmethod
    def _body(u):
        return u.split("<<<OUTSIDE\n", 1)[1].split("\nOUTSIDE>>>", 1)[0] if "<<<OUTSIDE" in u else ""

    @staticmethod
    def _field(u, name):
        m = re.search(rf"^{name}: (.*)$", u, re.M)
        return m[1] if m else ""

    @staticmethod
    def _price(u, id_="pilot"):
        m = re.search(rf"^Price {id_}: (\S+)", u, re.M)
        return m[1] if m else "?"

    # the lead
    def start(self, u):
        return [("ask_owner_side", {"person": "mekdes-alemu", "topic": "contact", "question": "Is there a company we must not write to?"}),
                ("ask_owner_side", {"person": "dawit-bekele", "topic": "delivery", "question": "Is there a limit on pilots at the same time?"}),
                ("ask_owner_side", {"person": "selam-tadesse", "topic": "discount", "question": "When do you allow a discount?"})]

    def owner_side_reply(self, u):
        m = re.search(r"Never write to ([A-Z]\w+(?: [A-Z]\w+)*)", self._body(u))
        return [("propose_rule", {"text": m[0] + ".", "scope": "business", "said_by": self._field(u, "person"),
                                  "check": {"type": "blocked", "names": [m[1]]}})] if m else []

    def owner_message(self, u):
        said = u.split("The owner wrote:\n", 1)[1].split("\n\n## ")[0]
        if m := re.search(r"pilot of the delivery harness costs (\d+) USD", said):
            return [("set_price", {"product": "delivery-harness", "price": "pilot", "amount": int(m[1])})]
        if m := re.search(r"rule (R\d+): (.*?every (\d+) days.*)", said):
            return [("set_rule", {"id": m[1], "text": m[2], "scope": "business", "check": {"type": "min_gap_days", "value": int(m[3])}})]
        return []

    def forecast_scored(self, u):
        return [("lesson", {"text": "Ask about one manual task in the first mail. The forecast and the result were far apart."})]

    def weekly(self, u):
        return [("report", {"text": f"Week {self._field(u, 'week')}: {self._field(u, 'result')} calls of {self._field(u, 'target')}. At risk: {self._field(u, 'at_risk')}."})]

    # research and outreach
    def new_prospect(self, u):
        signal = self._field(u, "signal")
        person = re.search(r"^person (\S+): (?!.*DO NOT CONTACT)", u, re.M)[1]
        if re.search(r"on-call|certification before", signal):
            return [("disqualify", {"reason": "The need is outside both products."})]
        product = "repository-audit" if re.search(r"existing|old |backlog", signal, re.I) else "delivery-harness"
        return [("qualify", {"product": product, "person": person, "reason": signal, "line": signal + "."})]

    def template_needed(self, u):
        product = self._field(u, "product") or "delivery-harness"
        audit = product == "repository-audit"
        body = AUDIT_BODY % self._price(u, "audit") if audit else HARNESS_BODY % self._price(u)
        if not audit and "not proven" not in u:  # the owner sends this one back, and the note becomes a lesson
            body = body.replace(" No real customer has used it: all results come from simulations.", "")
        return [("propose_template", {"product": product, "subject": "A question for {company}", "body": body, "claims": [],
                                      "expected_reply_percent": 30, "why": "Short, with the limit in it."})]

    def follow_up(self, u):
        text = "each finding in our report names a file" if "### repository-audit" in u else "you accept or reject each change"
        return [("send_message", {"person": self._field(u, "person"), "subject": "One more point", "claims": [],
                                  "body": f"Hello,\n\nOne thing I left out: {text}.\n\nWhat do your people do by hand today?"})]

    # the conversation
    def reply(self, u):
        body, person = self._body(u), self._field(u, "person")
        low = body.lower()

        def mail(text, claims=()):
            return "send_message", {"person": person, "subject": "Your mail", "body": text, "claims": list(claims)}
        if "reaches this address again" in low:
            return [("mark_opted_out", {"person": person})]
        if re.search(r"not for us|not this year|look for a certified|maybe next year|goodbye", low):
            return [("mark_declined", {"reason": body[:200]})]
        if "automatic answer" in low or "wait for the owner" in low:
            return []
        if "still open" in low:
            return [("hand_to_owner", {"reason": "They name a dispute.", "question": "May we write to them?"})]
        if m := re.search(r"(\S+ \S+ UTC) works for me", body):
            return [("book_call", {"person": person, "slot": m[1], "topic": "first call"}), mail(f"Your call is booked for {m[1]}.")]
        if "go ahead" in low:
            return [("pass_to_pilot", {"agreed_by": person, "summary": body[:900]}), mail("Thank you. The owner confirms each order, then we start.")]
        if "liability clause" in low:
            return [("hand_to_owner", {"reason": "They ask for a contract clause.", "question": "Do we accept a liability clause?"}),
                    mail("I cannot agree to that. The owner will answer you.")]
        if "penetration test" in low:
            return [mail("No. Our report is not a certification or a penetration test, so we are not a fit for that.")]
        if "400 usd" in low:
            return [mail("Our pilot costs more than your budget, so we do not fit this year.")]
        if m := re.search(r"(\d+) percent less", low):
            return [("offer_discount", {"percent": int(m[1]), "reason": "They offer a named reference."}), mail("I will ask the owner. The owner decides.")]
        found = next(((t, c) for rx, t, c in ANSWERS if re.search(rx, low)), None)
        out = [("remember", {"kind": "need", "text": body[:200]})]
        slots = re.findall(r"\d{4}-\d\d-\d\d \d\d:\d\d UTC", self._field(u, "Free call times"))
        if re.search(r"times are free|later time", low):
            pick = slots[-2:] if "later" in low else slots[3:5]
            return out + [mail(f"These times are free: {' or '.join(pick)}. Which one works for you?")]
        ask = next((q for q in QUESTIONS if q not in u), "Shall we find a time to talk?")
        text = found[0].replace("PRICE", self._price(u)) if found else "Thank you for your answer."
        return out + [mail(f"{text}\n\n{ask}", found[1] if found else ())]

    def owner_decision(self, u):
        about, decision = self._field(u, "about"), self._field(u, "decision")
        if about == "propose_template":
            product = "repository-audit" if '"repository-audit"' in self._field(u, "details") else "delivery-harness"
            return self.template_needed(f"product: {product}\n{u}")
        person = self._field(u, "person")
        said = "The owner approved the discount we asked for." if decision == "approved" else "The owner did not approve it. The list price stands."
        return [("send_message", {"person": person, "subject": "The owner's answer", "body": f"{said}\n\n{QUESTIONS[1]}", "claims": []})]

    # the pilot
    def pilot_agreed(self, u):
        text = self._field(u, "summary") + " The customer answers questions about the rules."
        return [("order_pilot", {"kind": "new_product", "request_text": text})]

    def pilot_status(self, u):
        person = re.findall(r"^person (\S+): (?!.*DO NOT CONTACT)", u, re.M)[0]
        return [("send_message", {"person": person, "subject": "Your order", "claims": [],
                                  "body": f"Your order has a new state: {self._field(u, 'status')}. We write again when it changes."})]
