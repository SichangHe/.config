# secret

(authored by agents unless marked 🧑)

`bin/secret`: keeps passwords, keys and tokens encrypted, hands them to programs by name, and masks them in what agents see

- why
  - passwords must be hard to print by accident
  - agents read and print settings files, so no password may be in them
- limit: stops accidents only. Agents run as the same user, so one that means to read a value can
- use
  - `secret names`; `secret set [--replace] NAME` asks for the value without showing it, or reads a pipe
  - `secret run VAR=NAME -- COMMAND`: COMMAND gets the value in its environment
  - amh: `secret:NAME` in place of a login in its settings, see `docs/machine-setup.md` in the amh repo
  - no command deletes a name: `sops --config /dev/null unset secrets.json '["NAME"]'` in the store's folder, with `SOPS_AGE_KEY_FILE` naming its `key.txt`, under `flock lock`
  - a key for Claude Code and Codex: a small script that prints it, named as `apiKeyHelper` in `~/.claude/settings.json` (take `ANTHROPIC_AUTH_TOKEN` out of `env`: it outranks the helper) and as `auth = { command = "...", timeout_ms = 30000 }` of the provider in `~/.codex/config.toml`. Use absolute paths, as PATH may be short. Let any argument, e.g. `--help`, print help and not the key
- store: `~/.local/state/secret_store`, values encrypted by sops with an age key that lies beside them. Needs no person, also after a reboot
  - no way back without `key.txt`: a machine that loses it needs its secrets set again
- masking: values in the store show as `[secret NAME]`, also JSON-, base64- and URL-encoded ones
  - Claude Code: `~/.claude/settings.json`, `PostToolUse`, matcher `*`, `~/.local/bin/secret hook 10`, timeout 15
    - SECONDS (10) must stay below the timeout, else no warning
  - Codex: in `command-limits run`, see `command_limits.md`
  - not masked: secrets not in the store; in Claude Code also output of failed commands and the file in which it saves very long output
  - `command-limits hook` rewrites the same Bash output and only 1 answer counts, not always the same one, so every hook that rewrites output must mask too
  - a fault lets output through with a warning, as hiding everything would stop every agent at once
- cost: about 50 ms per tool call in Claude Code, 30 ms per command in Codex
- install on a machine: `sops` and `age` in `~/.local/bin` or on PATH, `ln -s ~/.config/bin/secret ~/.local/bin/secret`, then the hook above
- test: `./test_secret.sh`, with fake values; passed on Linux and macOS 14.4
