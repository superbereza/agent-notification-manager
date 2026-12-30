#!/usr/bin/env bash
# All tests; independent ones run side by side. JOBS=N sets how many (default 4).
cd "$(dirname "${BASH_SOURCE[0]}")/../tests" || exit 2
py="${PYTHON:-python3}"
list=$({ ls test_*.py | sed 's/\.py$//' | grep -v live
         sed -n 's/^class \(.*\)(.*/@\1/p; s/^    def \(test_[a-z_0-9]*\).*/\1/p' test_service_live.py |
             awk '/^@/{c=substr($0,2);next}{print "test_service_live." c "." $0}'; })
printf '%s\n' "$list" | xargs -P "${JOBS:-4}" -I{} sh -c \
    'out=$("$0" -W ignore::ResourceWarning -m unittest "$1" 2>&1) && echo "ok   $1" || { printf "FAIL %s\n%s\n" "$1" "$out"; exit 1; }' "$py" {} \
    && echo "all passed" || { echo "SOME TESTS FAILED"; exit 1; }
