# Sample audit: the delivery harness itself

Written from the harness repository's own records (`../delivery-harness/`, commit in its `SOURCE.md`).
It shows the form of the report. No customer has bought an audit yet.

| # | Finding | Where | Why it matters |
|---|---|---|---|
| 1 | No built version passed its own gate: 38 runs, 0 passed | `RESULTS.md`, row `gate` | Releases ran in direct mode, so the generated code is not proven |
| 2 | Two change orders at the same time: the second overwrites the note of the first | `CLAIMS.md`, Gaps | A change can be missed |
| 3 | The host is a free tunnel whose address can change | `CLAIMS.md`, Gaps | Calls can fail with no code change |
| 4 | Model cost inside the apps is not in the ledger | `CLAIMS.md`, Gaps | The cost per change is understated |

First thing to fix: finding 1. Until a gate passes, a customer has only the graded runs to go by.
