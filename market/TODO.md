# Unfinished

1. No live run yet. Run `python -m market.week <file with the model keys>` when the free quota is not shared. The code path with real models was never run.
2. **Fixed since** (a refused booking or order holds its mail back). When an action is refused, the later actions of the same answer still run. In the fake run
   `book_call` was refused (time taken) and the mail "Your call is booked" still went out. The market records it as
   `call_confirmed_but_not_booked`. Suggested fix: in `Executor.run`, end the turn at the first refused action.
3. **Fixed since** (`executor.py`, the run keeps its own change). Each research run that calls `qualify` thinks twice. `qualify` sets the product, so
   `versions()` changes and the run starts again. In the fake run that is about 32 extra model calls.
4. Core: a figure in a prospect's public facts ("110 old tickets") is refused in the first mail. The mail then goes
   without its line about them.
5. velvet-rail needs the other product after a question. No tool of the conversation agent can change the product.
6. The reply rate of the market is far above a real one. Say so in RESULTS.md.
