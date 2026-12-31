#!/bin/bash
# Test `secret` with fake values in a temporary store; prints failures and the hook's time only.
# Usage: test_secret.sh   (needs sops and age-keygen on PATH; --claude also runs 1 small Claude Code session)
cd "$(dirname "$0")" || exit 1
S=$PWD/bin/secret
T=$(mktemp -d)
trap 'rm -r "$T"' EXIT
export SECRET_STORE_DIR=$T/store
mkdir "$T/cwd"
printf 'creation_rules: [{encrypted_regex: "^(data)$"}]' > "$T/cwd/.sops.yaml"
cd "$T/cwd" || exit 1
fail=0
check() { if [ "$2" != "$3" ]; then echo "FAIL $1: got '$2', want '$3'"; fail=1; fi; }

check set "$(printf 'fakevalue-aaaa-1111\n' | "$S" set demo-one)" "stored demo-one"
check set-app "$(printf 'abcdefghijklmnop' | "$S" set demo-app)" "stored demo-app"
check names "$("$S" names | sort | tr '\n' ' ')" "demo-app demo-one "
check encrypted "$(grep -rlE 'fakevalue|abcdefghijklmnop' "$SECRET_STORE_DIR")" ""
check mode "$(python3 -c 'import os,sys; print(oct(os.stat(sys.argv[1]).st_mode)[-3:])' "$SECRET_STORE_DIR/secrets.json")" 600
check run "$("$S" run X=demo-one -- sh -c 'echo ${#X}')" 19
check short "$(echo abc | "$S" set demo-short 2>&1)" "secret: nothing stored: the value is shorter than 8 characters"
check unknown "$("$S" run X=nope -- true 2>&1)" "secret: no secret is named 'nope'"
event() { jq -nc --arg o "$1" '{hook_event_name:"PostToolUse",tool_name:"Bash",tool_response:{stdout:$o,stderr:"",interrupted:false,isImage:false}}'; }
masked() { event "$1" | "$S" hook | jq -r '.hookSpecificOutput.updatedToolOutput.stdout'; }
check mask "$(masked 'k=fakevalue-aaaa-1111;')" "k=[secret demo-one];"
check mask-grouped "$(masked 'p "abcd efgh ijkl mnop"')" 'p "[secret demo-app]"'
check exists "$(echo other-value-9 | "$S" set demo-one 2>&1 | cut -c1-40)" "secret: nothing stored: demo-one exists;"
check replace "$(printf 'fakevalue-aaaa-1111' | "$S" set --replace demo-one)" "stored demo-one"
printf 'fa"ke\\b@ck/5555' | "$S" set demo-odd > /dev/null
check mask-json "$(masked "$(jq -nc --arg v 'fa"ke\b@ck/5555' '{v:$v}')")" '{"v":"[secret demo-odd]"}'
check mask-base64 "$(masked "$(printf 'fakevalue-aaaa-1111' | base64)")" "[secret demo-one]"
check mask-url "$(masked "$(jq -nr --arg v 'fa"ke\b@ck/5555' '$v|@uri')")" "[secret demo-odd]"
# A fixed comment: it ends the key's last line, and lines under 8 characters are not masked.
ssh-keygen -q -t ed25519 -N '' -C abc -f "$T/k"
"$S" set demo-ssh < "$T/k" > /dev/null
check ssh-same "$("$S" run K=demo-ssh -- sh -c 'printf %s "$K"' | cmp - "$T/k" && echo same)" same
check ssh-masked "$(masked "$(cat -n "$T/k")" | grep -cF -f <(grep -v -- ----- "$T/k"))" 0
check mask-basic-auth "$(for u in u uu uuu; do masked "$(printf '%s:fakevalue-aaaa-1111' $u | base64)" | grep -c 'secret demo-one'; done | tr '\n' ' ')" "1 1 1 "
# Service and hook environments: another PATH, and a sops that hangs must still give a warning before Claude Code's 5 s are over.
check bare-path "$(env -i HOME="$HOME" SECRET_STORE_DIR="$SECRET_STORE_DIR" PATH=/usr/bin:/bin "$(command -v python3)" "$S" run X=demo-one -- sh -c 'echo ${#X}')" 19
mkdir -p "$T/home/.local/bin"
printf '#!/bin/sh\nexec sleep 20\n' > "$T/home/.local/bin/sops"
chmod +x "$T/home/.local/bin/sops"
check slow-warns-own-limit "$(event hi | HOME=$T/home timeout 3 "$S" hook 1 | grep -c 'NOT masked')" 1
check slow-warns "$(event hi | HOME=$T/home timeout 5 "$S" hook | grep -c 'NOT masked')" 1
check python-3.8 "$(python3 -c 'import ast,sys; ast.parse(open(sys.argv[1]).read(), feature_version=(3, 8))' "$S" 2>&1)" ""
# `secret set` at a terminal: prints what it says, with the input 'x' * 1500 and so on; ends after 10 s in any case.
at_terminal() { python3 -c '
import os, pty, signal, sys, time
pid, fd = pty.fork()
if not pid:
    os.execv(sys.argv[1], [sys.argv[1], "set", "--replace", "demo-typed"])
signal.alarm(10)
out = b""
while b"(not shown): " not in out:
    out += os.read(fd, 1000)
time.sleep(0.3)
os.write(fd, eval(sys.argv[2]))
out = b""
try:
    while True:
        chunk = os.read(fd, 1000)
        if not chunk:
            break
        out += chunk
except OSError:
    pass
print(out.decode().strip())' "$S" "$1"; }
typed_length() { "$S" run X=demo-typed -- sh -c 'echo ${#X}'; }
check typed-long "$(at_terminal 'b"x" * 1500 + b"\n"') $(typed_length)" "stored demo-typed 1500"
check typed-very-long "$(at_terminal 'b"x" * 6000 + b"\n"') $(typed_length)" "stored demo-typed 6000"
check typed-corrected "$(at_terminal 'b"wrong\x15fakevalue-typed-22\x7f\n"') $("$S" run X=demo-typed -- sh -c 'echo "$X"')" "stored demo-typed fakevalue-typed-2"
check typed-2-lines "$(at_terminal 'b"fakevalue-line-1\nfakevalue-line-2\n"') $(typed_length)" "secret: nothing stored: several lines; pipe the value instead 17"
check broken-warns "$(event hi | SECRET_STORE_DIR=$T/none "$S" hook | grep -c 'NOT masked')" 1
check untouched "$(event 'nothing here' | "$S" hook)" ""
event "$(head -c 60000 /dev/zero | tr '\0' x)" > "$T/event"
start=$(python3 -c 'import time; print(time.time_ns())')
for _ in 1 2 3 4 5 6 7 8 9 10; do "$S" hook < "$T/event"; done
echo "hook: $(( ($(python3 -c 'import time; print(time.time_ns())') - start) / 10000000 )) ms per call"

if [ "$1" = --claude ]; then
    echo 'k=fakevalue-aaaa-1111' > "$T/demo.txt"
    jq -n --arg c "$S hook" '{hooks:{PostToolUse:[{hooks:[{type:"command",command:$c,timeout:5}]}]}}' > "$T/settings.json"
    (cd "$T" && timeout 60 claude -p --model haiku --settings settings.json --output-format json \
        'Run the Bash command `cat demo.txt`, then use the Read tool on demo.txt, then say done.' < /dev/null > out.json)
    transcript=$(ls ~/.claude/projects/*/"$(jq -r .session_id "$T/out.json")".jsonl)
    check no-warning "$(grep -c 'NOT masked' "$transcript")" 0
    check transcript-raw "$(grep -c fakevalue "$transcript")" 0
    check transcript-masked "$(grep -q 'secret demo-one' "$transcript" && echo yes)" yes
fi
exit $fail
