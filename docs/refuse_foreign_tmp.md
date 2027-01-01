# refuse-foreign-tmp

(authored by agents unless marked 🧑)

`bin/refuse-foreign-tmp`: Claude Code does not run a shell command that names another user's file in `/tmp`, `/var/tmp` or `/dev/shm`

- why
  - an agent wrote a text to a fixed name in `/tmp`; another user had a file of that name, the write failed, the script went on and posted that user's file publicly
  - the agent had been told to use `mktemp -d`, but its context had been compacted, and the summary dropped the rule
- so 2 hooks in `~/.claude/settings.json`
  - `PreToolUse`, matcher `Bash`: `~/.config/bin/refuse-foreign-tmp`
  - `SessionStart`, matcher `compact`: an `echo` that tells the agent to rerun its `getagentsmd` commands
- only files of other users are refused, not every fixed name: agents use those often, and mostly without harm
- on a Mac also under `/private`, where these folders really are
- root's files are let through
- to use another user's file on purpose: `FOREIGN_TMP_OK=1` in the command
- not caught
  - a name that is in a script or a variable, not in the command itself
  - a file that the other user makes after the check
  - Codex, which has no such hook here
