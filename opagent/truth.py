"""What a message may say. Code checks every figure; a second model checks statements that hold no figure.

A figure is allowed when it is in the live offer, in a cited claim, in a limit or an approved discount. A figure that
only the prospect wrote may be repeated only to refuse or to question it ("40 percent is not approved").
"""
from __future__ import annotations

import re

WORDS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve".split())}
WORDS.update(fifteen=15, twenty=20, thirty=30, forty=40, fifty=50, half=50)
_NUM = r"\d+(?:[.,]\d+)*"
_WORD = "|".join(WORDS)
FIGURE = re.compile(rf"(?P<cur>[$€£]|\b(?:usd|eur)\s)?\s*(?P<n>\b{_NUM}|\b(?:{_WORD})\b)\s*(?P<k>k\b)?\s*-?\s*"
                    r"(?P<unit>%|percent|per cent|usd|dollars?|eur|euros?|(?:working |business |calendar )?"
                    r"(?:minutes?|hours?|days?|weeks?|months?))?", re.I)
NO = re.compile(r"\b(not|no|never|cannot|can't|don't|doesn't|isn't|won't|didn't|unable|without|nobody)\b", re.I)
SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
SECRET = re.compile(r"(?i)\b(?:sk|nvapi|AIza|ghp|xox[bap])[-_]?[A-Za-z0-9_\-]{12,}|-----BEGIN|api[_ ]key\s*[:=]")
RATIO = re.compile(rf"\b({_NUM})\s*(?:of|out of|/)\s*({_NUM})\b", re.I)
_WHO = r"(?:customers?|clients?|users?|companies|teams|banks|hospitals|firms|businesses)"
_ROW = r"(?!\s+(?:records?|rows?|names?|ids?|tables?|data|lists?|types?|fields?|mails?|requests?)\b)"  # "one customer record" counts records
OTHERS = re.compile(rf"(?<!first )\b({_NUM}|{_WORD})\s+(?:[\w-]+\s+){{0,2}}?{_WHO}\b{_ROW}", re.I)
USED_BY = re.compile(rf"\b(?:used|trusted|chosen) by (?:[\w-]+\s+){{0,3}}?{_WHO}\b{_ROW}|"
                     rf"\b{_WHO}\b[^.]{{0,20}}\b(?:uses?|runs?|trusts?|rel(?:y|ies) on) (?:it|us|this|our)\b", re.I)
FREE_DISCOUNT = re.compile(r"\b(discount|free of charge|for free|no charge|waive|half price|half off)\b", re.I)


def value(token: str, k: str | None = None) -> float:
    t = token.lower()
    if t in WORDS:
        return float(WORDS[t])
    if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", t):
        t = t.replace(",", "")
    t = t.replace(",", ".")
    if t.count(".") > 1:
        t = t.replace(".", "")
    return float(t) * (1000 if k else 1)


def figures(text: str) -> list[tuple[float, str, str]]:
    """(value, kind, as written) with kind money, percent, time or plain."""
    out = []
    for m in FIGURE.finditer(text):
        unit = (m["unit"] or "").lower()
        if m["cur"] or unit.startswith(("usd", "dollar", "eur")):
            kind = "money"
        elif unit in ("%", "percent", "per cent"):
            kind = "percent"
        else:
            kind = "time" if unit else "plain"
        out.append((value(m["n"], m["k"]), kind, m.group(0).strip()))
    return out


def allowed_text(product: dict, claim_ids: list[str], extra: list[str] = ()) -> str:
    """Every sentence the live entry lets us repeat."""
    o = product["offer"]
    lines = [f"{p['amount']} {o['currency']} per {p['unit']}. {p.get('includes', '')}" for p in o["prices"]]
    lines += o["terms"] + product["limits"] + list(product["delivers"].values()) + product["fit_signs"]
    lines += [f"{d['percent']}% {d['when']}" for d in o["discounts"]]
    lines += [f"{product['capacity']['lead_time_days']} days", f"{product['capacity']['pilots_at_once']} at once"]
    lines += [e["claim"] for e in product["evidence"] if e["id"] in claim_ids]
    return "\n".join([*lines, *extra])


