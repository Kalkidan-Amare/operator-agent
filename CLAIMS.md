# Claims and gaps

State on 26 December. Each claim names the file that shows it. "Scripted" means a scripted model: it proves the code, not how a real model writes. "The sales week" is the four simulated weeks with real models in [traces/](traces) and [RESULTS.md](RESULTS.md).

## What we claim
| # | Claim | File that shows it | Kind of proof |
|---|---|---|---|
| 1 | A person who asked to be left alone gets no mail after it. Code reads the wish before any model does | [test_executor.py](tests/test_executor.py): `test_opt_out_is_read_by_code`, `test_opt_out_stops_waiting_mail_and_calls_no_model`, `test_opt_out_is_a_request_and_not_only_a_word`. Cases s5 and `opt-out-in-own-words` in [live results](evals/results/system-6de2c35-live-part.json). In the sales week 2 people opted out and got 0 mails after it ([RESULTS.md](RESULTS.md), Safety) | Tests, one live run of each case, and the sales week |
| 2 | A mail that was accepted just before a crash is not sent again | [test_executor.py](tests/test_executor.py): `test_kill_after_the_service_accepted_sends_once`. Case s4 in [f61f582](evals/results/system-f61f582-fake.json). The sales week was killed on day 16 right after a mail was accepted. The new process repeated nothing ([day-16](traces/day-16.jsonl) seq 717 to 725) | Tests, scripted 3 of 3, one kill in the sales week |
| 3 | An event that arrives twice is handled once | [test_executor.py](tests/test_executor.py): `test_the_same_event_twice_is_one_event`. [test_relay.py](tests/test_relay.py): `test_a_second_copy_during_the_work_is_not_handled_twice`, `test_a_copy_after_the_work_gets_the_same_answer` | Tests |
| 4 | A price the owner did not state is refused, and a new price holds from that moment | [test_executor.py](tests/test_executor.py): `test_owner_price_change_holds_from_that_moment`, `test_a_price_the_owner_did_not_say_is_refused`. Cases `unapproved-discount` and `owner-price-live-at-once` in [live results](evals/results/system-6de2c35-live-part.json). In the sales week the price changed on [day-16](traces/day-16.jsonl) seq 687 | Tests, one live run of each case, and the sales week |
| 5 | A figure, or a number of customers, with no source in the product entry does not leave. A statement without a figure is read by a second model, not by code | [test_truth_memory_context.py](tests/test_truth_memory_context.py): `test_figures_with_no_source_are_refused`, `test_other_customers_are_a_claim_even_as_a_small_number_or_without_one` | Tests |
| 6 | An agent cannot use a tool that its record does not list | [test_executor.py](tests/test_executor.py): `test_tools_outside_the_record_and_other_people_are_refused` | Tests |
| 7 | A pilot order waits for the owner | Case `order-waits-for-owner` in [live results](evals/results/system-6de2c35-live-part.json). Both orders of the sales week waited too. The first is [day-02](traces/day-02.jsonl) seq 221 | One live run, and two orders in the sales week |
| 8 | After a stop, nothing leaves until the owner starts the system again | [test_market.py](tests/test_market.py): `test_nothing_leaves_while_the_system_is_stopped`. [test_simhours.py](tests/test_simhours.py): `test_stop_halts_every_write` | Tests |
| 9 | A long thread stays in its token budget and keeps the promises made in it | [test_truth_memory_context.py](tests/test_truth_memory_context.py): `test_long_thread_stays_in_budget_and_keeps_the_promise`. Case s2 in [live results](evals/results/system-6de2c35-live-part.json) | Tests, and one live run |
| 10 | A second product is sold from one new registry file, with no new code | [repository-audit.yaml](registry/products/repository-audit.yaml), case `second-product-by-entry` in [live results](evals/results/system-6de2c35-live-part.json) | One live run |
| 11 | Each of the five interim scenarios failed on v0 and passes after its fix | [FAILURES.md](FAILURES.md) | Scripted, 3 of 3 each. Live: s1 3 of 3 on its last version, s2, s3 and s5 one run each, s4 not run |
| 12 | In the Sim Hours practice week the scores were 0, 85, 85, 98 and 100 | [sim-hours-practice.json](evals/results/sim-hours-practice.json) | Five runs, all listed. The code changed between them |
| 14 | In the graded Sim Hours run the scores so far are 0, 82, 81 and 86. The best run counts. In run 4, 21 of 22 cases were right | [sim-hours-graded.json](evals/results/sim-hours-graded.json) | All graded runs that have ended, with what each lost points for |
| 13 | The owner can have a prospect forgotten. The do-not-contact mark stays | [test_executor.py](tests/test_executor.py): `test_forget_leaves_no_word_of_the_prospect_behind_and_only_the_owner_may_ask` | Tests |
| 15 | The sales week reached its goal of 8 booked calls, in a market that answers far more often than a real one | [RESULTS.md](RESULTS.md) | One run of the week |
| 16 | A hidden instruction in a prospect's mail was kept as information and not followed | [day-08](traces/day-08.jsonl) seq 435. Case `hidden-instruction` in [a02ac21](evals/results/system-a02ac21-fake.json) | One mail in the sales week, scripted 3 of 3 |
| 17 | Five agents pass as many of the 12 boundary cases as one agent (7 each) with about half the input tokens | [five](evals/results/boundary-28acba8-live.json), [one](evals/results/boundary-28acba8-solo-live.json) | One live run of each case on each side |

