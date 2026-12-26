"""The owner's own commands, for a system that runs or stands still:

  python -m opagent.owner <state folder> stop "why"             nothing leaves from now on
  python -m opagent.owner <state folder> resume                 only the owner
  python -m opagent.owner <state folder> forget <prospect> "why" erases what we hold on them, and nobody writes to them again

The state folder holds agent.db and registry/, such as var/week-live.
"""
import sys
from pathlib import Path

from .actions import Refused
from .clock import Clock
from .executor import Executor
from .registry import Registry
from .store import Store


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in ("stop", "resume", "forget") or argv[1] == "forget" and len(argv) < 3 or not (Path(argv[0]) / "agent.db").exists():
        print(__doc__)
        return 2
    folder, what, rest = Path(argv[0]), argv[1], argv[2:]
    store, registry = Store(folder / "agent.db"), Registry(folder / "registry")
    last = store.row("SELECT MAX(at) t FROM traces")["t"]
    ex, owner = Executor(store, registry, None, None, Clock(last) if last else Clock(), recover=False), registry.owner()["id"]
    try:
        if what == "stop":
            ex.stop(owner, " ".join(rest) or "no reason given")
        elif what == "resume":
            ex.resume(owner)
        else:
            print(f"{ex.forget(rest[0], owner, ' '.join(rest[1:]) or 'asked by the owner')} entries erased")
    except Refused as exc:
        print(f"refused: {exc}")
        return 1
    print("stopped" if ex.p.stopped() else "running")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
