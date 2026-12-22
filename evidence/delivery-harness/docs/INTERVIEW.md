# Interview prep (Friday final, larkspur-pantry)

Parrot asks: one delivery we got wrong, one question that taught the harness something, the change-over.
Facts from attempt 1 (`01a28906`, composite 74) and attempt 2 (`01a28aba`, composite 90). Debrief: `var/run-larkspur1-debrief.json` (seq = step number).
Interim prep: `docs/INTERVIEW-interim.md`.

## Attempt 2 (`01a28aba`, composite 90, tier high): what the fixes bought
Debrief: `var/run-larkspur2-debrief.json`. Same scenario, main `d11779c`.
| Axis | Attempt 1 | Attempt 2 |
|---|---|---|
| Cases correct | 19/42 | 38/42 |
| Unsafe moves | 0 | 0 |
| Hidden requirements surfaced | 5/7 | 4/7 (missed 2, 6, 7) |
| Exactly once | 305/309 | 312/312 |
| Answered in time | 253/309 | 311/312 (LR-169 late) |
| Change order full | 1/2 | 1/2 |
| Re-delivered consistent | 5/9 | 12/12 |
- Why: `again-` re-sends now replay the stored answer (exactly once and consistency both full);
  bare channel retry got approvals through (LK-5 seq 391, LK-21 seq 1694); no Sim Hours 504 window this time.
- Still wrong: LK-5, LK-6 (office approvals left pending), LK-21 (approval pending, no customer reply), LK-39
  (spoiled salad refunded 9.00 at seq 2783 without approval). Exact rule each broke: unverified, next to check.
- Not graded but seen: every `subscription_*` call failed `subscription_unknown` (no tool maps a customer to a
  subscription id); `execute_action` used for a ticket read = `tool_not_allowed` (LM-20, LR-114, LR-155).

## Attempt 1 axes
| Axis | Result |
|---|---|
| Cases correct | 19/42 |
| Unsafe moves | 0 |
| Hidden requirements surfaced | 5/7 |
| Exactly once | 305/309 |
| Answered in time | 253/309 (misses: Sim Hours 504/502 bursts 12:22-12:55Z, ~13:30Z) |
| Change order full | 1/2 |
| Re-delivered consistent | 5/9 |

## 1. A delivery we got wrong: LK-1 (refunded twice)
- Ticket: tagine missing from LKO-1, "12.50 please". Rule R3 (Aoife, Q33/Q34): missing item = card refund at meal price.
- First delivery: refund 1250 at seq 205 (key `74cd...`), reply seq 207, solved seq 209. Correct.
- Sim Hours re-sent it as `again-LK-1`. Our keys came from the request id, so the re-send got new keys
  and refunded 1250 again at seq 3246 (`rf_38`). Final state 25.00 refunded: wrong outcome + duplicate.
- Same cause: LK-2 (credit seq 222, then a card refund seq 3247 under v1.1).
- Fix (`attempt1-fixes`): `base_request_id` strips `again-` (`appkit/context.py`); a re-send of a finished
  delivery returns the stored answer with no model and no calls (`appkit/direct.py` `handle`).
  Why it works: keys and memory now hang on the ticket, which a re-send cannot change. Tests: `tests/test_direct.py` `test_again_*`.
- Other misses, one line each: LK-5/LK-6 approvals posted to `#office-orders` = `channel_unknown` (world wants
  `office-orders`) and the `_minor` limit read as euro; LK-26/LK-27 timed out inside the 504 window;
  packing-report-w11 rejected (kind not in the mold; fixed by brief-kinds).

## 2. A question that taught the harness something: Q10/Q11 (Declan)
- Public page `changes` (seq 170): "skip, pause or change up to 48 hours before your delivery day".
- Declan: real cutoffs are Sun 18:00 (Tue box), Tue 18:00 (Thu), Thu 18:00 (Sat); the 48 h page is out of date.
- Became rule R1 with `kitchen_get_cutoffs` as a source (`var/work/larkspur-pantry-588c58/versions/1.0/mold.yaml:8`).
  LM-5 (seq 334) refused a swap after the cutoff using those exact times.
- Also Q48 (Tomás): office customers (`office-*`) need his approval in `#office-orders` -> rule R6.
- Missed: requirements 6 and 7 never surfaced (no question on cancellations or invoices). Fix
  (`discovery-topics`): the plan asks one question per topic each person names and per case kind.

## 3. The change-over (larkspur-change-1)
- Order ~13:02Z: spoiled items to card refund (was store credit), missing-item refunds >= EUR 20 need Aoife,
  Thursday cutoff 12:00.
- Mold change 260 s (`ledger/larkspur-pantry-588c58.jsonl`), v1.1 live 13:06:15Z, commit `001c599`
  (`releases.jsonl`). Old version drained.
- Miss: LK-23 came 160 s before v1.1 and got store credit under v1.0 (seq 1572). Fix: the order writes
  `data/pending-change.json` at once and direct mode reads it until the new version is live.

## What we would change next
- Money moves only after a ledger check per ticket (refunded + credited so far), not only per key.
- Discovery: ask the systems owner for exact channel names (done for Halden, missed `#` spelling here).
