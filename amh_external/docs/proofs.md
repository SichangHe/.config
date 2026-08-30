# disposable proofs

`tests/control_plane.rs` creates a fresh temporary directory, real SQLite database, and executable local adapter process for every proof.

- success and explicit failure receipts update schedule and bounded retry state
- two independent SQLite connections race for one job and only one claims it
- two live supervisors snapshot one due generation before either claims; after one succeeds, the stale supervisor cannot run the advanced generation early
- two live supervisors snapshot one due generation before either claims; after one fails, the stale supervisor cannot bypass durable retry backoff
- an adapter performs one external file effect without a receipt; the next trigger remains unknown and does not repeat it
- a real CLI supervisor process is killed after an atomic receipt appears; restart consumes that receipt without rerunning the request
- a resident reconciliation process is killed after its receipt; a newer desired generation stays pending and unobserved
- resident ensure receipts persist desired/observed state while raw bindings are replaced by SHA-256
- Human-mail route commitment survives a later conflicting explicit route request
- migration down returns a disposable database to schema version zero
- a migration process is killed inside an uncommitted DDL transaction; the next migration starts from schema zero and completes
- two route committers race and both receive the same preserved decision
- exhausted job and resident retries reopen on a new configuration generation
- a late resident receipt cannot overwrite unknown state committed by another supervisor
- configuration changes preserve unresolved resident unknown state
- stale unknown markers cannot overwrite completed job or resident state
- two fresh supervisors migrate one database concurrently without conflicting DDL
- a generation-one supervisor cannot sync, run jobs, reconcile residents, or commit routes after generation two is durable
- a failed generation-one resident receipt cannot consume generation two's retry budget or observation state
- resolving generation-one unknown effects under generation two only unblocks generation two as pending
- migration status runs with private state alone; no runtime config is parsed
- Human-mail fallback validation rejects on-demand managers
- a new config generation invalidates older prerequisite success
- resident removal fails until its disabled desired generation is observed absent
- a same-generation configuration with different semantic SHA-256 cannot claim a job or resident
- relative job executables fail config validation
- a real executable-format spawn failure leaves no completed attempt artifact

Run the complete gate with `cargo fmt --check`, `cargo clippy --all-targets -- -D warnings`, and `cargo test --all-targets`.
