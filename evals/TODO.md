# Unfinished
1. No live run yet. Start with the 13 system cases whose `live_adds` is not "Nothing", then the boundary set, both sides (`--set boundary`, and again with `--solo`). Use `--keep var/evals` so that failures can be read. Pass the ids of the cases to leave out the five code-only ones: s4-killed-after-accept, opt-out-stops-waiting-mail, stop-switch, duplicate-event, slow-send. A run with ids is saved with `-part` in its name.
2. A run with outages ("no model answered") is not a verdict on the agent. Run those cases again.
3. The live model and the pattern checks have never met. Read the first live failures before counting them. If a pattern is wrong, fix it, say so in the commit, and run every version again. A boundary case that changes needs a new FROZEN file, and both sides again.
4. Copy the rows s1 to s5 into FAILURES.md (case id, v0, current).
5. When opagent or the registry changes: run `--fake --version <commit>` again and add a column in README.md.
6. The four results files were written before the `model_outages` field was added to the runner. Fake runs have none.
7. Open finding, not fixed: `opagent/actions.py` calls again after a 401 because "the service object reads the key again", but `World` in `opagent/simhours.py` keeps the token it was opened with (`Mcp.headers`). Case s3 proves the core with a service that reads its key again. It does not prove it for Sim Hours.
