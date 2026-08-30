# accepted pre-parity map

Comparison input: accepted Source-1193 corrected discovery/design report dated 2026-08-29. This is candidate coverage, not a production parity or cutover claim.

| accepted requirement | candidate mechanism | proof |
|---|---|---|
| generic job validate/list/status/run/run-due/supervisor | installed CLI subcommands and library API | CLI build and integration suite |
| interval or cron schedule with timezone | interval schedules are implemented; cron and timezone schedules are not | recorded deployment gap, no parity claim |
| stable job config, argv, interval, timeout, dependencies, capabilities, schemas, digest, enabled | strict TOML model with unknown-field rejection | config validation tests through all integration setup |
| configuration generation fencing | monotonic durable generation plus semantic SHA-256 checked in claims and routes | stale-supervisor proof |
| lease, fence, singleton, one active run | immediate SQLite transaction, monotonic fence, partial unique index | concurrent claim test |
| crash/restart reconciliation | deterministic attempt paths and receipt recovery before claim | killed-supervisor test |
| retry/backoff and idempotent request | bounded policy and logical request reused across failed attempts | success/failure test and database assertions |
| explicit unknown effect | missing, invalid, timed-out, or restart-missing receipt blocks rerun | unknown-effect test |
| desired/observed resident state, restart policy, ownership | separate durable generations, states, owner, binding digest, health interval | resident observation test |
| configurable Human-contact manager with main fallback | validated default/fallback config and precommit availability check | durable route test |
| preserve committed route | source identity primary key returns original decision | explicit reroute attempt in route test |
| external PB/provider boundary | generic request/receipt protocol, cleared environment, no PB modules | source inspection and boundary docs |
| migration and rollback | embedded up/down migration with destructive confirmation | migration rollback test |
| redaction and provenance | output/binding digests, error classes, prompt and optional executable digests | privacy assertions and schema inspection |

remaining deployment gates

- inventory and map the live post-boundary helper surface
- decide whether deployment needs cron/timezone support beyond interval schedules
- provide Human-approved private config and persistent instruction bytes
- independently review this candidate
- build a clean installed artifact and compare its digest/help to source
- authorize canary, service installation, cutover, and rollback separately
