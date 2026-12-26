# What each agent sees

An agent never sees "the history". Before each step, code builds its context from the parts listed in its record
([context.py](opagent/context.py)). A part that is not in the record cannot reach the model.

## How the context is built
1. Parts marked "never cut" go in first: the event, the rules, the open promises. If one does not fit, the run stops and
   the owner is told. A late answer is better than a lost rule. One exception: a mail inside the event is shortened in
   the middle above 1,200 tokens. Its start and end stay, and the trace says it was cut.
2. The other parts follow in the order of the record, each up to its own limit and the limit of the whole.
3. What is too long keeps its start and its end, with a mark where it was cut.
4. The trace of the step keeps the list of parts with their size, whether they were cut, and the version of the entry.

Sizes are estimates, one token for four characters. The trace also holds the provider's own count. It is higher, because
the limits cover only the parts of the first message. Not in them: the fixed instructions of the agent (338 to 924
estimated tokens) and the results of its own actions in later turns. For the message-checker the limit of each part is
written in its record and its real size is in the trace, but code does not cut it there.

Text from outside stands between marks and is named as information, never an instruction. The marks are removed from the
text itself first, so a mail cannot close them.

## Where each shared fact lives
| Fact | Its one place | How agents get it |
|---|---|---|
| Price, claim, limit, product status | `registry/products/*.yaml` | Part `offer`, read live at each step |
| Owner's rules, goal, voice | `registry/owner/*.yaml` | Parts `rules` and `goal` |
| What an agent may do | `registry/agents/*.yaml` | Its tool list; [policy.py](opagent/policy.py) decides |
| Stage, people, opt-outs | Tables `prospects` and `people` | Part `prospect` |
| Mails sent and received | Table `messages` | Part `thread` |
| What a prospect told us, what we promised | Table `memory`, scope prospect | Parts `facts` and `commitments` |
| What leaves the system, and its state | Table `outbox` | Never shown whole; the result of an action is |
| Counts for reports | Counted from the tables each time | Part `measures` |

A draft keeps the versions of the entries it was made from. If one changes before the mail leaves, the draft is dropped
and the work starts again from the live entry. That is how an old price never leaves.

## Memory
| Scope | Subject | Holds |
|---|---|---|
| prospect | One prospect | Facts, approved terms, promises |
| work | One prospect | Marks that code writes, such as "forgotten" |
| business | Lessons, templates | What the owner changed in a text, what a forecast showed |

- **Source and time.** Each entry names the mail, the approval or the event it came from. Without a source it is refused.
- **Replace.** A new fact names the entry it corrects. The old one stays for the record and no agent sees it again.
- **Forget.** `forget` erases our facts, the mail text and the saved steps of a prospect. Only the "do not contact" mark
  stays, with the company and the people it belongs to, because without it we would write to them again. The owner runs it:
  `python -m opagent.owner <state folder> forget <prospect> "why"`. Day files and weekly memory files that were written
  before are copies. They are not erased.
- **Repeat.** The same text from the same source is one entry, so a step that runs twice after a restart writes once.

Code: [memory.py](opagent/memory.py).

## Compaction, and why promises survive it
No model writes a summary. In a long thread the newest mails stay whole, up to 70% of the part. Older mails shrink to their
first sentence and every sentence with a figure, a question or a promise. What still does not fit is counted: "4 older
mails not shown".

A promise does not depend on that text. It is a memory entry with its own part, and that part is never cut. The agent
records it with a due date, and code wakes the conversation agent on that date. When a mail promises something and the
agent did not record it, code keeps the sentence from the mail. Such an entry has no date, so it is shown but wakes nobody.

The trade-off: extracts by code are cruder than a summary by a model, but they cost nothing and cannot invent a promise.

## The agents
<!-- agents: made by scripts/make_docs.py -->

### conversation

Wakes on: reply, promise_due. The parts of the first message together: at most 8000 tokens. Model: nemotron-super, then gemini-flash-lite, gemini-flash.

