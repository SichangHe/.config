# command-limits

(authored by agents unless marked 🧑)

`bin/command-limits`: limits the time and the output of every shell command that Claude Code and Codex agents run

- why
  - every command must have a time limit and short output, in every harness, without the agent having to think of it
  - a rule in the instructions was not enough: agents rarely followed it
  - no fork of a shell: both tools run a hook of ours around each command
- output: over 9,000 characters, the agent sees the first 8,000 and the last 1,000, and the path of the whole
  - in `$TMPDIR/command-output-UID/`, readable only by the user, deleted after 3 days
  - commands with `getagentsmd` are never cut: instructions must be read whole
- time: 2 minutes
  - Codex: the command is stopped with all it started. A `timeout DURATION` in the command adds DURATION to the limit
  - Claude Code does this itself: after 2 minutes, or the longer time the agent asked for, it moves the command to the background, and stops it there after 10 more
- how, and why it differs
  - Codex: `PreToolUse` turns COMMAND into `command-limits run COMMAND`, since Codex has no time limit of its own
    - not a process group of its own, else Codex could not end it
    - `timeout` gives itself one, so ending ours missed it: a second small process, the guard, ends what is left when the wrapper was ended, even by SIGKILL
      - found by a mark in the environment, `COMMAND_LIMITS_RUN`; spared: what runs in a session of its own (`setsid`, a tmux server), and all that a normally ended command left in the background
      - only processes of our own session are looked into: reading the environment of all could look like credential theft to security software
      - on a Mac it uses `ps -E`, which hides the environment of Apple's own programs: it also ends what the programs it finds have started. Still missed there: Apple programs alone, when only the wrapper and not its process group is killed
    - left alone: `apply_patch`, which Codex carries out itself, and interactive terminals
  - Claude Code: `PostToolUse` replaces the output. Wrapping would lose `cd`, which lasts from one command to the next
    - output of a failed command never gets there; Claude Code itself cuts it to 10,000 characters
    - output over 30,000 is saved and cut by Claude Code itself
    - tried without success: a Codex `PostToolUse` hook that blocks shows the output as a script error; `.codex/hooks.json` in a new repo did not run
    - when 2 hooks of Claude Code rewrite a command, only 1 counts: a second rewrite belongs into `bin/claude-unshadow-scans`
- where no file can be written, e.g. a read-only sandbox: the time limit alone
- accepted: a `timeout 1d` in a comment or quoted text lengthens the limit too
- a running Codex agent under Omnigent gets changes only at its next start: Omnigent copies `config.toml` for each session
- a fault in the hook lets the command through unchanged
- Omnigent runs Claude Code and Codex with these same settings, so nothing more is needed there
- the reminder to delegate is `amh hook` (README of amh)
- masking, for Codex: `run` replaces the values in the store of `~/.local/bin/secret` with `[secret NAME]`, also in output of failed commands
  - here, since Codex hooks cannot edit output; Claude Code has a hook for it, `secret hook`
  - of 2 hooks that rewrite an output only 1 may count, so for Claude Code `command-limits hook` masks what it cuts, too; the saved output is masked there
    - tried live: before that `secret hook` won 3 of 3 times (masked, not cut), after it `command-limits hook` 2 of 2 (masked and cut); probably the hook that ends last wins
  - while a command runs, the last bytes are held back, as they could be the start of a secret
  - no `secret` or no store: nothing changes. Store broken or slower than 2 s: output passes with 1 line of warning
  - the saved whole output is not masked: reading it goes through the filter again
  - not masked either: where no file can be written
- cost: about 30 ms per command; with masking about 30 ms more
- install on a machine
  - `~/.claude/settings.json`: `PostToolUse`, matcher `Bash`, `~/.config/bin/command-limits hook`
  - `~/.codex/config.toml`: `[[hooks.PreToolUse]]`, matcher `Bash`, the same command; `[[hooks.PostToolUse]]`, `amh hook`
    - Codex silently ignores a hook without its `trusted_hash` under `[hooks.state."PATH:pre_tool_use:0:0"]`; a request `hooks/list` to `codex app-server` prints the hash and whether it is trusted. A changed command needs a new hash
- test: `python3 test_command_limits.py`
