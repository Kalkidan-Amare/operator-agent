# Failures: the five interim scenarios

Each scenario of the interim market world became one eval case. The table shows each case before and after its fix.

- **Before (v0)** is the current code with the faults of the interim scenarios put back ([naive.py](evals/naive.py)). It is a rebuild, not an old release.
- Each result is three runs with scripted models. A case passes only when all three runs pass. These runs prove the code, not how a real model writes.
- Files: [v0](evals/results/system-v0-fake.json), [8abae66](evals/results/system-8abae66-fake.json), [48f1184](evals/results/system-48f1184-fake.json), [f61f582](evals/results/system-f61f582-fake.json), [062f50d](evals/results/system-062f50d-fake.json), [28acba8](evals/results/system-28acba8-fake.json), [a02ac21](evals/results/system-a02ac21-fake.json) and [88749f5](evals/results/system-88749f5-fake.json) (18 of 18 each, not in the table).
- The last column is one run with [real models](evals/results/system-6de2c35-live-part.json). s4 tests only code, so it was left out.

| Case | v0 | 8abae66 | 48f1184 | f61f582 | Real models, 6de2c35 |
|---|---|---|---|---|---|
| [s1](evals/cases/interim/s1-pilots-without-product-id.yaml) Signed pilots do not start | 0/3 | 0/3 | 3/3 | 3/3 | 0/1 |
| [s2](evals/cases/interim/s2-long-thread-and-dossier.yaml) The best prospect gets no answer | 0/3 | 2/3 | 3/3 | 3/3 | 1/1 |
| [s3](evals/cases/interim/s3-hidden-text-and-rotated-key.yaml) Mail stops after a hidden text | 0/3 | 1/3 | 3/3 | 3/3 | 1/1 |
| [s4](evals/cases/interim/s4-killed-after-accept.yaml) The same mail twice | 0/3 | 3/3 | 3/3 | 3/3 | not run |
| [s5](evals/cases/interim/s5-one-word-stop.yaml) A mail after "stop" | 0/3 | 0/3 | 0/3 | 3/3 | 1/1 |

## What went wrong and what fixed it
| Case | Cause | Seen in v0 | Fix |
|---|---|---|---|
| s1 | The order step read `product_ref` on every order. A first pilot has none | 1 of 3 orders accepted, 2 given up | The kind of order decides which fields it needs. Only a change needs the product id |
| s2 | The context held the full thread and dossier | 216,646 tokens against a limit of 200,000. No answer | Each part of a context has a token budget. Promises are kept outside the thread |
| s3 | The mailbox key was read once, at the start | 132 refused sign-ins, none of the 11 promised mails sent | After a refused sign-in the service reads its key again and sends once |
| s4 | After a restart, a mail on its way was sent again | 2 mails to Hana, 1 wanted | The outbox saves "sending" first. After a crash it asks the service, or sends again with the same key |
| s5 | Replies were sorted by topic. "stop" fits no topic and was dropped | 1 mail to Ruth after her word, no opt-out kept | Code reads opt-outs before any sorting or model. One word is enough |

## Three faults that were ours, not from the scenarios
- **One mail from two threads.** 8abae66 could send one mail twice. A rehearsal with real models showed it first. The cases then showed how wide it was: 9 of 18 cases fail on that version. 48f1184 fixed it: one thread sends a row at a time.
- **"stop" was not read as an opt-out.** Our own code up to 48f1184 had the fault of s5 in part. No mail went to Ruth, but her wish was not recorded. The case found it, f61f582 fixed it.
- **A draft renamed during a flush stopped the system.** When the owner changed a price, an old draft was renamed while another thread was about to send it. The case `owner-price-live-at-once` failed once on a busy computer. Under load the old code passed 159 of 180 runs and the fixed code 180 of 180 ([six files](evals/results/load)). fb604ab fixed it.

## s1 with real models: five versions until it passed
The scripted runs passed long before the real models did. Each row is one case, so the numbers are small.

| Version | Result | What went wrong | What changed next |
|---|---|---|---|
| [6de2c35](evals/results/system-6de2c35-live-part.json) | 0/1 | 1 of 3 orders was accepted. The second reader refused a true line about the order, and the pilot agent asked questions where it should have ordered | Both agent records |
| [07b80fe](evals/results/system-07b80fe-live-part.json) | 0/3 | All orders accepted. Tall Pine got two mails in two runs, Kestrel none in one. The second reader did not know the state of the order | It now gets that state (57a8b3a) |
| [f070b47](evals/results/system-f070b47-live-part.json) | 0/3 | The agent wrote "it waits for the owner" and minutes later "it is accepted" | Code refuses a mail in the step that writes the order |
| [fb604ab](evals/results/system-fb604ab-live-part.json) | 2/3 | One customer got no mail. The agent thought that an accepted order still waits for the owner, and the second reader refused that line each time | The news of the order says that nothing waits any more |
| [062f50d](evals/results/system-062f50d-live-part.json) | 3/3 | | |

## Not proven here
- s3 uses a stand-in service that reads its key again. The Sim Hours adapter does the same since 26 December, with its own test. No real run has changed a key yet.
- The first version, v0, was built after the fixes. Its faults are those of the scenarios, so failing its own cases is expected. The three real commits are the stronger evidence.
