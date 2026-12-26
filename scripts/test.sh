#!/bin/sh
# Runs every test, split into 13 independent parts at the same time. The market file stays whole: its tests share a setup of 13 s. Fails when any part fails.
cd "$(dirname "$0")/.." || exit 1
PY=${PY:-.venv/bin/python}  # another checkout can pass its own
[ -w /dev/shm ] && export TMPDIR=/dev/shm  # the tests write many small databases; a busy disk made them wait
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
"$PY" -m pytest --collect-only -q -p no:cacheprovider 2>/dev/null | grep '::' > "$d/all"
[ -s "$d/all" ] || { echo "no tests collected"; exit 1; }
grep "test_market.py" "$d/all" > "$d/part.market"
grep -v "test_market.py" "$d/all" | split -n r/12 - "$d/part."
pids=""
for p in "$d"/part.*; do
  "$PY" -c 'import sys,pytest; sys.exit(pytest.main(["-q","-p","no:cacheprovider",*open(sys.argv[1]).read().splitlines()]))' "$p" > "$p.log" 2>&1 & pids="$pids $!"
done
rc=0; for i in $pids; do wait "$i" || rc=1; done
for l in "$d"/*.log; do tail -${LINES_EACH:-12} "$l"; done
echo "collected $(wc -l < "$d/all") tests, exit $rc"; exit $rc