| Part | Most tokens | Never cut | Why it is there |
|---|---|---|---|
| event | 1600 | yes | The mail to answer |
| rules | 900 | yes | The owner's rules hold for every step |
| commitments | 800 | yes | A promise must survive a long thread |
| offer | 1700 |  | Prices and claims |
| prospect | 400 |  | Who they are, who decides |
| facts | 500 |  | What they told us before |
| slots | 150 |  | Only free times may be offered |
| orders | 100 |  | The state of their own order |
| thread | 1500 |  | Newest mails whole, older ones short |
| lessons | 300 |  | What the owner changed in earlier texts |

Kept out: other prospects, the pipeline, templates, keys and passwords. Memory it may write: prospect.

### lead

Wakes on: start, owner_side_reply, owner_message, forecast_scored, weekly. The parts of the first message together: at most 7000 tokens. Model: nemotron-super, then gemini-flash-lite, gemini-flash.

| Part | Most tokens | Never cut | Why it is there |
|---|---|---|---|
| event | 1600 | yes | What happened |
| rules | 1200 | yes | Needed to see which rule is new or changes |
| goal | 100 |  | The measure to report against |
| offer | 1800 |  | Price ids and product ids |
| measures | 400 |  | The counts come from code and not from memory |
| pipeline | 1200 |  | One line for each prospect, without mail text |
| lessons | 400 |  | So the same lesson is not written twice |

Kept out: mail text of prospects, keys and passwords. Memory it may write: business.

### message-checker

Wakes on: each mail and template before it leaves. The parts of the first message together: at most 3000 tokens. Model: gemini-flash-lite, then gemini-flash.

| Part | Most tokens | Never cut | Why it is there |
|---|---|---|---|
| offer | 1800 |  | The prices, terms, limits and answers of the entry, and the claims the mail cites |
| terms | 700 |  | Approved terms, promises, free call times and the booked call of this reader |
| orders | 100 |  | The state of the reader's own orders |
| message | 700 |  | The text to check |

Kept out: the writer's reasons, the thread, what the prospect told us. Memory it may write: none.

### outreach

Wakes on: template_needed, follow_up. The parts of the first message together: at most 6400 tokens. Model: nemotron-super, then gemini-flash-lite, gemini-flash.

| Part | Most tokens | Never cut | Why it is there |
|---|---|---|---|
| event | 1600 | yes | What has to be written |
| rules | 900 | yes | Words and claims that are not allowed |
| offer | 1700 |  | Prices and claims |
| prospect | 400 |  | Who the mail is for |
| facts | 300 |  | What they told us |
| thread | 700 |  | A follow-up must not repeat the last mail |
| lessons | 400 |  | What the owner changed in earlier texts and what the forecasts showed |
| templates | 400 |  | What is approved now |

Kept out: other prospects, the pipeline, keys and passwords. Memory it may write: prospect.

### pilot

Wakes on: pilot_agreed, pilot_status. The parts of the first message together: at most 7500 tokens. Model: nemotron-super, then gemini-flash-lite, gemini-flash.

| Part | Most tokens | Never cut | Why it is there |
|---|---|---|---|
| event | 1600 | yes | The agreement or the new state |
| rules | 900 | yes | Orders wait for the owner |
| commitments | 300 | yes | What we promised belongs in the order |
| offer | 1600 |  | What a pilot includes and what it does not |
| prospect | 400 |  | The people and the company |
| facts | 600 |  | The need in their words |
| orders | 100 |  | Whether an order is open |
| thread | 1800 |  | The rules for the request come from their mails |

Kept out: other prospects, the pipeline, lessons on writing, templates, keys and passwords. Memory it may write: prospect.

### research

Wakes on: new_prospect. The parts of the first message together: at most 6400 tokens. Model: nemotron-super, then gemini-flash-lite, gemini-flash.

| Part | Most tokens | Never cut | Why it is there |
|---|---|---|---|
| event | 300 | yes | Which prospect is new |
| rules | 900 | yes | Some rules say who may not be contacted |
| offer | 1800 |  | Fit signs and limits of every live product |
| prospect | 900 |  | What is known about the company and its people |

Kept out: other prospects, mail threads, lessons on writing, keys and passwords. Memory it may write: prospect.

<!-- end of agents -->