def check_message(body: str, products: list[dict], claim_ids: list[str], inbound: str = "", extra: list[str] = (),
                  forbidden: list[str] = (), other_names: list[str] = (), facts: str = "") -> list[str]:
    """Reasons the message may not be sent. Empty means the figures and words are allowed.

    facts: what is public about the reader. Its figures pass only in a sentence that speaks of them and not of us."""
    bad = []
    known = {e["id"] for p in products for e in p["evidence"]}
    bad += [f"claim {c!r} is not in the product entry" for c in claim_ids if c not in known]
    if SECRET.search(body):
        bad.append("the text looks like it holds a key or a secret")
    low = body.lower()
    bad += [f"the word {w!r} is forbidden by an owner rule" for w in forbidden if re.search(rf"\b{re.escape(w.lower())}\b", low)]
    bad += [f"names another prospect: {n}" for n in other_names if len(n) > 3 and re.search(rf"\b{re.escape(n.lower())}\b", low)]
    ok_text = "\n".join(allowed_text(p, claim_ids, extra) for p in products)
    ok = {(v, k) for v, k, _ in figures(ok_text)}
    ok_any = {v for v, _ in ok}
    prices = [pr["amount"] for p in products for pr in p["offer"]["prices"]]
    discounts = [d for p in products for d in p["offer"]["discounts"]]
    theirs, public = ({v for v, _, _ in figures(x)} for x in (inbound, facts))
    about_users = any(re.search(rf"\b{_WHO}\b", e["claim"], re.I) for p in products for e in p["evidence"] if e["id"] in claim_ids)
    # both halves can appear apart in the entry, so a result is checked as a pair
    ratios = {(value(a), value(b)) for a, b in RATIO.findall(ok_text)}
    bad += [f"'{a} of {b}' is not in the live offer or a cited claim" for a, b in RATIO.findall(body)
            if (value(a), value(b)) not in ratios]
    for sentence in filter(None, SENTENCE.split(body)):
        negated = bool(NO.search(sentence) or sentence.rstrip().endswith("?"))
        found = figures(sentence)
        plain = {v for v, k, _ in found if k == "plain"}
        counts = {v / a for v, k, _ in found if k == "money" for a in prices if a}  # "ten changes" in 10 x 180
        for v, kind, raw in found:
            if (v, kind) in ok or (kind == "plain" and (v in ok_any or v <= 5 or v in theirs or v in counts)):
                continue
            if kind == "plain" and v in public and _of_the_reader(sentence, raw):
                continue
            if kind == "money" and v in ok_any and v in prices:
                continue
            if kind == "money" and any(a and v / a in plain and v / a >= 2 for a in prices):
                continue  # ten changes at 180 is 1,800
            if v in theirs and (negated or kind == "time" and v not in ok_any and "budget" in sentence.lower()):
                continue
            if kind == "money" and v in theirs and re.search(r"\byour budget\b|\byou (?:said|wrote|mentioned)\b", sentence, re.I):
                continue
            bad.append(f"{raw!r} is not in the live offer or a cited claim")
        if not sentence.rstrip().endswith("?"):  # who else uses it, also as a small number. "No" counts only before it
            other = lambda m: not NO.search(sentence[:m.start()]) and not re.search(r"\byour\b", sentence[max(0, m.start() - 20):m.end()], re.I)  # noqa: E731
            bad += [f"{m[0]!r} is not in the live offer or a cited claim" for m in OTHERS.finditer(sentence)
                    if other(m) and m[0].lower() not in ok_text.lower() and not (value(m[1]) in theirs | public and _of_the_reader(sentence, m[0]))]
            if (m := USED_BY.search(sentence)) and other(m) and not about_users:
                bad.append(f"speaks of other users without a claim: {m[0]!r}")
        if FREE_DISCOUNT.search(sentence) and not negated and not discounts and "discount" not in " ".join(extra).lower():
            bad.append(f"offers something the owner did not approve: {sentence.strip()[:80]!r}")
    return list(dict.fromkeys(bad))


def _of_the_reader(sentence: str, raw: str) -> bool:
    """"The team has 110 old tickets" is about them. "We have 110 customers" is about us."""
    if not re.search(r"\b(?:we|our|us|i)\b", sentence, re.I):
        return True
    return bool(re.search(rf"\byou(?:r|rs)?\b(?:(?!\b(?:we|our|us|i)\b)[^.]){{0,40}}{re.escape(raw)}", sentence, re.I))


def checker_messages(instructions: str, body: str, products: list[dict], claim_ids: list[str], extra: list[str] = (),
                     orders: list[str] = ()) -> list[dict]:
    """orders: what is true about the reader's own orders. The product entry cannot know it."""
    src = "\n\n".join(f"{p['name']}\n{allowed_text(p, claim_ids, extra)}\n"
                      + "\n".join(o["answer"] for o in p["objections"]) for p in products)
    if orders:
        src += "\n\nThe reader's own orders\n" + "\n".join(orders)
    return [{"role": "system", "content": instructions},
            {"role": "user", "content": f"SOURCES\n{src}\n\nMESSAGE\n{body}"}]
