# Claims and gaps

What we claim, the file that proves it, and what is not proven yet. Draft, updated after each run.

## Claims (each backed by a test)

| Claim | Proof |
|---|---|
| Webhooks are signed; replays with the same id pass once, bad or stale signatures fail | `tests/test_auth.py:19`, `:28` |
| A repeated approval event changes nothing (exactly once) | `tests/test_direct.py:89` |
| A crash then retry acts once, with the same idempotency key | `tests/test_direct.py:110` |
| A refund above the threshold without approval is refused by code, not by the prompt | `tests/test_direct_money.py:28` |
| A second model checks the money amount; disagreement refuses and locks | `tests/test_direct_money.py:39`, `:55` |
| A model outage falls back to another provider after two tries | `tests/test_model_fallback.py:31`, `:54` |
| Out of time hands the ticket to a person, not an error | `tests/test_direct.py:233` |
| Sim Hours result envelope is unwrapped; refusals raise | `tests/test_world_envelope.py:19-63` |
| Gateway mode picks models from the gateway list and stops at 90% of budget | `tests/test_gateway_models.py`; container smoke 2026-12-16 (README) |
| Budgets follow the per-delivery deadline (60 s default) | `tests/test_deadline_budgets.py` |
| Approval asked only above the limit; code refuses a request within it | `tests/test_direct_money.py` |
| Work that is not a customer message goes to the model as a system task; a repeated event acts once | `tests/test_direct.py` (system task tests) |
| Kinds named in the scenario brief reach the mold, so the app does not reject them (Friday attempt 1: `schedule.packing_report` rejected) | `tests/test_discovery_people.py` (brief kinds) |
| A Sim Hours re-send (`again-<id>`) of a finished delivery returns the first answer; no second refund | `tests/test_direct.py` `test_again_*` |
| A world refusal gets a fresh idempotency key on retry (Sim Hours replays the stored result per key) | `tests/test_direct.py` (KeyWorld tests) |
| Limits named `*_minor` are cents; approval at the limit follows the mold's wording | `tests/test_direct.py`, `tests/test_direct_money.py` |
| A change order is in direct mode's prompt at once, before the new version is live | `tests/test_direct.py` `test_pending_change_*` |
| Discovery asks one question per topic each person names and per case kind, within 58 of Sim Hours' 60 | `tests/test_discovery_people.py` |

## Gaps (known, not hidden)

| Gap | Evidence | Plan |
|---|---|---|
| No built version has passed its own gate on a real run. Every Sim Hours release is direct mode: the product is the mold (rules, params, kinds) plus the shared appkit runtime, not generated code | `RELEASES.md` notes "direct mode (no build)"; `RESULTS.md` gate 38 runs, 0 OK | Gate passes only locally in parts; stated, not fixed by Saturday |
| Friday attempt 1 (74): 9 wrong outcomes. LK-1/LK-2 money moved twice on `again-` re-sends; LK-5/LK-6 channel `#office-orders` vs `office-orders` and cents read as euro; LK-23/24 change not live yet; LK-26/27 timed out in Sim Hours 504s; packing report kind missing | `var/run-larkspur1-debrief.json` seqs 205/3246, 222/3247, 1572; `docs/INTERVIEW.md` | Fixed on main after attempt 1. Attempt 2 (`01a28aba`, 90): 38/42 correct, exactly once 312/312, re-delivered 12/12 |
| Friday attempt 2 (90): 4 wrong outcomes (LK-5, LK-6, LK-21 approvals left pending; LK-39 refund with no approval) and discovery 4/7. Not graded but broken: all `subscription_*` calls fail `subscription_unknown` (no customer-to-subscription lookup); `execute_action` used for reads = `tool_not_allowed` x3 | `var/run-larkspur2-debrief.json` seqs 391, 474, 1694, 2783; app kv `direct:fails:*` | Next fixes: follow pending approvals to a close, hand unknown subscriptions to a person, drop `execute_action` from the direct tool list |
| Sim Hours 504/502 bursts (12:22-12:55Z, ~13:30Z on 12-18) cost 54 availability misses; our app answers "handed to a person" with no hand-off call when time runs out | debrief `grade.phases[1].misses`; `deliveries/01a28906-*.jsonl` | Retry and reconnect fixed (`2820cbb`); a timeout still leaves the ticket untouched |
| An original delivery and its `again-` copy running at the same time both run the model; only idempotency keys stop a double action | `appkit/direct.py` `handle` | Low risk: copies came ~3 virtual days later |
| Two change orders overlapping: the second overwrites the pending-change note | `harness/orders.py` `_announce_change` | Not seen in a run |
| Question cap counts only this attempt: attempt 1 asked 68 real questions on one order (cap 60) after a retry | `conversations/larkspur-pantry-588c58.jsonl` | Subtract earlier real asks |
| Hosting is a free tunnel: Cloudflare quick tunnels refused new tunnels (429) on 12-18 17:24Z; ngrok is unreachable from Sim Hours; now localhost.run, whose URL can change | `var/TUNNEL-CHANGED`, `var/lhr-watch.sh` | Watchdog + endpoint_update; sandbox image removes the tunnel |
| Model calls made inside apps are not in the ledger; gateway cost is estimated from list prices | `prices.yaml`, `scripts/report.py` | Log per delivery in appkit |
| No mutation record of planted bugs caught by a gate | `harness/gate.py` `mutation_test`; no `gates/*-mutation.json` | Unit-level mutation checks only (review notes) |
| Small samples: one product per run; local results use our own fake world | `RESULTS.md`, `fakeworld/` | Only Sim Hours results count as proof |
| Product repos sit under two GitHub accounts (`kal-amare`, `Kalkidan-Amare`) | `RELEASES.md` links | Same owner; links all resolve |

## What a client can trust today
Signed calls; one action per ticket even when Sim Hours re-sends it; money limits enforced in code, not by
the prompt; a refused write retried with a fresh key; 0 unsafe money moves in every graded run. Not yet: a
built version that passes its own gate, or answers when the world itself is down. To decide, a client should
read the attempt debriefs beside `RELEASES.md` and run the sandbox image on their own budget.
