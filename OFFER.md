# The offer

Made from `registry/products/` by `scripts/make_docs.py`. Do not edit it by hand: change the entry and run the script.
The agents read the same entries, live, before each step.

## Delivery harness (`delivery-harness`, version 1, live)

**What it delivers:** One small new service built from a written request, then changes to that service, each released with a record.

**For whom:** Small software teams that need a small internal tool or service and have nobody free to build it.

| Price | Amount | Per | Includes |
|---|---|---|---|
| change | 180 USD | accepted change | One change to a service the harness built. Paid only when accepted. |
| pilot | 900 USD | pilot | One small new service and five accepted changes to it |

Discounts: none approved.

Terms:
- A pilot starts after the owner approves the order
- The customer accepts or rejects each change
- At most 1 at the same time, 2 days lead time

| What we claim | Claim id | Evidence | Measured |
|---|---|---|---|
| Calls to the front door are signed. A bad or old signature is refused. | `signed-calls` | [test_auth.py](evidence/delivery-harness/tests/test_auth.py), line 28 | 2026-12-18 |
| In our tests, an approval that arrives twice leads to one refund. | `no-double-refund` | [test_direct.py](evidence/delivery-harness/tests/test_direct.py), line 89 | 2026-12-18 |
| In our tests, a refund above the limit without approval is refused by code. | `money-limit` | [test_direct_money.py](evidence/delivery-harness/tests/test_direct_money.py), line 28 | 2026-12-18 |
| In our tests, when one model provider is down the harness uses another. | `model-fallback` | [test_model_fallback.py](evidence/delivery-harness/tests/test_model_fallback.py), line 31 | 2026-12-18 |
| In our latest graded simulation, the service it built got 38 of 42 cases right. An earlier attempt at the same scenario got 19 of 42. | `latest-run` | [graded-run-summary.json](evidence/delivery-harness/graded-run-summary.json), axis outcome_correctness; earlier-run-summary.json for the earlier attempt | 2026-12-18 |
| In the latest graded simulation, 312 of 312 deliveries were handled once, and 311 of 312 in time. | `exactly-once` | [graded-run-summary.json](evidence/delivery-harness/graded-run-summary.json), axes exactly_once and availability | 2026-12-18 |
| It has released 16 change orders in test runs: 4 in graded simulations and 12 in local practice. | `changes-released` | [release-counts.json](evidence/delivery-harness/release-counts.json), releases.jsonl | 2026-12-18 |

What it does not do, and what is not proven:
- It changes only services it built. It does not work on a customer's existing code or backlog.
- No real customer has used it. All results come from simulations of two client scenarios.
- No built version has passed its own release check yet (38 runs, 0 passed). Releases use a shared, tested runtime with the customer's rules.
- The latest graded run had 4 wrong outcomes in 42 cases, one of them a refund without approval.
- It does not take over on-call work, move live patient data or promise a same-day launch.

## Repository audit (`repository-audit`, version 1, live)

**What it delivers:** A two-page report on one code repository, with each finding linked to a file and one thing to fix first.

**For whom:** Teams with an existing backlog that want to know where the risk is before they add people or tools.

| Price | Amount | Per | Includes |
|---|---|---|---|
| audit | 350 USD | report | One repository and one report. No code is changed. |

Discounts: none approved.

Terms:
- A person writes the report. It is not made by the delivery harness.
- At most 2 at the same time, 5 days lead time

| What we claim | Claim id | Evidence | Measured |
|---|---|---|---|
| We can share a sample report, written on our own harness, so you can see the form. | `sample-report` | [sample-audit.md](evidence/repository-audit/sample-audit.md), whole file | 2026-12-23 |

What it does not do, and what is not proven:
- No customer has bought an audit yet.
- It is not a security certification or a penetration test.
- It does not change any code.
