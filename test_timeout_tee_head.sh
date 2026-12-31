#!/usr/bin/env bash
# Prints only failures.
t="$(cd "$(dirname "$0")" && pwd)/bin/timeout_tee_head"
tmp=$(mktemp -d); export TMPDIR=$tmp
trap 'rm -r "$tmp"' EXIT
n_fail=0
check() { if [ "$2" != "$3" ]; then echo "FAIL $1: expected '$2', got '$3'"; n_fail=$((n_fail + 1)); fi; }

check short "a b" "$("$t" 5s echo "a b" 2>&1)"
check stderr "x" "$("$t" 5s bash -c 'echo x >&2' 2>/dev/null)"
check "no file left" "" "$(ls "$tmp")"
"$t" 5s bash -c 'exit 3'; check status 3 $?
"$t" 5s 'false | cat'; check "pipeline status" 1 $?
check pipeline 2 "$("$t" 5s 'printf "1\n2\n" | tail -n 1')"
check "arg kept whole" "a  *" "$("$t" 5s echo "a  *")"
"$t" 1s 'echo early; sleep 9' >"$tmp/o" 2>"$tmp/e"; check "timeout status" 124 $?
check "timeout output" "early" "$(cat "$tmp/o")"
check "timeout note" "[timed out after 1s]" "$(cat "$tmp/e")"
"$t" 5s seq 100000 >"$tmp/o"; check "long status" 0 $?
check "first lines" 50 "$(sed -n 50p "$tmp/o")"
check "last line" 100000 "$(tail -n 1 "$tmp/o")"
check "omitted" "[... 99945 lines, 588723 bytes omitted" "$(sed -n 's/;.*//p' "$tmp/o")"
check "all saved" 100000 "$(tail -n 1 "$(sed -n 's/.*whole output: \(.*\) \.\.\.\]$/\1/p' "$tmp/o")")"
"$t" 5s 'head -c 50000 /dev/zero | tr "\0" x' >"$tmp/o"
check "huge line" "[... 0 lines, 41000 bytes omitted" "$(sed -n 's/;.*//p' "$tmp/o")"
check "huge line first" 8000 "$(($(head -n 1 "$tmp/o" | tr -d '\n' | wc -c)))"
check "overlap of first and last" "$(seq 53)" "$("$t" 5s seq 53)"
"$t" 5s >/dev/null 2>&1; check usage 2 $?
exit $((n_fail > 0))
