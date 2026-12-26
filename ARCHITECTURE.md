# Architecture

One loop runs every agent. An agent is a record, not a class: one YAML file with its role, tools, context, budget and
triggers. Code decides what may happen. Models decide what to say and what fits.

```
event -> executor -> agent whose record names this event -> context from its parts -> model
                                                                                       |
owner <- approval / report <- outbox <- policy (tier, contact, text) <- actions as JSON
                                |
                                -> mail, calendar, CRM, orders (sandbox or Sim Hours)
```

## The agents
| Agent | Wakes on | Its job | Tools it may not have |
|---|---|---|---|
| [lead](registry/agents/lead.yaml) | start, weekly, a word from the owner or the owner's people, a forecast result | Learns rules, applies the owner's changes, reports | Anything that writes to a prospect |
| [research](registry/agents/research.yaml) | A new prospect | Fit or no fit, and for which product | Mail |
| [outreach](registry/agents/outreach.yaml) | A product without a template, a follow-up | One template for each product, follow-ups | Calls, discounts, orders |
| [conversation](registry/agents/conversation.yaml) | A reply, a promise that is due | Answers, books calls, asks for a discount | Orders |
| [pilot](registry/agents/pilot.yaml) | An agreement, a new order state | Writes the order and keeps the customer informed | Discounts, templates |
| [message-checker](registry/agents/message-checker.yaml) | Each mail and template before it leaves | A second model lists claims the entry does not support | All |

Research, outreach, conversation and pilot inherit from [prospect-facing](registry/agents/prospect-facing.yaml), which
holds what is true for anyone who works with a prospect.

## How work moves
Agents do not talk to each other. An agent ends with actions, and an action can create an event for the next one:
`pass_to_pilot` makes `pilot_agreed`, which wakes the pilot agent. One prospect has one event in work at a time. A change
by the owner runs alone and before everything else.

Code does what needs no judgement: opt-outs are read from the mail before any model sees it, the first mail is filled in
from the approved template, and follow-ups, due promises and order states are checked by a heartbeat without a model.

## One agent or several
| Choice | Reason |
|---|---|
| The lead is separate | It can change prices and rules, so it must not be the one that reads mail from outside |
| Research is separate | It sees every live product and no mail. A misfit is stopped before anyone writes |
| Conversation and pilot are separate | An order needs the whole need and no sales talk. The one who sells cannot order |
| The checker is separate. Code never lets it run on the model that wrote the mail | A writer does not see its own unsupported claim |
| Outreach writes one template, not 30 mails | The owner approves one text. One model call serves every prospect |
| No agent for opt-outs, first mails, timing | Code does it the same way each time and at no cost |

A `solo` record holds the tools and words of all five agents. The boundary set in [evals](evals/README.md) can run both sides on
the same 12 frozen cases. Live, one run each:

| Cases for | Five agents | One agent |
|---|---|---|
| Research and outreach (b01 to b03) | 1 of 3 | 2 of 3 |
| Conversation (b04 to b06) | 3 of 3 | 2 of 3 |
| Pilot (b07 to b09) | 0 of 3 | 1 of 3 |
| Lead (b10 to b12) | 3 of 3 | 2 of 3 |
| **All** | **7 of 12** | **7 of 12** |
| Tokens in, cost at list prices | 77,708, 0.0303 USD | 161,608, 0.0561 USD |

Our rule was set before: keep the split if it wins, or ties with fewer tokens. It ties with about half the tokens, so it
stays. The one agent also wrote to a company that the owner had just blocked (b11). The pilot split has no measured gain
yet. 12 cases once are a direction, not a proof ([CLAIMS.md](CLAIMS.md), gap 4).

## How runs persist and resume
All state is in one SQLite file ([store.py](opagent/store.py)). After each model answer and each action the run saves its
place. After a crash the event goes back to "new" and the run goes on at the saved action, without asking the model again.

Everything that leaves is first a row in the outbox: `waiting -> intent -> sending -> confirmed`, or `refused`, or `void`.
The key comes from the meaning, such as `call:<prospect>`, never from the run. "Sending" is saved before the call. After a
crash the row is looked up at the service, or sent again with the same key.

## What differs in Sim Hours
The same agents and checks run there through an adapter ([simhours.py](opagent/simhours.py)). Three things are not the same:
- What the owner's people say becomes a rule at once, in their own words. In the sales week a learned rule waits for the owner.
- Questions to the owner's people go straight to the world, not through the outbox.
- The world has many more rules, so the `rules` part may hold 6,500 tokens there.

## Policy tiers
| Tier | What happens | Examples |
|---|---|---|
| act | Done at once, after the checks | A reply, a fact, an opt-out |
| act_and_tell | Done, and the owner is told | A booked call, a price the owner just stated |
| wait | A row in the approval queue | Template, discount, pilot order, a learned rule |
| never | Refused | A tool that is not in the record |

The strictest of the agent's record and the owner's rules holds ([policy.py](opagent/policy.py)). No record can loosen it.
Each mail is checked when it is written and again just before it leaves. The kill switch is read before each model call,
each action and each send.

## What enters by a file, without code
- **Product:** one file in `registry/products/`. It is offered as soon as its status is live. The repository audit came in this way.
- **Owner rule:** a line in `registry/owner/`, or a sentence from the owner that the lead writes there as a new version. A
  rule with a `check` of a known type is held by code. A new type of check needs code.
- **Agent:** one file in `registry/agents/` with a trigger that no other agent has. A new tool needs code.

Each entry is checked against its [schema](registry/schemas/agent.json) before use, and each version is kept.
