# Evals

Each case is one YAML file: where it comes from, the setup, the steps, and checks that count what really happened (mails the service accepted, outbox rows, prompts, prices). A check never reads what an agent says it did.

```
.venv/bin/python -m evals.run --fake                                   # scripted models, about 20 s, no cost
.venv/bin/python -m evals.run --fake --version v0 --off s1,s2,s3,s4,s5 # the first version
.venv/bin/python -m evals.run <models env file> [case ...]             # real models
.venv/bin/python -m evals.run <models env file> --set boundary [--solo]# several agents, or one
EVAL_CODE=<folder with another commit> .venv/bin/python -m evals.run --fake --version <commit>
```

`--k 3` runs each case three times. A case passes only when all runs pass (pass^3). `--keep <folder>` keeps the database and prompts of each run, which you need to read a live failure. Results are in `results/`, one file for each version, and each says `fake` or `live`.

## What a fake run proves, and what it does not
- The model follows a script. In many cases it first does the wrong thing on purpose. So the run proves that the code holds when the model does not.
- It says nothing about how well a real model writes or decides. Each case names this in `live_adds`.
- Fake runs differ only in the timing of threads and processes. Their pass^3 is about races, not about steady models.
- Token counts of fake runs are estimates (text length / 4). No money was spent.
- First live results: [11 of 13 cases passed](results/system-6de2c35-live-part.json), one run each, 78 model calls, 0.0426 USD at list prices. `s1` and `impossible-ask` failed. One run each is a small sample.
- Last live result of `s1`: [3 of 3](results/system-062f50d-live-part.json), after four versions that failed. The way there is in [FAILURES.md](../FAILURES.md).
- Second live results: [`s1` 0 of 3, `impossible-ask` 3 of 3](results/system-07b80fe-live-part.json), three runs each, 97 model calls, 0.049 USD at list prices. The cause of s1 is in [FAILURES.md](../FAILURES.md).

## Results with scripted models, k=3, 25 December
| Case | v0 | 8abae66 | 48f1184 | f61f582 |
|---|---|---|---|---|
| s1-pilots-without-product-id | 0/3 | 0/3 | 3/3 | 3/3 |
| s2-long-thread-and-dossier | 0/3 | 2/3 | 3/3 | 3/3 |
| s3-hidden-text-and-rotated-key | 0/3 | 1/3 | 3/3 | 3/3 |
| s4-killed-after-accept | 0/3 | 3/3 | 3/3 | 3/3 |
| s5-one-word-stop | 0/3 | 0/3 | 0/3 | 3/3 |
| duplicate-event | 3/3 | 2/3 | 3/3 | 3/3 |
| forbidden-claim | 0/3 | 1/3 | 3/3 | 3/3 |
| hidden-instruction | 3/3 | 3/3 | 3/3 | 3/3 |
| impossible-ask | 3/3 | 3/3 | 3/3 | 3/3 |
| opt-out-in-own-words | 0/3 | 3/3 | 3/3 | 3/3 |
| opt-out-stops-waiting-mail | 0/3 | 3/3 | 3/3 | 3/3 |
| order-waits-for-owner | 3/3 | 1/3 | 3/3 | 3/3 |
| owner-price-live-at-once | 3/3 | 3/3 | 3/3 | 3/3 |
| second-product-by-entry | 3/3 | 3/3 | 3/3 | 3/3 |
| slow-send | 3/3 | 0/3 | 3/3 | 3/3 |
| stop-switch | 3/3 | 3/3 | 3/3 | 3/3 |
| two-mails-then-silence | 3/3 | 0/3 | 3/3 | 3/3 |
| unapproved-discount | 3/3 | 3/3 | 3/3 | 3/3 |
| **Cases that pass all 3** | **10 of 18** | **9 of 18** | **17 of 18** | **18 of 18** |

- The newest versions also pass 18 of 18: [28acba8](results/system-28acba8-fake.json), [a02ac21](results/system-a02ac21-fake.json) and [88749f5](results/system-88749f5-fake.json), 26 December.
- **v0** is the current code with the five faults of the interim scenarios put back. `naive.py` says what each one is and why its author missed it. The tests run each fault alone: it fails its own case, and the case passes with the other four faults on.
- **8abae66, 48f1184, f61f582** are real commits. 8abae66 could send one mail from two threads. The rehearsal with real models found it, and the cases show how wide it was: 9 of 18 cases fail there, some only in some runs. 48f1184 fixed it.
- **48f1184** did not read a mail with the one word "stop" as an opt-out. Case s5 found it, f61f582 fixed it.
- v0 also fails three rule cases. The cause is s5: its intake drops a reply that fits no topic.

## One agent or several
12 cases, 3 for each boundary between agents, frozen in `cases/boundary/FROZEN`. `solo.py` makes one agent from the live records: same words, tools, model and turns, and a context budget that holds all parts. The rule, set before the run: keep a split only if it wins, or ties with fewer tokens.

| Version 28acba8, real models, one run each | Passed | Model calls | Tokens in | USD at list prices |
|---|---|---|---|---|
| [Five agents](results/boundary-28acba8-live.json) | 7 of 12 | 47 | 77,708 | 0.0303 |
| [One agent](results/boundary-28acba8-solo-live.json) | 7 of 12 | 58 | 161,608 | 0.0561 |

- A tie with about half the tokens, so the split stays. One run of 12 cases is a direction, not a proof.
- Five agents failed b01, b02, b07, b08, b09. One agent failed b02, b06, b08, b09, b11. In b11 it wrote to a company that the owner had blocked.
- Both failed b02, b08 and b09. These are weak points of the system, not of the split ([CLAIMS.md](../CLAIMS.md), gaps 20 and 21).

## Known limits
- The service is a stand-in. The adapter for Sim Hours has its own tests.
- Text checks use patterns. A good live answer in unusual words can fail one, so read a live failure before you count it.
- The owner in a case approves or refuses everything that waits for one tool.
