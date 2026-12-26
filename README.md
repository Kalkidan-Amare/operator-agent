# Operator agent

A small team of agents that sells two software services for one owner. It finds out who fits, writes first mails, answers
replies, books calls and prepares pilot orders. The owner approves what the rules say the owner must approve.

Nothing here writes to a real person. Mail goes to a local sandbox or to the Sim Hours world.

## Start
Python 3.12 or newer.

```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
scripts/test.sh                              # all tests, about a minute, no key needed
.venv/bin/python -m market.week --fake       # the sales week with scripted models, no key needed
.venv/bin/python -m market.week <env file>   # the sales week with real models
.venv/bin/python -m evals.run --fake         # the eval cases with scripted models
```

The env file holds the model keys (`GEMINI_API_KEY`, `NVIDIA_API_KEY`). It stays outside the repository.
The real sales week writes `traces/` and `memory/week-1` to `week-4`. It can be stopped at any time. The same command goes on from there.

The owner's own commands, for a system that runs or stands still:

```
.venv/bin/python -m opagent.owner var/week-live stop "why"               # nothing leaves from now on
.venv/bin/python -m opagent.owner var/week-live resume
.venv/bin/python -m opagent.owner var/week-live forget <prospect> "why"  # erase what we hold, never write again
```

To play a Sim Hours run: put the relay key in `var/relay.key` (nothing else is needed), start `.venv/bin/python -m opagent.play <env file>`, then start the run on the Sim Hours page.

## Where things are
| Path | What it holds |
|---|---|
| [OFFER.md](OFFER.md), [RULES.md](RULES.md) | What is sold with its evidence, and the owner's rules. Both made from the registry |
| [ARCHITECTURE.md](ARCHITECTURE.md), [CONTEXT.md](CONTEXT.md) | The agents, how work moves, what each one sees |
| [registry/](registry) | The records for products, owner and agents, with their schemas. A new product is one new file |
| [opagent/](opagent) | The system |
| [market/](market/README.md) | 34 made-up prospects, the owner's script and the runner of the sales week |
| [evals/](evals/README.md), [FAILURES.md](FAILURES.md) | The cases, and the five interim scenarios before and after their fix |
| [RESULTS.md](RESULTS.md), [AUTONOMY.md](AUTONOMY.md) | The result of the four-week sales week with real models, and what the system did alone or with a yes |
| [traces/](traces), [memory/](memory) | Every step of that sales week, and the memory at the end of each week |
| [CLAIMS.md](CLAIMS.md) | What we claim, the known gaps, a note to the owner |
| [evidence/](evidence) | The files behind each claim to a prospect |

## Framework and models
No agent framework. One loop in [executor.py](opagent/executor.py) runs every agent, because each step must be saved before
the next one, and each send must be checked in one place. Libraries: `httpx`, `mcp` (the client for Sim Hours), `jsonschema`, `PyYAML`.

Models: Gemini Flash and Flash-Lite, NVIDIA Nemotron. All on free endpoints. [models.yaml](models.yaml) lists them with list
prices, so the cost report shows what the same work would cost. Each agent's record names its model and its fallback.

## Whose work is what
- **Own work, written for this project:** everything in `opagent/`, `market/`, `evals/`, `registry/`, `scripts/` and `tests/`.
- **Reused:** the model client ([models.py](opagent/models.py)) follows the design of the one in my Week 2 delivery harness. The code was written again and a few lines are the same.
- **Copied:** `evidence/delivery-harness/` comes from the Week 2 harness. Its commit is in [SOURCE.md](evidence/delivery-harness/SOURCE.md).
- **From my interim market world:** the five scenarios behind the cases s1 to s5, and the base for the simulated prospects.
