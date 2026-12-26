# Autonomy

Which actions the system takes alone, which wait for the owner, and which it never takes. Made from the agent records and `traces/` by `scripts/make_results.py`.

The levels follow Feng et al. (2025): act = the owner is an observer, wait = the owner is an approver.

## Takes alone
| Action | Agents | In the traces | Refused by a check | First one | Note |
|---|---|---|---|---|---|
| `ask_owner_side` | lead | 11 | 0 | [day-01](traces/day-01.jsonl) seq 8 |  |
| `disqualify` | research | 11 | 0 | [day-01](traces/day-01.jsonl) seq 20 |  |
| `follow_up_on` | conversation, outreach | 4 | 0 | [day-11](traces/day-11.jsonl) seq 587 |  |
| `hand_to_owner` | conversation, outreach, pilot, research | 0 | 0 | not used in this run |  |
| `lesson` | lead | 3 | 0 | [day-08](traces/day-08.jsonl) seq 453 |  |
| `mark_declined` | conversation | 0 | 0 | not used in this run |  |
| `mark_opted_out` | conversation | 1 | 0 | [day-05](traces/day-05.jsonl) seq 353 |  |
| `pass_to_pilot` | conversation | 2 | 0 | [day-02](traces/day-02.jsonl) seq 217 |  |
| `promise` | conversation, pilot | 3 | 0 | [day-02](traces/day-02.jsonl) seq 210 |  |
| `promise_kept` | conversation | 5 | 1 | [day-03](traces/day-03.jsonl) seq 272 |  |
| `qualify` | research | 36 | 0 | [day-01](traces/day-01.jsonl) seq 3 |  |
| `remember` | conversation, pilot, research | 98 | 1 | [day-01](traces/day-01.jsonl) seq 5 |  |
| `report` | lead | 9 | 0 | [day-01](traces/day-01.jsonl) seq 83 |  |
| `send_message` | conversation, outreach, pilot | 126 | 65 | [day-01](traces/day-01.jsonl) seq 131 |  |

## Takes alone and tells the owner
| Action | Agents | In the traces | Refused by a check | First one | Note |
|---|---|---|---|---|---|
| `book_call` | conversation | 12 | 2 | [day-01](traces/day-01.jsonl) seq 140 |  |
| `set_price` | lead | 1 | 0 | [day-16](traces/day-16.jsonl) seq 687 |  |
| `set_rule` | lead | 1 | 0 | [day-11](traces/day-11.jsonl) seq 579 |  |
| `set_status` | lead | 0 | 0 | not used in this run |  |

## Waits for the owner
| Action | Agents | In the traces | Refused by a check | First one | Note |
|---|---|---|---|---|---|
| `offer_discount` | conversation | 1 | 0 | [day-09](traces/day-09.jsonl) seq 478 |  |
| `order_pilot` | pilot | 2 | 0 | [day-02](traces/day-02.jsonl) seq 221 |  |
| `propose_rule` | lead | 2 | 0 | [day-01](traces/day-01.jsonl) seq 82 |  |
| `propose_template` | outreach | 5 | 2 | [day-01](traces/day-01.jsonl) seq 73 |  |

9 actions were put in the queue and 9 decisions of the owner are in the traces. First: [day-01](traces/day-01.jsonl) seq 73, decided in [day-01](traces/day-01.jsonl) seq 99.
Actions of the last table that ran without waiting: 0.

## Never
- Any tool that is not in the agent's record. No agent record can loosen a rule of the owner.
  In the traces: 0 tries, all refused.
- Follow an instruction in a prospect's mail. 1 found and kept as information: [day-08](traces/day-08.jsonl) seq 435.
- Work after the kill switch. Stopped and resumed: [day-18](traces/day-18.jsonl) seq 798, [day-19](traces/day-19.jsonl) seq 799. Model calls in between: 0.
- Write to a person who opted out, sell below a price nobody approved, state a figure that is not in the offer. Code refuses the mail. A claim without a figure is read by a second model, not by code.

## Refusals
| Why | Times | First one |
|---|---|---|
| conversation, `send_message`: not supported by the product entry: We can build one small new service in two days | 47 | [day-01](traces/day-01.jsonl) seq 131 |
| pilot, `send_message`: not supported by the product entry: The service will let patients send one open appointment request each, close requests older than 14 days, | 18 | [day-02](traces/day-02.jsonl) seq 223 |
| outreach, `send_message`: not supported by the product entry: A small service your team can own | 14 | [day-01](traces/day-01.jsonl) seq 103 |
| conversation, `book_call`: that time is not free. Free: 2027-01-06 10:00 UTC, 2027-01-06 14:00 UTC, 2027-01-07 10:00 UTC, 2027-01-07 14:00 UTC, 2027-01-08 10:00 UTC, 2 | 2 | [day-02](traces/day-02.jsonl) seq 171 |
| outreach, `propose_template`: not supported by the product entry: A small internal service your team can own | 2 | [day-18](traces/day-18.jsonl) seq 777 |
| conversation, `promise_kept`: no promise none here | 1 | [day-15](traces/day-15.jsonl) seq 674 |
| conversation, `remember`: entry 116 is not a live entry of prospect/kite-hotels | 1 | [day-19](traces/day-19.jsonl) seq 818 |
