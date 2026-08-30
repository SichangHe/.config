# amh-external

Offline candidate control plane for generic server-tied jobs and resident runtimes. It contains no PB, browser, mailbox, provider, or role-specific implementation.

boundaries

- owns declarative schedules, durable request and attempt identity, fenced singleton claims, retry/backoff, desired and observed resident state, committed routing decisions, and redacted receipts
- invokes external adapters by absolute argv without a shell
- gives adapters a bounded JSON request path and receipt path through `AMH_REQUEST_PATH` and `AMH_RECEIPT_PATH`
- never passes database access, inherited environment, secrets, mailbox content, or lifecycle ownership to an adapter
- suppresses adapter stdout/stderr and stores error classes and receipt/result digests, not raw output or resident bindings

install and run

```sh
cargo install --locked --path .
amh-external --state PRIVATE_STATE migrate up
amh-external --config CONFIG --state PRIVATE_STATE validate
amh-external --config CONFIG --state PRIVATE_STATE supervisor
```

The state directory is forced to mode `0700`; request, receipt, stdout, and stderr files are created as `0600`. Keep configuration and referenced prompts in an owner-private installed location. `config.example.toml` contains placeholders only.

commands

- `job validate|list|status|run|run-due|resolve-unknown`
- `resident list|status|reconcile|resolve-unknown`
- `route commit|show|record-delivery`
- `supervisor [--once] [--poll-ms N]`
- `migrate up|status|down`

Migration commands require only `--state`; runtime commands also require `--config`. `migrate down` requires `--confirm-destroy-state`. Back up the private SQLite database first. This candidate performs no automatic installation, activation, service registration, mail access, browser access, or production mutation.

protocol

- job request schema: `amh.external.job-request/v1`
- job receipt schema: configured per job
- resident request schema: `amh.external.resident-request/v1`
- resident receipt schema: `amh.external.resident-receipt/v1`
- adapter receipt writes must be atomic: write a sibling temporary file, then rename it to the supplied receipt path

An adapter that starts but returns no valid receipt produces explicit `unknown` state. The control plane will not retry it until an operator reconciles the external effect and runs `resolve-unknown`. Pre-spawn failures and explicit failed receipts use bounded exponential backoff while preserving the same logical request identity.

Configuration removal is fail-closed: disable and reconcile a resident before removing it. Completed request/receipt/output artifacts are deleted after their digests and state are committed; unknown attempts retain private evidence for operator reconciliation.

See `docs/design.md`, `docs/pre-parity-map.md`, and `docs/proofs.md`.