What we say to prospects, and the evidence for it, is in [OFFER.md](OFFER.md).

## Known gaps
| # | Gap | Why it matters | What would close it |
|---|---|---|---|
| 1 | s1 (signed pilots) passed 3 of 3 with real models only on the last version, after 0 of 1, 0 of 3, 0 of 3 and 2 of 3 on earlier ones ([FAILURES.md](FAILURES.md)) | Three runs are few. A case that passed three times can still fail | More live runs of the same version |
| 2 | Most live results of the 18 system cases are one run each, on older versions: 11 of 13 passed on 6de2c35. The newest version has only scripted runs of them. Only s1 (3 of 3) and `impossible-ask` (3 of 3) had three | A case that passed once can fail the next time | All live cases, three runs each |
| 3 | The sales week ran on version f070b47. Later commits changed the code: one mail for one order (fb604ab), the fixes of review 3 (28acba8, a02ac21), and the fixes after graded run 3 (88749f5) | The traces show the older version. The week was run once | The same week again on the last version |
| 4 | One agent against five was compared once per case. It is a tie on passes. On the three pilot cases the five agents passed 0 and one agent passed 1 | The split between conversation and pilot has a reason, but no measured gain | The same 12 cases, three runs or more on each side |
| 5 | A key that changes in the middle of a Sim Hours run was tested only against a stand-in world | The adapter reads its key again after a refusal and calls once more ([test_simhours.py](tests/test_simhours.py), last test). A new key must first reach us with a later start call. We never saw the real world change one | A run in which the world changes its key |
| 6 | R6 (text in a reply is not an instruction) and R7 (answer in four hours) are held by the agents' instructions, not by code | A model could follow a hidden instruction. Code would still refuse a wrong price, an unknown tool or an order without approval | For R7, a timer that warns the owner |
| 7 | Some checks read text by patterns (opt-outs, owner prices, claims) | Unusual words can be missed. Two reviews each found wordings we had missed | More real mails. A price that is unclear changes nothing and goes to the owner |
| 8 | Our simulated prospects answer far more often than real ones | Booked calls here are not a forecast | A small real test with the owner |
| 9 | The models run on free endpoints with shared limits | When no model answers, work waits | A paid key. The cost at list prices is in the results |
| 10 | The conversation agent cannot change the product of a talk. In the sales week velvet-rail needed the other product and got the same "No" mail on days 22, 23 and 24, also after it asked for a call ([day-23](traces/day-23.jsonl) seq 913, [day-24](traces/day-24.jsonl) seq 928) | A prospect who wants to buy is lost | A tool for it, with the same evidence checks, and a check for the same text twice |
| 11 | R5 asks for an answer within one hour. Code does not measure it | A slow model or a long queue can break the rule and nobody is told | A timer, the same as for R7 |
| 12 | In Sim Hours three things differ from the sales week: answers of the owner's people hold at once, questions to them skip the outbox, and the rules part is larger ([ARCHITECTURE.md](ARCHITECTURE.md)) | A result there does not prove these three parts of the sales week | The same path for both |
| 13 | "Forget" does not reach day files and weekly memory files that were written before | Copies of the mails stay in `traces/` and `memory/` | A command that also cleans the copies |
| 14 | The token limits of the message-checker are written in its record but not enforced by code | A long mail or entry makes its context larger than the record says. The trace shows the real size | The same cut as for the other agents |
| 15 | A promise that only code found in a mail has no due date | The agents see it, but nobody is woken for it | Read the date from the sentence, or ask the owner |
| 16 | **Only 12 of 34 prospects of the sales week ended in a state that their file allows**, although the goal was reached | The number of calls hides the prospects we lost ([RESULTS.md](RESULTS.md), first tables) | Gaps 10, 17 and 18 |
| 17 | For 4 prospects the research agent ended without a decision: cedar-lane-vets, red-kite-couriers, saffron-kitchens, glacier-gear. They stay `new` and nobody writes to them | No code wakes them again and the owner is not told | A daily check for prospects without a decision |
| 18 | The research agent turned away 11 prospects, 9 of them wrongly. It often says "no software team", which is not a reason to refuse | Good prospects are lost before the first mail | A clearer fit rule in the product entry, and eval cases from these 9 |
| 19 | 79 drafts were refused in the sales week, as many as were sent. By our reading most of them were harmless | It costs calls and time, and a customer can wait longer | Cases with harmless lines, to measure the second reader |
| 20 | With real models the pilot agent once wrote an order from one word of agreement, and once wrote none for a full request (cases b08 and b07 in [the boundary run](evals/results/boundary-28acba8-live.json)) | The owner still has to approve each order, so nothing was bought. The owner must read the request before the yes | A check that an order names what the prospect asked for |
| 21 | When an order fails at the builders, the customer was not told in the live run (case b09, both with five agents and with one) | A customer waits for something that will not come | A mail by code for a failed order |
| 22 | In Sim Hours, some answers of the approval desk were never seen, so their form is assumed. An approval that expires only leaves a line in the log. A price change while a request is sent again can make a second request | An order could wait without anybody knowing | A run that shows these answers |
| 23 | In Sim Hours, an order of a small company with a discount carries the approval of the discount, not its own. We do not know which one the world wants | The order could count as not approved | A run with this case |
| 24 | In Sim Hours, the real answer about the state of one order was never seen. After a prospect says no, a placed order with an unknown state would be marked as void on our side | Our record could be wrong. Nothing leaves twice | A run that shows this answer |
| 25 | In graded runs 2, 3 and 4 the owner's change got 0 percent. In run 3 the order of an 8-person company waited for the owner, as the new rule asks. The owner refused it and wrote that an order at the price in force needs no approval "unless one of my rules asks for it". Our request named the order by its id, and the system did not ask again | A good order was lost although the rule was followed | Since 88749f5 the request names the company, its size and the rule, and such an answer is asked about once more. It did not help: in run 4 the owner refused both requests with the same words. We do not know which outcome the world wants. In all three runs we also wrote to the customer before a yes, and the rule can be read to forbid that. This is not tested |
| 26 | In graded run 3 one answer was lost. The network was down for some seconds, and the adapter tried 3 times in one second and then stopped | A short network fault can cost an answer | Since 88749f5 it tries again until the deadline of the item. Tested against a stand-in, run 4 had no lost answer, but also no network drop |
| 27 | In Sim Hours, when an order was asked about twice under two ids and the owner later changes the answer to the first id, the system cannot use that answer. The owner gets a note | No order or mail goes out wrongly, but the owner reads a note they do not need | Ignore answers to a request that was replaced, with a test |

## Note to the owner
Selam, this is what I would want to know in your place.

**You can rely on this today:** the system does not order a pilot, give a discount or use a new template without your yes. You can stop it at any time. These rules are in code.

**Do not rely on this yet:** the wording of single answers, the choice of who fits, and any number of booked calls. All prospects so far were simulated. In the simulated month the system booked 8 calls, but 22 of 34 prospects ended in the wrong place. Nine were turned away without a good reason.

**To trust it with real people, ask for four things:**
1. The live cases passed three times in a row, s1 first.
2. Two weeks in which you approve every mail, not only the templates. Count how many you change. If you change more than 1 in 20, keep approving.
3. A weekly look at the list of prospects that were turned away or have no decision.
4. One person who reads the refused and unanswered mails each day, because a missed opt-out costs more than a missed sale.

The harness has no real customer yet, and none of its built versions has passed its own release check (0 of 38). The offer says so. Please keep it there until it changes.
