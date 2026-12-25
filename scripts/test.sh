#!/bin/sh
# Runs every test, split into 4 independent parts at the same time. Fails when any part fails.
cd "$(dirname "$0")/.." || exit 1
d=$(mktemp -d)
.venv/bin/python -m pytest --collect-only -q -p no:cacheprovider 2>/dev/null | grep '::' > "$d/all"
[ -s "$d/all" ] || { echo "no tests collected"; exit 1; }
split -n r/4 "$d/all" "$d/part."
pids=""
for p in "$d"/part.*; do
  .venv/bin/python -c 'import sys,pytest; sys.exit(pytest.main(["-q","-p","no:cacheprovider",*open(sys.argv[1]).read().splitlines()]))' "$p" > "$p.log" 2>&1 & pids="$pids $!"
done
rc=0; for i in $pids; do wait "$i" || rc=1; done
for l in "$d"/*.log; do tail -${LINES_EACH:-12} "$l"; done
echo "collected $(wc -l < "$d/all") tests, exit $rc"; exit $rc
