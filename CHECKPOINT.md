# Checkpoint
Goal: Week 3 operator agent | Acceptance: `../../brief/week3-operator-agent-brief.md` lines 40-64, 157-200; `../PLAN.md`
Phase: units | Branch: core-executor (main is at 7374de8)
## Units
- [x] store, registry, clock, models, truth, memory, context (main)
- [~] policy, actions with outbox, executor, 7 agent record files, `tests/test_executor.py`: written, 48 tests pass, 3 fail
- [ ] independent review, `market/` simulator and owner script, evals s1-s4, live model calls, Sim Hours adapter, documents
## Next actions (exact, in order)
The causes below come from reading the code; no fix has been tried.
1. Opt-out miss, a real bug: "Stop writing to me." is not caught. In `OPT_OUT` (`opagent/policy.py`) the negative lookahead after `stop ...ing` backtracks over the optional "to " and `[A-Z]` matches "t" because of re.I. Rewrite that branch; add "Stop writing to me." to the parametrized test.
2. Old price passes after a change, a real bug: the third fit sign in `registry/products/delivery-harness.yaml` says "900 USD or more", and `allowed_text` in `truth.py` accepts fit-sign figures. Take the price out of the fit sign, so it lives in the offer only.
3. Kill-switch test is too broad: `update_record` left before the switch was thrown. Assert that nothing leaves after the stop and that no send_message left.
4. Run `.venv/bin/python -m pytest -q`; all green, then a review by another agent, then merge to main.
5. Build `market/` and the evals (PLAN.md).
## Running services
- none
## Paused
- 2026-12-23 by user: "Let's pause all sessions"
